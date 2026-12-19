# SPDX-License-Identifier: Apache-2.0
"""ASVS 5.0 Level 1 checks that run over HTTP against any app built on Sane.

Import them into one of your test modules to collect them; the fixtures come
from the :mod:`sane_core.testing.asvs` plugin::

    from sane_core.testing.asvs.checks import *  # noqa: F403

Each check is tagged with the requirements it covers. They test Sane's routes
(``/api/v1/auth/...``, ``/api/v1/admin/...``), which every app built on Sane
serves; they say nothing about the app's own routes. Like the plugin, this
module imports pytest: load it only in test runs.
"""

from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import urlsplit

import pytest
from httpx import AsyncClient, Response

from sane_core.testing.asvs import REGISTER, Account

__all__ = [
    "test_account_deletion_ends_every_session",
    "test_admin_routes_refuse_people_who_are_not_admins",
    "test_api_responses_forbid_scripts",
    "test_common_passwords_are_refused",
    "test_cors_answers_only_listed_origins",
    "test_cross_origin_state_changes_are_refused",
    "test_each_sign_in_gets_a_new_random_session_token",
    "test_forged_session_tokens_are_refused",
    "test_logout_ends_the_session_on_the_server",
    "test_no_default_accounts_sign_in",
    "test_password_change_needs_the_current_password",
    "test_password_is_checked_exactly_as_typed",
    "test_passwords_need_8_characters",
    "test_passwords_of_any_composition_are_accepted",
    "test_repeated_failed_sign_ins_are_rate_limited",
    "test_responses_have_a_json_content_type",
    "test_sign_in_and_sign_out_refuse_get",
    "test_the_api_validates_bodies_itself",
    "test_user_responses_carry_no_secrets",
]

LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/auth/me"
DELETE_ME = "/api/v1/auth/me/delete"
PW_CHANGE = "/api/v1/auth/me/password"
HEALTH = "/api/v1/health"
ADMIN_ROUTES = ("/api/v1/admin/users", "/api/v1/admin/audit", "/api/v1/admin/service-keys")
EVIL_ORIGIN = "https://evil.example"


def _cookie(name: str, token: str) -> dict[str, str]:
    return {"Cookie": f"{name}={token}"}


async def _login(client: AsyncClient, email: str, password: str) -> Response:
    return await client.post(LOGIN, json={"email": email, "password": password})


async def _signed_in(client: AsyncClient, cookie: str, token: str) -> bool:
    resp = await client.get(ME, headers=_cookie(cookie, token))
    assert resp.status_code in (200, 401), resp.text
    return resp.status_code == 200


# ---------------------------------------------------------------------------
# V1, V3, V4: responses and browsers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.asvs("V1.2.3")
async def test_api_responses_forbid_scripts(asvs_client: AsyncClient) -> None:
    """The API's content policy lets no script run in anything it answers."""
    for resp in (await asvs_client.get(HEALTH), await asvs_client.get(ME)):
        policy = resp.headers.get("content-security-policy", "")
        directives = {
            d.split()[0]: d.split()[1:] for d in (p.strip() for p in policy.split(";")) if d
        }
        scripts = directives.get("script-src", directives.get("default-src"))
        assert scripts == ["'none'"], f"{resp.request.url.path}: CSP {policy!r}"


@pytest.mark.asyncio
@pytest.mark.asvs("V3.4.2")
async def test_cors_answers_only_listed_origins(
    asvs_client: AsyncClient, asvs_allowed_origin: str
) -> None:
    """CORS names the one allowed origin, never ``*``, and nothing for others."""
    preflight = {"Access-Control-Request-Method": "POST"}
    allowed = await asvs_client.options(LOGIN, headers={"Origin": asvs_allowed_origin, **preflight})
    assert allowed.headers.get("access-control-allow-origin") == asvs_allowed_origin
    for resp in (
        await asvs_client.options(LOGIN, headers={"Origin": EVIL_ORIGIN, **preflight}),
        await asvs_client.get(HEALTH, headers={"Origin": EVIL_ORIGIN}),
    ):
        assert "access-control-allow-origin" not in resp.headers


@pytest.mark.asyncio
@pytest.mark.asvs("V3.5.1")
async def test_cross_origin_state_changes_are_refused(
    asvs_client: AsyncClient, asvs_allowed_origin: str
) -> None:
    """A POST from another site, or from an opaque origin, is refused before any route."""
    for headers in (
        {"Origin": EVIL_ORIGIN},
        {"Origin": "null"},
        {"Referer": f"{EVIL_ORIGIN}/page"},
    ):
        resp = await asvs_client.post(LOGOUT, headers=headers)
        assert resp.status_code == 403, headers
        assert resp.json()["error"] == "csrf_failed"
    resp = await asvs_client.post(LOGOUT, headers={"Origin": asvs_allowed_origin})
    assert resp.status_code == 204


