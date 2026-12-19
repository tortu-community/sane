# SPDX-License-Identifier: Apache-2.0
"""The sign-up gate (``SIGNUP_MODE``): who may get an account at all.

Covers the settings, the rule itself, and every way an account is created:
password register, magic link, Google/Microsoft (through the shared
verified-email path and the OAuth callback).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from sane_core.auth.models import User
from sane_core.auth.service import create_user, get_or_create_user_by_verified_email
from sane_core.auth.signup import (
    SignupNotAllowedError,
    check_signup_allowed,
    email_on_allowlist,
)
from sane_core.config import Settings, get_settings
from sane_core.database import reset_engine
from sane_core.plugins.builtin.oauth_connect import oauth as oauth_mod
from sane_core.plugins.builtin.oauth_connect.magic_link import issue_token
from sane_core.plugins.builtin.oauth_connect.oauth import MICROSOFT_CONSUMER_TID
from sane_core.tenancy.groups import create_group, create_invite
from sane_core.tenancy.models import Invite
from tests.auth.test_oauth_microsoft import (
    WORK_TENANT_ID,
    _authorize_and_collect,
    _build_client,
    _mint_id_token,
    _patch_provider,
)
from tests.usernames import username_for

PASSWORD = "correct-horse-battery-staple"
REGISTER = "/api/v1/auth/register"
VERIFY = "/api/v1/auth/magic-link/verify"


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {"secret_key": "a" * 64, "env": "test"}
    return Settings(**(base | overrides))  # type: ignore[call-arg]


@pytest.fixture
def closed(monkeypatch: pytest.MonkeyPatch):
    """``closed(mode, emails=..., domains=...)`` sets the gate for this test.

    Magic link is turned on (console sender) so an allowlist has a way to
    prove an email, which keeps the allowlist-without-proof warning quiet.
    """

    def _set(mode: str, *, emails: str = "", domains: str = "") -> None:
        monkeypatch.setenv("SIGNUP_MODE", mode)
        monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", emails)
        monkeypatch.setenv("SIGNUP_ALLOWED_DOMAINS", domains)
        monkeypatch.setenv("AUTH_MAGIC_LINK_ENABLED", "true")
        monkeypatch.setenv("MAGIC_LINK_PROVIDER", "console")
        monkeypatch.setenv("EMAIL_FROM", "Sane <login@example.com>")
        get_settings.cache_clear()

    return _set


@pytest.fixture
async def _fresh_engine():
    """Reset the engine after a test that built its own app."""
    yield
    await reset_engine()


async def _owner_with_invite(
    db: AsyncSession, email: str, *, expired: bool = False, revoked: bool = False
) -> str:
    """Create a group whose admin invites *email*; return the raw invite token."""
    owner = await create_user(db, email=f"owner-{email}", password=PASSWORD)
    group = await create_group(db, owner=owner, slug=f"g-{abs(hash(email)) % 10**8}")
    issued = await create_invite(
        db, tenant_id=group.id, email=email, role_key="member", invited_by=owner
    )
    if expired:
        issued.invite.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    if revoked:
        issued.invite.revoked_at = datetime.now(UTC)
    await db.commit()
    return issued.raw_token


# -- settings --------------------------------------------------------------------


def test_default_is_open() -> None:
    assert _settings().signup_mode == "open"


def test_lists_are_parsed_lower_case() -> None:
    cfg = _settings(
        signup_mode="allowlist",
        signup_allowed_emails=" Ada@Example.com , ,bob@x.org",
        signup_allowed_domains="@Example.COM,team.example.org",
        auth_magic_link_enabled=True,
        magic_link_provider="console",
        email_from="a@example.com",
    )
    assert cfg.signup_allowed_email_set == {"ada@example.com", "bob@x.org"}
    assert cfg.signup_allowed_domain_set == {"example.com", "team.example.org"}


@pytest.mark.parametrize("entry", ["not-an-email", "@example.com", "a@b", "a@@b.com", "a@b c.com"])
def test_bad_allowed_email_is_refused(entry: str) -> None:
    with pytest.raises(ValidationError, match="SIGNUP_ALLOWED_EMAILS entry 1"):
        _settings(signup_allowed_emails=entry)


@pytest.mark.parametrize("entry", ["localhost", "exa mple.com", "-bad.com", "a@b.com", "x."])
def test_bad_allowed_domain_is_refused(entry: str) -> None:
    with pytest.raises(ValidationError, match="SIGNUP_ALLOWED_DOMAINS entry"):
        _settings(signup_allowed_domains=entry)


def test_empty_allowlist_is_refused() -> None:
    with pytest.raises(ValidationError, match="SIGNUP_MODE=allowlist needs"):
        _settings(signup_mode="allowlist")


def test_allowlist_without_a_proving_method_warns() -> None:
    with pytest.warns(RuntimeWarning, match="password sign-ups need an invite"):
        _settings(signup_mode="allowlist", signup_allowed_domains="example.com")


def test_invite_only_needs_no_list() -> None:
    assert _settings(signup_mode="invite_only").signup_mode == "invite_only"


def test_email_on_allowlist_matches_exact_addresses_and_domains() -> None:
    cfg = _settings(
        signup_mode="allowlist",
        signup_allowed_emails="ada@other.org",
        signup_allowed_domains="example.com",
        auth_magic_link_enabled=True,
        magic_link_provider="console",
        email_from="a@example.com",
    )
    assert email_on_allowlist(" ADA@other.org ", cfg)
    assert email_on_allowlist("bob@example.com", cfg)
    assert not email_on_allowlist("bob@mail.example.com", cfg)  # no subdomains
    assert not email_on_allowlist("bob@other.org", cfg)
    assert not email_on_allowlist("no-at-sign", cfg)


# -- the rule ----------------------------------------------------------------------


async def test_open_lets_anyone_in(db_session: AsyncSession) -> None:
    await check_signup_allowed(db_session, email="x@anywhere.net", email_verified=False)


async def test_invite_only_needs_an_invite(db_session: AsyncSession, closed) -> None:
    closed("invite_only")
    with pytest.raises(SignupNotAllowedError) as caught:
        await check_signup_allowed(db_session, email="ada@example.com", email_verified=True)
    assert caught.value.slug == "signup_not_allowed"
    assert caught.value.status == 403

    await _owner_with_invite(db_session, "ada@example.com")
    await check_signup_allowed(db_session, email="ADA@example.com", email_verified=True)


async def test_an_unproved_email_needs_the_invite_token(db_session: AsyncSession, closed) -> None:
    closed("allowlist", domains="example.com")
    token = await _owner_with_invite(db_session, "ada@example.com")
    for kwargs in ({}, {"invite_token": "not-the-token"}):
        with pytest.raises(SignupNotAllowedError):
            await check_signup_allowed(
                db_session, email="ada@example.com", email_verified=False, **kwargs
            )
    await check_signup_allowed(
        db_session, email="ada@example.com", email_verified=False, invite_token=token
    )
    # The token only works for the email it was sent to.
    with pytest.raises(SignupNotAllowedError):
        await check_signup_allowed(
            db_session, email="eve@example.com", email_verified=False, invite_token=token
        )


@pytest.mark.parametrize("state", ["expired", "revoked", "accepted"])
async def test_a_used_up_invite_admits_nobody(db_session: AsyncSession, closed, state: str) -> None:
    closed("invite_only")
    token = await _owner_with_invite(
        db_session, "ada@example.com", expired=state == "expired", revoked=state == "revoked"
    )
    if state == "accepted":
        await db_session.execute(update(Invite).values(accepted_at=datetime.now(UTC)))
        await db_session.commit()
    with pytest.raises(SignupNotAllowedError):
        await check_signup_allowed(db_session, email="ada@example.com", email_verified=True)
    with pytest.raises(SignupNotAllowedError):
        await check_signup_allowed(
            db_session, email="ada@example.com", email_verified=False, invite_token=token
        )


# -- the verified-email path (magic link, Google, Microsoft) -------------------------


async def test_new_account_must_pass_the_gate(db_session: AsyncSession, closed) -> None:
    closed("allowlist", domains="example.com")
    with pytest.raises(SignupNotAllowedError):
        await get_or_create_user_by_verified_email(db_session, email="eve@elsewhere.net")
    user, created = await get_or_create_user_by_verified_email(db_session, email="ada@example.com")
    assert created
    # A listed domain is not enough when the provider didn't prove the email.
    with pytest.raises(SignupNotAllowedError):
        await get_or_create_user_by_verified_email(
            db_session,
            email="bob@example.com",
            provider="microsoft",
            subject="ms-bob",
            email_verified=False,
        )
    # An existing account is never gated.
    again, created = await get_or_create_user_by_verified_email(db_session, email="ada@example.com")
    assert again.id == user.id
    assert not created


# -- password register ---------------------------------------------------------------


async def test_register_open_by_default(client: AsyncClient) -> None:
    resp = await client.post(
        REGISTER, json={"email": "ada@example.com", "username": "ada", "password": PASSWORD}
    )
    assert resp.status_code == 201


async def test_register_closed_refuses_with_one_slug(client: AsyncClient, closed) -> None:
    closed("allowlist", emails="ada@example.com")
    for email in ("ada@example.com", "eve@elsewhere.net"):  # listed or not: same answer
        resp = await client.post(
            REGISTER, json={"email": email, "username": username_for(email), "password": PASSWORD}
        )
        assert resp.status_code == 403
        body = resp.json()
        assert body["error"] == "signup_not_allowed"
        assert body["message"] == "Sign-ups are closed here."
        assert "sane_session" not in resp.cookies


async def test_register_closed_hides_taken_emails(
    client: AsyncClient, db_session: AsyncSession, closed
) -> None:
    await create_user(db_session, email="ada@example.com", password=PASSWORD)
    await db_session.commit()
    closed("invite_only")
    resp = await client.post(
        REGISTER, json={"email": "ada@example.com", "username": "ada", "password": PASSWORD}
    )
    assert resp.status_code == 403  # not 409: a closed app doesn't say who has an account
    assert resp.json()["error"] == "signup_not_allowed"


async def test_register_with_invite_token(
    client: AsyncClient, db_session: AsyncSession, closed
) -> None:
    closed("invite_only")
    token = await _owner_with_invite(db_session, "ada@example.com")
    resp = await client.post(
        REGISTER,
        json={
            "email": "ada@example.com",
            "username": "ada",
            "password": PASSWORD,
            "invite_token": token,
        },
    )
    assert resp.status_code == 201, resp.text
    # Someone else can't use it.
    resp = await client.post(
        REGISTER,
        json={
            "email": "eve@example.com",
            "username": "eve",
            "password": PASSWORD,
            "invite_token": token,
        },
    )
    assert resp.status_code == 403


# -- magic link ----------------------------------------------------------------------


async def _verify(client: AsyncClient, db_session: AsyncSession, email: str):
    _row, raw = await issue_token(db_session, email=email)
    await db_session.commit()
    return await client.post(VERIFY, json={"token": raw})


async def test_magic_link_new_account_is_gated(
    client: AsyncClient, db_session: AsyncSession, closed
) -> None:
    closed("allowlist", domains="example.com")
    refused = await _verify(client, db_session, "eve@elsewhere.net")
    assert refused.status_code == 403
    assert refused.json()["error"] == "signup_not_allowed"
    assert "sane_session" not in refused.cookies
    found = await db_session.execute(select(User).where(User.email == "eve@elsewhere.net"))
    assert found.scalar_one_or_none() is None

    ok = await _verify(client, db_session, "ada@example.com")
    assert ok.status_code == 200, ok.text


async def test_magic_link_existing_account_still_signs_in(
    client: AsyncClient, db_session: AsyncSession, closed
) -> None:
    await create_user(db_session, email="old@elsewhere.net", email_verified=True)
    await db_session.commit()
    closed("invite_only")
    resp = await _verify(client, db_session, "old@elsewhere.net")
    assert resp.status_code == 200


async def test_magic_link_invitee_gets_in(
    client: AsyncClient, db_session: AsyncSession, closed
) -> None:
    closed("invite_only")
    await _owner_with_invite(db_session, "ada@example.com")
    resp = await _verify(client, db_session, "ada@example.com")
    assert resp.status_code == 200, resp.text


# -- Google / Microsoft ----------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    [
        ("google", None, {}, True),
        ("microsoft", MICROSOFT_CONSUMER_TID, {}, True),
        ("microsoft", WORK_TENANT_ID, {"xms_edov": True}, True),
        ("microsoft", WORK_TENANT_ID, {}, False),  # admin-set, unproved email
    ],
)
async def test_oauth_account_needs_a_proved_email(
    db_session: AsyncSession, closed, case: tuple[str, str | None, dict[str, Any], bool]
) -> None:
    provider, tid, claims, admitted = case
    closed("allowlist", domains="example.com")
    request = Request({"type": "http", "headers": [], "client": ("203.0.113.9", 1234)})
    try:
        await oauth_mod._sign_in(
            db_session,
            request,
            provider=provider,
            email="ada@example.com",
            subject=f"{provider}-sub",
            tid=tid,
            claims=claims,
        )
    except SignupNotAllowedError:
        assert not admitted
    else:
        assert admitted


@pytest.mark.usefixtures("_fresh_engine")
async def test_oauth_callback_sends_a_refused_signup_to_login(
    monkeypatch: pytest.MonkeyPatch, db_engine: Any, closed
) -> None:
    closed("allowlist", domains="example.com")
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types="both")
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch, id_token=_mint_id_token(email="ada@example.com", tid=WORK_TENANT_ID)
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=signup_closed"
    assert "sane_session" not in resp.cookies
    async with sessionmaker() as session:
        assert (await session.execute(select(User))).first() is None


@pytest.mark.usefixtures("_fresh_engine")
async def test_oauth_callback_admits_a_listed_personal_account(
    monkeypatch: pytest.MonkeyPatch, db_engine: Any, closed
) -> None:
    closed("allowlist", emails="ada@outlook.com")
    client, _ = await _build_client(monkeypatch, db_engine)
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(monkeypatch, id_token=_mint_id_token(email="ada@outlook.com"))
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/"
    assert "sane_session" in resp.cookies
