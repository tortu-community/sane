# SPDX-License-Identifier: Apache-2.0
"""Two-step sign-in: enrolling, the second step, recovery codes, turning it off."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit.models import AuditEvent
from sane_core.auth import two_step
from sane_core.auth.deps import SESSION_COOKIE_NAME
from sane_core.auth.models import Session, TotpAuthenticator, TwoStepRecoveryCode, User
from sane_core.auth.schemas import TwoStepCode
from sane_core.auth.service import (
    complete_two_step_session,
    create_session,
    get_pending_session_by_token,
    get_session_by_token,
)
from sane_core.config import get_settings
from sane_core.connections import crypto
from tests.auth.conftest import Clock, totp_code
from tests.usernames import username_for

pytestmark = pytest.mark.usefixtures("two_step_key")

EMAIL = "two-step@example.com"
PASSWORD = "correct-horse-battery-staple"
AUTH = "/api/v1/auth"
TS = f"{AUTH}/two-step"


async def _register(client: AsyncClient, email: str = EMAIL) -> None:
    resp = await client.post(
        f"{AUTH}/register",
        json={"email": email, "username": username_for(email), "password": PASSWORD},
    )
    assert resp.status_code == 201, resp.text


async def _enable(client: AsyncClient, clock: Clock) -> tuple[str, list[str]]:
    """Turn two-step on for the signed-in client; return (secret, recovery codes)."""
    resp = await client.post(f"{TS}/enroll")
    assert resp.status_code == 200, resp.text
    secret = resp.json()["secret"]
    resp = await client.post(f"{TS}/enroll/confirm", json={"code": totp_code(secret, clock.step)})
    assert resp.status_code == 200, resp.text
    return secret, resp.json()["recovery_codes"]


async def _login(client: AsyncClient, email: str = EMAIL) -> dict:
    client.cookies.clear()
    resp = await client.post(f"{AUTH}/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _actions(db_session: AsyncSession) -> list[str]:
    rows = await db_session.execute(select(AuditEvent.action).order_by(AuditEvent.occurred_at))
    return list(rows.scalars())


# ---------------------------------------------------------------------------
# Enrolling
# ---------------------------------------------------------------------------


async def test_enroll_returns_secret_and_otpauth_uri(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    resp = await client.post(f"{TS}/enroll")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["secret"]) == 32
    uri = urlparse(body["otpauth_uri"])
    assert uri.scheme == "otpauth"
    assert uri.netloc == "totp"
    query = parse_qs(uri.query)
    assert query["secret"] == [body["secret"]]
    assert query["issuer"] == ["Sane"]  # the app's name (FastAPI title)
    assert EMAIL.replace("@", "%40") in uri.path

    # Stored encrypted, not confirmed yet: two-step is still off.
    row = (await db_session.execute(select(TotpAuthenticator))).scalar_one()
    assert body["secret"] not in row.encrypted_secret
    assert crypto.decrypt(row.encrypted_secret, row.key_version) == body["secret"]
    assert row.confirmed_at is None
    status = (await client.get(TS)).json()
    assert status == {"enabled": False, "recovery_codes_left": 0, "required": False}


async def test_enroll_again_replaces_unconfirmed_secret(client: AsyncClient, clock: Clock) -> None:
    await _register(client)
    first = (await client.post(f"{TS}/enroll")).json()["secret"]
    second = (await client.post(f"{TS}/enroll")).json()["secret"]
    assert first != second
    # The first secret's code no longer confirms.
    resp = await client.post(f"{TS}/enroll/confirm", json={"code": totp_code(first, clock.step)})
    assert resp.status_code == 400
    assert resp.json()["error"] == "two_step_code_invalid"
    resp = await client.post(f"{TS}/enroll/confirm", json={"code": totp_code(second, clock.step)})
    assert resp.status_code == 200


async def test_confirm_turns_on_and_returns_ten_recovery_codes(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    _secret, codes = await _enable(client, clock)
    assert len(codes) == two_step.RECOVERY_CODE_COUNT == 10
    assert len(set(codes)) == 10
    assert all(len(c) == 19 and c.count("-") == 3 for c in codes)

    rows = (await db_session.execute(select(TwoStepRecoveryCode))).scalars().all()
    assert len(rows) == 10
    assert {r.code_hash for r in rows} == {two_step.hash_recovery_code(c) for c in codes}
    assert not any(c in {r.code_hash for r in rows} for c in codes)  # hashes only

    status = (await client.get(TS)).json()
    assert status == {"enabled": True, "recovery_codes_left": 10, "required": False}
    assert await _actions(db_session) == ["two_step.enable"]


async def test_confirm_refuses_wrong_code(client: AsyncClient, clock: Clock) -> None:
    await _register(client)
    secret = (await client.post(f"{TS}/enroll")).json()["secret"]
    wrong = "000000" if totp_code(secret, clock.step) != "000000" else "111111"
    resp = await client.post(f"{TS}/enroll/confirm", json={"code": wrong})
    assert resp.status_code == 400
    assert resp.json()["error"] == "two_step_code_invalid"
    resp = await client.post(f"{TS}/enroll/confirm", json={"code": "12ab56"})
    assert resp.status_code == 400
    assert not (await client.get(TS)).json()["enabled"]


async def test_confirm_without_enroll_is_not_started(client: AsyncClient, clock: Clock) -> None:
    await _register(client)
    resp = await client.post(f"{TS}/enroll/confirm", json={"code": "123456"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "two_step_not_started"


async def test_enroll_or_confirm_when_on_is_already_enabled(
    client: AsyncClient, clock: Clock
) -> None:
    await _register(client)
    secret, _ = await _enable(client, clock)
    resp = await client.post(f"{TS}/enroll")
    assert resp.status_code == 409
    assert resp.json()["error"] == "two_step_already_enabled"
    clock.advance(30)
    resp = await client.post(f"{TS}/enroll/confirm", json={"code": totp_code(secret, clock.step)})
    assert resp.status_code == 409
    assert resp.json()["error"] == "two_step_already_enabled"


async def test_routes_need_a_signed_in_user(client: AsyncClient) -> None:
    assert (await client.get(TS)).status_code == 401
    assert (await client.post(f"{TS}/enroll")).status_code == 401
    assert (await client.post(f"{TS}/enroll/confirm", json={"code": "123456"})).status_code == 401
    assert (await client.post(f"{TS}/recovery-codes", json={"code": "123456"})).status_code == 401
    assert (await client.post(f"{TS}/disable", json={"code": "123456"})).status_code == 401


# ---------------------------------------------------------------------------
# The second step of sign-in
# ---------------------------------------------------------------------------


async def test_login_with_two_step_needs_the_code(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    secret, _ = await _enable(client, clock)

    body = await _login(client)
    assert body == {"two_step_required": True}
    pending_token = client.cookies.get(SESSION_COOKIE_NAME)
    assert pending_token
    assert (await client.get(f"{AUTH}/me")).status_code == 401

    # The pending session is short-lived.
    pending = await get_pending_session_by_token(db_session, pending_token)
    assert pending is not None
    left = pending.expires_at - datetime.now(UTC)
    assert timedelta(minutes=9) < left <= timedelta(minutes=10)

    clock.advance(30)
    resp = await client.post(f"{TS}/verify", json={"code": totp_code(secret, clock.step)})
    assert resp.status_code == 200, resp.text
    assert resp.json()["email"] == EMAIL
    new_token = resp.cookies.get(SESSION_COOKIE_NAME)
    assert new_token and new_token != pending_token
    assert (await client.get(f"{AUTH}/me")).status_code == 200

    # The pending token died with the rotation; the new one is a full session.
    db_session.expire_all()
    assert await get_pending_session_by_token(db_session, pending_token) is None
    assert await get_session_by_token(db_session, pending_token) is None
    full = await get_session_by_token(db_session, new_token)
    assert full is not None
    assert not full.two_step_pending
    assert full.expires_at - datetime.now(UTC) > timedelta(hours=23)


async def test_codes_one_step_either_side_work_and_further_ones_dont(
    client: AsyncClient, clock: Clock
) -> None:
    await _register(client)
    secret, _ = await _enable(client, clock)
    base = clock.step

    clock.advance(30 * 10)  # well past the enrollment code's step
    now = clock.step
    await _login(client)
    for step in (now - 2, now + 2):
        resp = await client.post(f"{TS}/verify", json={"code": totp_code(secret, step)})
        assert resp.status_code == 400, step
    resp = await client.post(f"{TS}/verify", json={"code": totp_code(secret, now - 1)})
    assert resp.status_code == 200
    assert base < now - 1

    await _login(client)
    resp = await client.post(f"{TS}/verify", json={"code": totp_code(secret, now + 1)})
    assert resp.status_code == 200


async def test_a_code_works_once(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    secret, _ = await _enable(client, clock)
    clock.advance(30)
    code = totp_code(secret, clock.step)

    await _login(client)
    assert (await client.post(f"{TS}/verify", json={"code": code})).status_code == 200

    # Same code, same step, a new sign-in: refused as a replay.
    await _login(client)
    resp = await client.post(f"{TS}/verify", json={"code": code})
    assert resp.status_code == 400
    assert resp.json()["error"] == "two_step_code_invalid"
    # So is the step before it, which is older than the last code used.
    resp = await client.post(f"{TS}/verify", json={"code": totp_code(secret, clock.step - 1)})
    assert resp.status_code == 400

    # The next step's code works.
    clock.advance(30)
    resp = await client.post(f"{TS}/verify", json={"code": totp_code(secret, clock.step)})
    assert resp.status_code == 200

    row = (await db_session.execute(select(TotpAuthenticator))).scalar_one()
    assert row.last_used_step == clock.step


async def test_enrollment_code_cant_be_replayed_at_sign_in(
    client: AsyncClient, clock: Clock
) -> None:
    await _register(client)
    secret, _ = await _enable(client, clock)
    await _login(client)
    resp = await client.post(f"{TS}/verify", json={"code": totp_code(secret, clock.step)})
    assert resp.status_code == 400


async def test_failed_second_step_is_audited_without_the_code(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    secret, _ = await _enable(client, clock)
    await _login(client)
    wrong = "000000" if totp_code(secret, clock.step + 1) != "000000" else "111111"
    assert (await client.post(f"{TS}/verify", json={"code": wrong})).status_code == 400
    resp = await client.post(f"{TS}/verify", json={"recovery_code": "aaaa-bbbb-cccc-dddd"})
    assert resp.status_code == 400

    events = (
        (
            await db_session.execute(
                select(AuditEvent).where(AuditEvent.action == "two_step.sign_in.fail")
            )
        )
        .scalars()
        .all()
    )
    assert [e.details for e in events] == [{"method": "totp"}, {"method": "recovery_code"}]
    user = (await db_session.execute(select(User))).scalar_one()
    assert {e.actor_id for e in events} == {user.id}
    assert wrong not in str([e.details for e in events])
    # Still pending: a wrong code changes nothing.
    assert (await client.get(f"{AUTH}/me")).status_code == 401


async def test_recovery_code_signs_in_once(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    _secret, codes = await _enable(client, clock)

    await _login(client)
    # Case, dashes and spaces don't matter.
    typed = " " + codes[0].upper().replace("-", " ") + " "
    resp = await client.post(f"{TS}/verify", json={"recovery_code": typed})
    assert resp.status_code == 200
    assert (await client.get(TS)).json()["recovery_codes_left"] == 9

    await _login(client)
    resp = await client.post(f"{TS}/verify", json={"recovery_code": codes[0]})
    assert resp.status_code == 400
    assert "two_step.recovery_code.use" in await _actions(db_session)


async def test_verify_needs_a_pending_sign_in(client: AsyncClient, clock: Clock) -> None:
    resp = await client.post(f"{TS}/verify", json={"code": "123456"})
    assert resp.status_code == 401
    assert resp.json()["error"] == "two_step_sign_in_expired"

    # A signed-in session isn't pending either.
    await _register(client)
    resp = await client.post(f"{TS}/verify", json={"code": "123456"})
    assert resp.status_code == 401
    assert resp.json()["error"] == "two_step_sign_in_expired"


async def test_expired_pending_sign_in_must_start_over(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    secret, _ = await _enable(client, clock)
    await _login(client)
    await db_session.execute(
        update(Session)
        .where(Session.two_step_pending.is_(True))
        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    await db_session.commit()
    clock.advance(30)
    resp = await client.post(f"{TS}/verify", json={"code": totp_code(secret, clock.step)})
    assert resp.status_code == 401
    assert resp.json()["error"] == "two_step_sign_in_expired"


async def test_pending_sign_in_after_two_step_was_turned_off_must_start_over(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    secret, _ = await _enable(client, clock)
    await _login(client)
    await db_session.execute(update(TotpAuthenticator).values(confirmed_at=None))
    await db_session.commit()
    clock.advance(30)
    resp = await client.post(f"{TS}/verify", json={"code": totp_code(secret, clock.step)})
    assert resp.status_code == 401
    assert resp.json()["error"] == "two_step_sign_in_expired"


async def test_logout_ends_a_pending_sign_in(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    secret, _ = await _enable(client, clock)
    await _login(client)
    token = client.cookies.get(SESSION_COOKIE_NAME)
    assert (await client.post(f"{AUTH}/logout")).status_code == 204
    assert await get_pending_session_by_token(db_session, token) is None
    client.cookies.set(SESSION_COOKIE_NAME, token)
    clock.advance(30)
    resp = await client.post(f"{TS}/verify", json={"code": totp_code(secret, clock.step)})
    assert resp.status_code == 401


def test_code_body_needs_exactly_one_of_code_or_recovery_code() -> None:
    with pytest.raises(ValueError, match="either code or recovery_code"):
        TwoStepCode()
    with pytest.raises(ValueError, match="either code or recovery_code"):
        TwoStepCode(code="123456", recovery_code="aaaa-bbbb-cccc-dddd")


async def test_second_step_is_rate_limited_per_ip(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    await _register(client)
    await _enable(client, clock)
    monkeypatch.setenv("RATE_LIMIT_TWO_STEP", "2/minute")
    get_settings.cache_clear()
    await _login(client)
    for _ in range(2):
        assert (await client.post(f"{TS}/verify", json={"code": "000000"})).status_code == 400
    resp = await client.post(f"{TS}/verify", json={"code": "000000"})
    assert resp.status_code == 429
    assert resp.json()["error"] == "rate_limited"
    assert "Retry-After" in resp.headers


async def test_second_step_is_rate_limited_per_user_across_ips(
    app, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    """Moving to another IP doesn't buy more guesses at one account's codes."""
    await _register(client)
    await _enable(client, clock)
    monkeypatch.setenv("RATE_LIMIT_TWO_STEP", "2/minute")
    get_settings.cache_clear()
    await _login(client)
    for _ in range(2):
        assert (await client.post(f"{TS}/verify", json={"code": "000000"})).status_code == 400

    transport = ASGITransport(app=app, client=("203.0.113.9", 4000))
    async with AsyncClient(transport=transport, base_url="http://test") as other:
        await _login(other)
        resp = await other.post(f"{TS}/verify", json={"code": "000000"})
    assert resp.status_code == 429


# ---------------------------------------------------------------------------
# Recovery codes and turning it off
# ---------------------------------------------------------------------------


async def test_regenerate_recovery_codes_needs_a_current_code(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    secret, old = await _enable(client, clock)

    resp = await client.post(f"{TS}/recovery-codes", json={"code": "000000"})
    assert resp.status_code == 400
    clock.advance(30)
    resp = await client.post(f"{TS}/recovery-codes", json={"code": totp_code(secret, clock.step)})
    assert resp.status_code == 200
    new = resp.json()["recovery_codes"]
    assert len(new) == 10
    assert not set(new) & set(old)
    assert "two_step.recovery_codes.regenerate" in await _actions(db_session)

    # Old codes stop working; new ones work.
    await _login(client)
    assert (await client.post(f"{TS}/verify", json={"recovery_code": old[0]})).status_code == 400
    assert (await client.post(f"{TS}/verify", json={"recovery_code": new[0]})).status_code == 200


async def test_regenerate_or_disable_when_off_is_not_enabled(
    client: AsyncClient, clock: Clock
) -> None:
    await _register(client)
    resp = await client.post(f"{TS}/recovery-codes", json={"code": "123456"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "two_step_not_enabled"
    resp = await client.post(f"{TS}/disable", json={"code": "123456"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "two_step_not_enabled"


async def test_disable_with_a_code(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    secret, _ = await _enable(client, clock)
    assert (await client.post(f"{TS}/disable", json={"code": "000000"})).status_code == 400

    clock.advance(30)
    resp = await client.post(f"{TS}/disable", json={"code": totp_code(secret, clock.step)})
    assert resp.status_code == 204
    assert (await db_session.execute(select(TotpAuthenticator))).first() is None
    assert (await db_session.execute(select(TwoStepRecoveryCode))).first() is None
    event = (
        await db_session.execute(select(AuditEvent).where(AuditEvent.action == "two_step.disable"))
    ).scalar_one()
    assert event.details == {"method": "totp"}

    # Signing in is one step again.
    body = await _login(client)
    assert body["email"] == EMAIL


async def test_disable_with_a_recovery_code(
    client: AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    await _register(client)
    _secret, codes = await _enable(client, clock)
    resp = await client.post(f"{TS}/disable", json={"recovery_code": codes[3]})
    assert resp.status_code == 204
    assert not (await client.get(TS)).json()["enabled"]


async def test_status_says_required_for_a_sane_admin(
    client: AsyncClient, db_session: AsyncSession, request: pytest.FixtureRequest
) -> None:
    await _register(client)
    await db_session.execute(update(User).values(is_sane_admin=True))
    await db_session.commit()
    assert (await client.get(TS)).json()["required"] is False  # off in the suite
    request.getfixturevalue("admins_need_two_step")
    assert (await client.get(TS)).json()["required"] is True


# ---------------------------------------------------------------------------
# Service-level pieces
# ---------------------------------------------------------------------------


async def test_complete_two_step_session_rotates_and_extends(
    db_session: AsyncSession, clock: Clock
) -> None:
    user = User(email="svc@example.com")
    db_session.add(user)
    await db_session.flush()
    db_session.add(
        TotpAuthenticator(
            user_id=user.id,
            encrypted_secret=crypto.encrypt("JBSWY3DPEHPK3PXP"),
            key_version=1,
            confirmed_at=datetime.now(UTC),
        )
    )
    await db_session.flush()
    session, raw = await create_session(db_session, user=user)
    assert session.two_step_pending
    assert await get_session_by_token(db_session, raw) is None
    new_raw = await complete_two_step_session(db_session, session)
    assert new_raw != raw
    assert await get_session_by_token(db_session, new_raw) is session

    # A caller holding a full session may skip the second step (automation tokens).
    skipped, _ = await create_session(db_session, user=user, second_step_done=True)
    assert not skipped.two_step_pending


async def test_recovery_codes_and_totp_helpers() -> None:
    code = two_step._new_recovery_code()
    assert two_step.hash_recovery_code(code) == two_step.hash_recovery_code(code.upper())
    assert two_step._normalize_totp(" 123 456 ") == "123456"
    assert two_step._normalize_totp("12345") is None
    assert two_step.current_step(60.0) == 2
    assert two_step.current_step() == int(two_step._now() // 30)


def test_reprs_show_no_secret() -> None:
    from sane_core.auth.models import TotpAuthenticator, TwoStepRecoveryCode  # noqa: PLC0415

    auth = TotpAuthenticator(user_id="u1", encrypted_secret="ciphertext", key_version=1)
    assert repr(auth) == "<TotpAuthenticator user_id='u1' confirmed=False>"
    code = TwoStepRecoveryCode(user_id="u1", code_hash="h" * 64)
    assert repr(code) == "<TwoStepRecoveryCode user_id='u1' used=False>"
    assert "ciphertext" not in repr(auth) and "hhhh" not in repr(code)