@pytest.mark.asyncio
@pytest.mark.asvs("V3.5.3")
async def test_sign_in_and_sign_out_refuse_get(asvs_client: AsyncClient) -> None:
    """Signing up, in and out only happen on POST."""
    for path in (REGISTER, LOGIN, LOGOUT, DELETE_ME):
        resp = await asvs_client.get(path)
        assert resp.status_code == 405, path


@pytest.mark.asyncio
@pytest.mark.asvs("V4.1.1")
async def test_responses_have_a_json_content_type(asvs_client: AsyncClient) -> None:
    """Success and error answers alike say they are JSON."""
    responses = [
        await asvs_client.get(HEALTH),  # 200
        await asvs_client.get(ME),  # 401
        await asvs_client.get("/api/v1/no-such-route"),  # 404
        await asvs_client.post(LOGIN, json={"email": "not an email"}),  # 422
        await asvs_client.post(LOGOUT, headers={"Origin": EVIL_ORIGIN}),  # 403
    ]
    assert [r.status_code for r in responses] == [200, 401, 404, 422, 403]
    for resp in responses:
        media_type = resp.headers.get("content-type", "").split(";")[0].strip()
        assert media_type == "application/json", (resp.request.url.path, media_type)
        resp.json()


# ---------------------------------------------------------------------------
# V2: validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.asvs("V2.2.1", "V2.2.2")
async def test_the_api_validates_bodies_itself(
    asvs_client: AsyncClient, asvs_sign_up, asvs_session_cookie: str
) -> None:
    """Bad bodies are refused by the API itself, with no screen in front of it."""
    for body in (
        {"email": "not-an-email", "username": "asvs-a", "password": "long enough password"},
        {"email": "a@example.com", "username": "asvs-a"},
        {"email": "a@example.com", "password": "long enough password"},
        {"email": "a@example.com", "username": "asvs-a", "password": "x" * 257},
    ):
        resp = await asvs_client.post(REGISTER, json=body)
        assert resp.status_code == 422, body
    account: Account = await asvs_sign_up()
    resp = await asvs_client.patch(
        ME,
        json={"is_sane_admin": True},
        headers=_cookie(asvs_session_cookie, account.session),
    )
    assert resp.status_code == 422  # unknown fields are refused, not ignored


# ---------------------------------------------------------------------------
# V6: passwords and sign-in
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.asvs("V6.2.1")
async def test_passwords_need_8_characters(asvs_client: AsyncClient, asvs_sign_up) -> None:
    """Seven characters are refused; eight are enough."""
    resp = await asvs_client.post(
        REGISTER,
        json={"email": "short@example.com", "username": "asvs-short", "password": "Ab3$xY7"},
    )
    assert resp.status_code == 422
    await asvs_sign_up(secrets.token_hex(4))  # exactly 8 characters


@pytest.mark.asyncio
@pytest.mark.asvs("V6.2.5")
async def test_passwords_of_any_composition_are_accepted(asvs_sign_up) -> None:
    """No rule asks for upper case, digits or symbols, and spaces and any script are fine."""
    letters = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(16))
    digits = "".join(secrets.choice("0123456789") for _ in range(16))
    phrase = f"żółw {secrets.token_hex(3)} 亀 ласточка"
    for password in (letters, digits, phrase):
        await asvs_sign_up(password)


@pytest.mark.asyncio
@pytest.mark.asvs("V6.2.4")
async def test_common_passwords_are_refused(asvs_client: AsyncClient) -> None:
    """Sign-up refuses passwords on the common list, whatever their case."""
    for password in ("password1", "Qwerty123", "ILOVEYOU1"):
        local = f"asvs-{secrets.token_hex(6)}"
        resp = await asvs_client.post(
            REGISTER,
            json={"email": f"{local}@example.com", "username": local, "password": password},
        )
        if resp.status_code in (403, 404):
            pytest.skip("password sign-up is off or closed")
        assert resp.status_code == 422, (password, resp.text)
        assert resp.json()["error"] == "password_too_common"


@pytest.mark.asyncio
@pytest.mark.asvs("V6.2.2", "V6.2.3", "V6.2.4")
async def test_password_change_needs_the_current_password(
    asvs_client: AsyncClient, asvs_sign_up, asvs_session_cookie: str
) -> None:
    """A signed-in user changes their password only with the current one, and not
    to a common one; then the old password stops working and other sessions end."""
    account: Account = await asvs_sign_up()
    other = (await _login(asvs_client, account.email, account.password)).cookies[
        asvs_session_cookie
    ]
    me = _cookie(asvs_session_cookie, account.session)
    new = secrets.token_urlsafe(18)
    signed_out = await asvs_client.post(
        PW_CHANGE, json={"current_password": account.password, "new_password": new}
    )
    assert signed_out.status_code == 401
    missing = await asvs_client.post(PW_CHANGE, json={"new_password": new}, headers=me)
    assert missing.status_code == 422
    wrong = await asvs_client.post(
        PW_CHANGE,
        json={"current_password": account.password + "x", "new_password": new},
        headers=me,
    )
    assert wrong.status_code == 403, wrong.text
    common = await asvs_client.post(
        PW_CHANGE,
        json={"current_password": account.password, "new_password": "password1"},
        headers=me,
    )
    assert common.status_code == 422, common.text
    changed = await asvs_client.post(
        PW_CHANGE,
        json={"current_password": account.password, "new_password": new},
        headers=me,
    )
    assert changed.status_code == 200, changed.text
    assert await _signed_in(asvs_client, asvs_session_cookie, account.session)
    assert not await _signed_in(asvs_client, asvs_session_cookie, other)
    assert (await _login(asvs_client, account.email, account.password)).status_code == 401
    assert (await _login(asvs_client, account.email, new)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.asvs("V6.2.8")
async def test_password_is_checked_exactly_as_typed(asvs_client: AsyncClient, asvs_sign_up) -> None:
    """No case folding, trimming or truncation: only the exact password signs in."""
    stem = secrets.token_hex(48)  # 96 characters: past bcrypt's 72-byte cut
    password = f" Mixed{stem}Case "
    account: Account = await asvs_sign_up(password)
    for wrong in (
        password.lower(),
        password.upper(),
        password.strip(),
        password[:72],
        password[:-2] + "x ",
    ):
        resp = await _login(asvs_client, account.email, wrong)
        assert resp.status_code == 401, repr(wrong)
    assert (await _login(asvs_client, account.email, password)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.asvs("V6.3.1")
async def test_repeated_failed_sign_ins_are_rate_limited(
    asvs_client: AsyncClient, asvs_sign_up
) -> None:
    """Guessing a password soon gets 429 with Retry-After (``RATE_LIMIT_LOGIN``)."""
    from limits import parse_many  # noqa: PLC0415

    from sane_core.config import get_settings  # noqa: PLC0415

    settings = get_settings()
    if not settings.rate_limit_enabled:
        pytest.fail("RATE_LIMIT_ENABLED is off, so nothing limits password guessing")
    allowed = min(item.amount for item in parse_many(settings.rate_limit_login))
    account: Account = await asvs_sign_up()
    statuses = []
    for attempt in range(allowed + 1):
        resp = await _login(asvs_client, account.email, f"wrong-guess-{attempt}")
        statuses.append(resp.status_code)
        if resp.status_code == 429:
            break
    assert statuses[-1] == 429, statuses
    assert set(statuses[:-1]) == {401}
    assert int(resp.headers["retry-after"]) >= 1
    # The right password waits too: the limit is on attempts, not on wrong ones.
    assert (await _login(asvs_client, account.email, account.password)).status_code == 429


@pytest.mark.asyncio
@pytest.mark.asvs("V6.3.2")
async def test_no_default_accounts_sign_in(
    asvs_client: AsyncClient, asvs_allowed_origin: str, asvs_session_cookie: str
) -> None:
    """Well-known default user names and passwords open no session.

    A smoke check: Sane's own suite also checks that its migrations create no
    user. Rate-limit counters are cleared before each try, so every answer
    comes from the password check rather than the limiter. An app with
    password sign-in off has no such route at all (404), which opens no
    session either.
    """
    from sane_core.security import reset_rate_limits  # noqa: PLC0415

    domains = {"example.com", urlsplit(asvs_allowed_origin).hostname or "example.com"}
    names = ("admin", "administrator", "root", "test", "demo", "user")
    passwords = ("admin", "administrator", "root", "password", "changeme", "12345678")
    for domain in sorted(domains):
        for name in names:
            for password in passwords:
                reset_rate_limits()
                resp = await _login(asvs_client, f"{name}@{domain}", password)
                assert resp.status_code in (401, 404, 422), f"{name}@{domain} / {password!r}"
                assert asvs_session_cookie not in resp.cookies


# ---------------------------------------------------------------------------
# V7: sessions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.asvs("V7.2.1")
async def test_forged_session_tokens_are_refused(
    asvs_client: AsyncClient, asvs_sign_up, asvs_session_cookie: str
) -> None:
    """The backend checks every token: made-up or altered ones get 401."""
    account: Account = await asvs_sign_up()
    assert await _signed_in(asvs_client, asvs_session_cookie, account.session)
    flipped = account.session[:-1] + ("0" if account.session[-1] != "0" else "1")
    for token in (secrets.token_hex(32), flipped, "", "null"):
        assert not await _signed_in(asvs_client, asvs_session_cookie, token), token


@pytest.mark.asyncio
@pytest.mark.asvs("V7.2.2", "V7.2.3")
async def test_each_sign_in_gets_a_new_random_session_token(
    asvs_client: AsyncClient, asvs_sign_up, asvs_session_cookie: str
) -> None:
    """Every sign-in issues its own token, long enough to hold 128 random bits."""
    account: Account = await asvs_sign_up()
    tokens = [account.session]
    for _ in range(3):
        resp = await _login(asvs_client, account.email, account.password)
        assert resp.status_code == 200
        tokens.append(resp.cookies[asvs_session_cookie])
    assert len(set(tokens)) == len(tokens)
    for token in tokens:
        # 128 bits: 32 hex characters, or 22 in URL-safe base64.
        assert len(token) >= 32 or (len(token) >= 22 and not token.isalnum()), token
        assert await _signed_in(asvs_client, asvs_session_cookie, token)


@pytest.mark.asyncio
@pytest.mark.asvs("V7.4.1")
async def test_logout_ends_the_session_on_the_server(
    asvs_client: AsyncClient, asvs_sign_up, asvs_session_cookie: str
) -> None:
    """A token kept after logout no longer works; other sessions are untouched."""
    account: Account = await asvs_sign_up()
    other = (await _login(asvs_client, account.email, account.password)).cookies[
        asvs_session_cookie
    ]
    resp = await asvs_client.post(LOGOUT, headers=_cookie(asvs_session_cookie, account.session))
    assert resp.status_code == 204
    assert not await _signed_in(asvs_client, asvs_session_cookie, account.session)
    assert await _signed_in(asvs_client, asvs_session_cookie, other)


@pytest.mark.asyncio
@pytest.mark.asvs("V7.4.2")
async def test_account_deletion_ends_every_session(
    asvs_client: AsyncClient, asvs_sign_up, asvs_session_cookie: str
) -> None:
    """Deleting the account ends all its sessions, and its password stops working."""
    account: Account = await asvs_sign_up()
    other = (await _login(asvs_client, account.email, account.password)).cookies[
        asvs_session_cookie
    ]
    resp = await asvs_client.post(
        DELETE_ME,
        json={"confirm": account.email},
        headers=_cookie(asvs_session_cookie, account.session),
    )
    assert resp.status_code == 200, resp.text
    for token in (account.session, other):
        assert not await _signed_in(asvs_client, asvs_session_cookie, token)
    assert (await _login(asvs_client, account.email, account.password)).status_code == 401


# ---------------------------------------------------------------------------
# V8, V15: authorization and what responses carry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.asvs("V8.2.1", "V8.3.1")
async def test_admin_routes_refuse_people_who_are_not_admins(
    asvs_client: AsyncClient, asvs_sign_up, asvs_session_cookie: str
) -> None:
    """Signed out is 401 and signed in without the admin flag is 403, on the API itself."""
    account: Account = await asvs_sign_up()
    signed_in = _cookie(asvs_session_cookie, account.session)
    for path in ADMIN_ROUTES:
        assert (await asvs_client.get(path)).status_code == 401, path
        resp = await asvs_client.get(path, headers=signed_in)
        assert resp.status_code == 403, path
        assert resp.json()["error"] == "admin_required"
    resp = await asvs_client.post(
        "/api/v1/admin/service-keys", json={"name": "asvs"}, headers=signed_in
    )
    assert resp.status_code in (403, 422), resp.text  # never 201


_SECRET_WORDS = ("password", "hash", "token", "secret", "otp", "recovery")


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return {k.lower() for k in value} | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


@pytest.mark.asyncio
@pytest.mark.asvs("V15.3.1")
async def test_user_responses_carry_no_secrets(
    asvs_client: AsyncClient, asvs_session_cookie: str
) -> None:
    """Sign-up, sign-in and /me answer the user without hashes, tokens or secrets."""
    local = f"asvs-{secrets.token_hex(6)}"
    email = f"{local}@example.com"
    password = secrets.token_urlsafe(18)
    signed_up = await asvs_client.post(
        REGISTER, json={"email": email, "username": local, "password": password}
    )
    if signed_up.status_code in (403, 404):
        pytest.skip("password sign-up is off or closed")
    signed_in = await _login(asvs_client, email, password)
    me = await asvs_client.get(
        ME, headers=_cookie(asvs_session_cookie, signed_in.cookies[asvs_session_cookie])
    )
    for resp in (signed_up, signed_in, me):
        assert resp.status_code in (200, 201), resp.text
        assert password not in resp.text
        leaks = {k for k in _keys(resp.json()) if any(w in k for w in _SECRET_WORDS)}
        assert not leaks, (resp.request.url.path, leaks)
