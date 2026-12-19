# SPDX-License-Identifier: Apache-2.0
"""Tests for Authentik sign-in (a self-hosted OIDC provider).

The provider is mocked at ``_fetch_jwks`` and ``_exchange_code`` as in the
Google and Microsoft suites; signed ID tokens are minted in-process.

Covers:
- authorize goes to Authentik's authorize path with PKCE and no
  ``prompt=select_account``
- the JWKS URL and issuer come from AUTH_AUTHENTIK_URL + AUTH_AUTHENTIK_SLUG
- happy path: new user, ``authentik`` identity row, session
- ``email_verified`` false or missing → refused
- a token from another application's issuer → refused
- AUTH_AUTHENTIK_REQUIRED_GROUP: in the group → signed in; not in it, or no
  groups claim → refused
- off, or missing settings → 404, and the providers list leaves it out
- the session keeps the groups claim with the time; signing in again while
  signed in as the same user refreshes that session (new token); groups older
  than PROVIDER_GROUPS_MAX_AGE_MINUTES are stale and match nothing
- settings validation: URL must be an origin, slug must be a plain segment
- ``preferred_username`` is the user's username, owned by Authentik: each
  sign-in refreshes it, a missing or unusable claim keeps the old one, a name
  another account has keeps the account's own (a new one gets a provisional
  name), and the person can't change it in Sane
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncGenerator
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from httpx import ASGITransport, AsyncClient
from joserfc import jwt as joserfc_jwt
from joserfc.jwk import RSAKey
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sane_core.audit.models import AuditEvent
from sane_core.auth.deps import SESSION_COOKIE_NAME, get_provider_groups
from sane_core.auth.models import ExternalIdentity, Session, User
from sane_core.auth.service import (
    PROVIDER_GROUPS_MAX_COUNT,
    clean_provider_groups,
    create_user,
    provider_groups_for,
)
from sane_core.config import Settings, get_settings
from sane_core.database import get_db, reset_engine
from sane_core.main import create_app
from sane_core.plugins.builtin.oauth_connect import oauth as oauth_mod

_TEST_KEY = RSAKey.generate_key(2048, parameters={"kid": "authentik-test-key"})
_TEST_JWKS = {"keys": [_TEST_KEY.as_dict(private=False)]}

AUTHENTIK_URL = "https://auth.example.com"
AUTHENTIK_SLUG = "bastion"
AUTHENTIK_ISSUER = f"{AUTHENTIK_URL}/application/o/{AUTHENTIK_SLUG}/"
CLIENT_ID = "authentik-client-id"
CLIENT_SECRET = "authentik-client-secret"


@pytest.fixture
async def oauth_app(
    monkeypatch: pytest.MonkeyPatch,
    db_engine,
) -> AsyncGenerator[tuple[AsyncClient, async_sessionmaker], None]:
    """Yield ``(client, sessionmaker)`` with Authentik sign-in wired up."""
    monkeypatch.setenv("AUTH_AUTHENTIK_ENABLED", "true")
    monkeypatch.setenv("AUTH_AUTHENTIK_URL", AUTHENTIK_URL)
    monkeypatch.setenv("AUTH_AUTHENTIK_SLUG", AUTHENTIK_SLUG)
    monkeypatch.setenv("AUTH_AUTHENTIK_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("AUTH_AUTHENTIK_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.delenv("AUTH_AUTHENTIK_REQUIRED_GROUP", raising=False)
    get_settings.cache_clear()

    sessionmaker = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)

    async def _get_test_db() -> AsyncGenerator[AsyncSession, None]:
        async with sessionmaker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app = create_app()
    app.dependency_overrides[get_db] = _get_test_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, sessionmaker
    app.dependency_overrides.clear()
    await reset_engine()


def _mint_id_token(
    *,
    iss: str = AUTHENTIK_ISSUER,
    sub: str = "authentik-sub-1",
    email: str = "doug@example.com",
    email_verified: bool | None = True,
    groups: list[str] | None = None,
    preferred_username: object = None,
) -> str:
    now = int(time.time())
    header: dict[str, Any] = {"alg": "RS256", "kid": _TEST_KEY.kid}
    claims: dict[str, Any] = {
        "iss": iss,
        "aud": CLIENT_ID,
        "sub": sub,
        "email": email,
        "iat": now,
        "exp": now + 3600,
    }
    if email_verified is not None:
        claims["email_verified"] = email_verified
    if groups is not None:
        claims["groups"] = groups
    if preferred_username is not None:
        claims["preferred_username"] = preferred_username
    return joserfc_jwt.encode(header, claims, _TEST_KEY)


def _patch_provider(monkeypatch: pytest.MonkeyPatch, *, id_token: str) -> list[str]:
    """Patch the network seams; return the list the JWKS URLs land in."""
    jwks_urls: list[str] = []

    async def _fake_exchange(**_kwargs: Any) -> dict[str, Any]:
        return {"access_token": "a", "id_token": id_token, "token_type": "Bearer"}

    async def _fake_jwks(url: str) -> dict[str, Any]:
        jwks_urls.append(url)
        return _TEST_JWKS

    monkeypatch.setattr(oauth_mod, "_exchange_code", _fake_exchange)
    monkeypatch.setattr(oauth_mod, "_fetch_jwks", _fake_jwks)
    return jwks_urls


async def _authorize(client: AsyncClient) -> tuple[str, str]:
    resp = await client.get("/api/v1/auth/oauth/authentik/authorize", follow_redirects=False)
    assert resp.status_code == 302, resp.text
    sealed = resp.cookies.get("oauth_state")
    assert sealed is not None
    state = parse_qs(urlparse(resp.headers["location"]).query)["state"][0]
    return state, sealed


async def _callback(client: AsyncClient, state: str, sealed: str):
    client.cookies.set("oauth_state", sealed)
    return await client.get(
        f"/api/v1/auth/oauth/authentik/callback?code=abc&state={state}",
        follow_redirects=False,
    )


# ---------------------------------------------------------------------------
# authorize
# ---------------------------------------------------------------------------


async def test_authorize_redirects_to_authentik(
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, _ = oauth_app
    resp = await client.get("/api/v1/auth/oauth/authentik/authorize", follow_redirects=False)
    assert resp.status_code == 302
    location = urlparse(resp.headers["location"])
    assert f"{location.scheme}://{location.netloc}" == AUTHENTIK_URL
    assert location.path == "/application/o/authorize/"
    params = parse_qs(location.query)
    assert params["client_id"] == [CLIENT_ID]
    assert params["code_challenge_method"] == ["S256"]
    assert params["scope"] == ["openid email profile"]
    assert params["redirect_uri"][0].endswith("/api/v1/auth/oauth/authentik/callback")
    assert "prompt" not in params


async def test_providers_endpoint_lists_authentik(
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, _ = oauth_app
    resp = await client.get("/api/v1/auth/providers")
    assert resp.status_code == 200
    assert "authentik" in resp.json()["oauth"]


# ---------------------------------------------------------------------------
# callback
# ---------------------------------------------------------------------------


async def test_callback_signs_in_new_user(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    state, sealed = await _authorize(client)
    jwks_urls = _patch_provider(monkeypatch, id_token=_mint_id_token())

    resp = await _callback(client, state, sealed)
    assert resp.status_code == 302, resp.text
    assert resp.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in resp.cookies
    assert jwks_urls == [f"{AUTHENTIK_URL}/application/o/{AUTHENTIK_SLUG}/jwks/"]

    async with sessionmaker() as session:
        users = (await session.execute(select(User))).scalars().all()
        assert [u.email for u in users] == ["doug@example.com"]
        idents = (await session.execute(select(ExternalIdentity))).scalars().all()
        assert [(i.provider, i.subject) for i in idents] == [("authentik", "authentik-sub-1")]


@pytest.mark.parametrize("email_verified", [False, None])
async def test_callback_refuses_unverified_email(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
    email_verified: bool | None,
) -> None:
    """Authentik sends email_verified=false by default; that never signs in."""
    client, sessionmaker = oauth_app
    state, sealed = await _authorize(client)
    _patch_provider(monkeypatch, id_token=_mint_id_token(email_verified=email_verified))

    resp = await _callback(client, state, sealed)
    assert resp.headers["location"] == "/login?notice=oauth_rejected"
    assert SESSION_COOKIE_NAME not in resp.cookies
    async with sessionmaker() as session:
        assert (await session.execute(select(Session))).scalars().all() == []


async def test_callback_refuses_another_applications_issuer(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    """A token issued for another Authentik application doesn't sign in here."""
    client, _ = oauth_app
    state, sealed = await _authorize(client)
    other = f"{AUTHENTIK_URL}/application/o/helm/"
    _patch_provider(monkeypatch, id_token=_mint_id_token(iss=other))

    resp = await _callback(client, state, sealed)
    assert resp.headers["location"] == "/login?notice=oauth_invalid"
    assert SESSION_COOKIE_NAME not in resp.cookies


async def test_required_group_present_signs_in(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, _ = oauth_app
    monkeypatch.setenv("AUTH_AUTHENTIK_REQUIRED_GROUP", "secure-confirmers")
    get_settings.cache_clear()
    state, sealed = await _authorize(client)
    _patch_provider(monkeypatch, id_token=_mint_id_token(groups=["staff", "secure-confirmers"]))

    resp = await _callback(client, state, sealed)
    assert resp.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in resp.cookies


@pytest.mark.parametrize("groups", [["staff"], [], None])
async def test_required_group_missing_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
    groups: list[str] | None,
) -> None:
    client, sessionmaker = oauth_app
    monkeypatch.setenv("AUTH_AUTHENTIK_REQUIRED_GROUP", "secure-confirmers")
    get_settings.cache_clear()
    state, sealed = await _authorize(client)
    _patch_provider(monkeypatch, id_token=_mint_id_token(groups=groups))

    resp = await _callback(client, state, sealed)
    assert resp.headers["location"] == "/login?notice=oauth_rejected"
    assert SESSION_COOKIE_NAME not in resp.cookies
    async with sessionmaker() as session:
        assert (await session.execute(select(User))).scalars().all() == []


# ---------------------------------------------------------------------------
# off / misconfigured
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AUTH_AUTHENTIK_ENABLED", "false"),
        ("AUTH_AUTHENTIK_SLUG", ""),
        ("AUTH_AUTHENTIK_URL", ""),
        ("AUTH_AUTHENTIK_CLIENT_SECRET", ""),
    ],
)
async def test_off_or_incomplete_returns_404(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
    name: str,
    value: str,
) -> None:
    client, _ = oauth_app
    monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    # On but incomplete is a startup warning outside production.
    warns = (
        nullcontext()
        if name == "AUTH_AUTHENTIK_ENABLED"
        else pytest.warns(RuntimeWarning, match="AUTH_AUTHENTIK_ENABLED is true")
    )
    with warns:
        resp = await client.get("/api/v1/auth/oauth/authentik/authorize")
        providers = (await client.get("/api/v1/auth/providers")).json()
    assert resp.status_code == 404
    assert "authentik" not in providers["oauth"]


@pytest.mark.parametrize(
    "url",
    [
        "https://auth.example.com/application/o/bastion/",
        "https://auth.example.com?x=1",
        "https://user@auth.example.com",
        "auth.example.com",
    ],
)
def test_url_must_be_an_origin(url: str) -> None:
    with pytest.raises(ValidationError, match="AUTH_AUTHENTIK_URL"):
        Settings(auth_authentik_url=url)


def test_url_trailing_slash_is_dropped() -> None:
    assert Settings(auth_authentik_url="https://auth.example.com/").auth_authentik_url == (
        "https://auth.example.com"
    )


@pytest.mark.parametrize("slug", ["../admin", "a/b", "bastion?x", "a b"])
def test_slug_must_be_one_segment(slug: str) -> None:
    with pytest.raises(ValidationError, match="AUTH_AUTHENTIK_SLUG"):
        Settings(auth_authentik_slug=slug)


# ---------------------------------------------------------------------------
# provider groups kept on the session
# ---------------------------------------------------------------------------


async def _sign_in_with_groups(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    groups: list[str] | None,
    *,
    sub: str = "authentik-sub-1",
    email: str = "doug@example.com",
):
    state, sealed = await _authorize(client)
    _patch_provider(monkeypatch, id_token=_mint_id_token(groups=groups, sub=sub, email=email))
    resp = await _callback(client, state, sealed)
    assert resp.status_code == 302, resp.text
    return resp


async def _all_sessions(sessionmaker: async_sessionmaker) -> list[Session]:
    async with sessionmaker() as db:
        return list((await db.execute(select(Session))).scalars().all())


async def test_sign_in_keeps_groups_on_the_session(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    await _sign_in_with_groups(client, monkeypatch, ["staff", "confirmers", "staff", 7])  # type: ignore[list-item]

    [row] = await _all_sessions(sessionmaker)
    assert row.provider_groups == ["staff", "confirmers"]
    assert row.provider_groups_from == "authentik"
    assert row.provider_groups_at is not None
    groups = provider_groups_for(row)
    assert groups.fresh
    assert groups.has("confirmers")
    assert not groups.has("admins")


async def test_no_groups_claim_keeps_an_empty_list(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    await _sign_in_with_groups(client, monkeypatch, None)

    [row] = await _all_sessions(sessionmaker)
    assert row.provider_groups == []
    assert provider_groups_for(row).fresh
    assert not provider_groups_for(row).has("confirmers")


async def test_signing_in_again_refreshes_the_same_session(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    """Removed from a group at Authentik: the next sign-in there takes it away here."""
    client, sessionmaker = oauth_app
    first = await _sign_in_with_groups(client, monkeypatch, ["confirmers"])
    old_token = first.cookies[SESSION_COOKIE_NAME]
    client.cookies.set(SESSION_COOKIE_NAME, old_token)
    [before] = await _all_sessions(sessionmaker)

    second = await _sign_in_with_groups(client, monkeypatch, ["staff"])
    new_token = second.cookies[SESSION_COOKIE_NAME]
    assert new_token != old_token

    [after] = await _all_sessions(sessionmaker)
    assert after.id == before.id
    assert after.expires_at == before.expires_at
    assert after.provider_groups == ["staff"]
    assert after.provider_groups_at >= before.provider_groups_at
    assert not provider_groups_for(after).has("confirmers")

    # The old token stopped working; the new one is the session.
    client.cookies.set(SESSION_COOKIE_NAME, old_token)
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    client.cookies.set(SESSION_COOKIE_NAME, new_token)
    assert (await client.get("/api/v1/auth/me")).status_code == 200


async def test_signing_in_as_someone_else_opens_a_new_session(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    first = await _sign_in_with_groups(client, monkeypatch, ["confirmers"])
    client.cookies.set(SESSION_COOKIE_NAME, first.cookies[SESSION_COOKIE_NAME])

    await _sign_in_with_groups(
        client, monkeypatch, ["staff"], sub="authentik-sub-2", email="pat@example.com"
    )

    rows = await _all_sessions(sessionmaker)
    assert len(rows) == 2
    by_groups = sorted(r.provider_groups or [] for r in rows)
    assert by_groups == [["confirmers"], ["staff"]]


async def test_groups_go_stale_after_the_max_age(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    monkeypatch.setenv("PROVIDER_GROUPS_MAX_AGE_MINUTES", "15")
    get_settings.cache_clear()
    await _sign_in_with_groups(client, monkeypatch, ["confirmers"])
    [row] = await _all_sessions(sessionmaker)
    assert row.provider_groups_at is not None

    later = row.provider_groups_at + timedelta(minutes=14)
    assert provider_groups_for(row, now=later).has("confirmers")
    stale = provider_groups_for(row, now=row.provider_groups_at + timedelta(minutes=16))
    assert not stale.fresh
    assert not stale.has("confirmers")
    assert stale.groups == frozenset({"confirmers"})


def test_session_without_provider_groups_is_never_fresh() -> None:
    row = Session(user_id="u", token_hash="h", expires_at=datetime.now(UTC))
    groups = provider_groups_for(row)
    assert not groups.fresh
    assert groups.source is None
    assert not groups.has("anything")


def test_groups_from_the_future_are_not_fresh() -> None:
    """A clock that ran backwards never makes old groups look new."""
    now = datetime.now(UTC)
    row = Session(
        user_id="u",
        token_hash="h",
        expires_at=now,
        provider_groups=["confirmers"],
        provider_groups_from="authentik",
        provider_groups_at=now + timedelta(hours=1),
    )
    assert not provider_groups_for(row, now=now).has("confirmers")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, []),
        ("confirmers", []),
        ({"confirmers": True}, []),
        (["a", "", "b", "a", None, 3, "x" * 256], ["a", "b"]),
        ([f"g{i}" for i in range(PROVIDER_GROUPS_MAX_COUNT + 5)], None),
    ],
)
def test_clean_provider_groups(raw: object, expected: list[str] | None) -> None:
    cleaned = clean_provider_groups(raw)
    if expected is None:
        assert len(cleaned) == PROVIDER_GROUPS_MAX_COUNT
        assert cleaned[0] == "g0"
    else:
        assert cleaned == expected


async def test_dependency_reads_the_callers_groups(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    await _sign_in_with_groups(client, monkeypatch, ["confirmers"])
    [row] = await _all_sessions(sessionmaker)
    groups = await get_provider_groups(row)
    assert groups.has("confirmers")
    assert groups.source == "authentik"


def test_a_timestamp_without_a_zone_is_read_as_utc() -> None:
    now = datetime.now(UTC)
    row = Session(
        user_id="u",
        token_hash="h",
        expires_at=now,
        provider_groups=["confirmers"],
        provider_groups_from="authentik",
        provider_groups_at=(now - timedelta(minutes=1)).replace(tzinfo=None),
    )
    groups = provider_groups_for(row, now=now)
    assert groups.has("confirmers")
    assert groups.checked_at is not None
    assert groups.checked_at.tzinfo is UTC


# ---------------------------------------------------------------------------
# the username Authentik gives (preferred_username)
# ---------------------------------------------------------------------------


async def _sign_in_as(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    preferred_username: object = None,
    sub: str = "authentik-sub-1",
    email: str = "doug@example.com",
):
    client.cookies.clear()
    state, sealed = await _authorize(client)
    token = _mint_id_token(preferred_username=preferred_username, sub=sub, email=email)
    _patch_provider(monkeypatch, id_token=token)
    resp = await _callback(client, state, sealed)
    assert resp.status_code == 302, resp.text
    return resp


async def _user(sessionmaker: async_sessionmaker, email: str = "doug@example.com") -> User:
    async with sessionmaker() as db:
        return (await db.execute(select(User).where(User.email == email))).scalar_one()


async def _username_updates(sessionmaker: async_sessionmaker) -> list[AuditEvent]:
    async with sessionmaker() as db:
        rows = await db.execute(
            select(AuditEvent).where(AuditEvent.action == "user.username.update")
        )
        return list(rows.scalars().all())


async def test_sign_in_keeps_the_username_and_me_shows_it(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    resp = await _sign_in_as(client, monkeypatch, preferred_username="  dougdaulton ")

    user = await _user(sessionmaker)
    assert user.username == "dougdaulton"
    [event] = await _username_updates(sessionmaker)
    assert event.actor_id == user.id
    assert event.target_id == user.id
    # The audit row says where the name came from, never the name itself.
    assert event.details == {"source": "authentik"}

    client.cookies.set(SESSION_COOKIE_NAME, resp.cookies[SESSION_COOKIE_NAME])
    me = (await client.get("/api/v1/auth/me")).json()
    assert me["username"] == "dougdaulton"
    assert me["email"] == "doug@example.com"


async def test_each_sign_in_refreshes_the_username(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    await _sign_in_as(client, monkeypatch, preferred_username="doug")
    await _sign_in_as(client, monkeypatch, preferred_username="doug")  # unchanged: no new row
    await _sign_in_as(client, monkeypatch, preferred_username="ddaulton")

    assert (await _user(sessionmaker)).username == "ddaulton"
    assert len(await _username_updates(sessionmaker)) == 2


async def test_refreshing_signed_in_session_also_refreshes_the_username(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    """Signing in again while signed in (the groups refresh path) updates it too."""
    client, sessionmaker = oauth_app
    first = await _sign_in_as(client, monkeypatch, preferred_username="doug")
    client.cookies.set(SESSION_COOKIE_NAME, first.cookies[SESSION_COOKIE_NAME])
    state, sealed = await _authorize(client)
    _patch_provider(monkeypatch, id_token=_mint_id_token(preferred_username="ddaulton"))
    assert (await _callback(client, state, sealed)).status_code == 302

    assert len(await _all_sessions(sessionmaker)) == 1
    assert (await _user(sessionmaker)).username == "ddaulton"


@pytest.mark.parametrize(
    "claim",
    [
        None,  # no claim at all
        "",
        "   ",
        "x" * 151,
        "doug\x00",
        "doug\u202egnirts",  # a right-to-left override
        "zero\u200bwidth",
        "two\nlines",
        42,
        ["doug"],
        {"name": "doug"},
    ],
)
async def test_missing_or_unusable_claim_keeps_the_stored_username(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
    claim: object,
) -> None:
    client, sessionmaker = oauth_app
    await _sign_in_as(client, monkeypatch, preferred_username="doug")
    await _sign_in_as(client, monkeypatch, preferred_username=claim)

    assert (await _user(sessionmaker)).username == "doug"
    assert len(await _username_updates(sessionmaker)) == 1


async def _events(sessionmaker: async_sessionmaker, action: str) -> list[AuditEvent]:
    async with sessionmaker() as db:
        rows = await db.execute(select(AuditEvent).where(AuditEvent.action == action))
        return list(rows.scalars().all())


async def _me(client: AsyncClient, resp) -> dict[str, Any]:
    client.cookies.set(SESSION_COOKIE_NAME, resp.cookies[SESSION_COOKIE_NAME])
    return (await client.get("/api/v1/auth/me")).json()


async def test_a_new_user_with_an_unusable_claim_gets_a_provisional_username(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    resp = await _sign_in_as(client, monkeypatch, preferred_username="bad\x07name")

    user = await _user(sessionmaker)
    assert re.fullmatch(r"user-[0-9a-f]{8}", user.username)
    assert user.username_provisional is True
    assert await _username_updates(sessionmaker) == []
    me = await _me(client, resp)
    # Authentik owns the name, so the person isn't asked to choose one here.
    assert (me["username_provisional"], me["username_editable"]) == (True, False)
    assert me["username_owned_by_provider"] is True


async def test_a_later_sign_in_replaces_a_provisional_username(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    await _sign_in_as(client, monkeypatch)  # no claim at all
    assert (await _user(sessionmaker)).username_provisional is True

    resp = await _sign_in_as(client, monkeypatch, preferred_username="doug")
    user = await _user(sessionmaker)
    assert (user.username, user.username_provisional) == ("doug", False)
    me = await _me(client, resp)
    assert (me["username"], me["username_provisional"], me["username_editable"]) == (
        "doug",
        False,
        False,
    )


async def test_a_name_another_account_has_doesnt_fail_the_sign_in(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A second person whose Authentik name is taken (ignoring case) keeps a provisional one."""
    client, sessionmaker = oauth_app
    await _sign_in_as(client, monkeypatch, preferred_username="pat")
    with caplog.at_level(logging.WARNING, logger="sane_core.auth.usernames"):
        resp = await _sign_in_as(
            client,
            monkeypatch,
            preferred_username="PAT",
            sub="authentik-sub-2",
            email="pat@example.com",
        )

    assert (await _user(sessionmaker)).username == "pat"
    second = await _user(sessionmaker, "pat@example.com")
    assert re.fullmatch(r"user-[0-9a-f]{8}", second.username)
    assert second.username_provisional is True
    assert (await _me(client, resp))["email"] == "pat@example.com"  # signed in all the same

    [conflict] = await _events(sessionmaker, "user.username.conflict")
    assert (conflict.actor_id, conflict.target_id) == (second.id, second.id)
    assert conflict.details == {"source": "authentik"}
    # The warning names the account by id, never the names or the email.
    [record] = [r for r in caplog.records if "username.conflict" in r.getMessage()]
    assert second.id in record.getMessage()
    assert "pat" not in record.getMessage().lower().replace("provider", "")


async def test_an_account_keeps_its_name_when_authentik_sends_a_taken_one(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    await _sign_in_as(client, monkeypatch, preferred_username="pat")
    await _sign_in_as(
        client, monkeypatch, preferred_username="sam", sub="authentik-sub-2", email="s@example.com"
    )
    # Someone renames sam to pat at Authentik: the account keeps "sam".
    await _sign_in_as(
        client, monkeypatch, preferred_username="pat", sub="authentik-sub-2", email="s@example.com"
    )

    sam = await _user(sessionmaker, "s@example.com")
    assert (sam.username, sam.username_provisional) == ("sam", False)
    assert len(await _events(sessionmaker, "user.username.conflict")) == 1


async def test_a_change_of_case_is_the_same_account_s_own_name(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    await _sign_in_as(client, monkeypatch, preferred_username="doug")
    await _sign_in_as(client, monkeypatch, preferred_username="Doug")

    assert (await _user(sessionmaker)).username == "Doug"
    assert await _events(sessionmaker, "user.username.conflict") == []


async def test_authentik_replaces_a_name_chosen_in_sane(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    """An account with a name chosen in Sane takes Authentik's once it signs in there."""
    client, sessionmaker = oauth_app
    async with sessionmaker() as db:
        await create_user(db, email="doug@example.com", email_verified=True, username="chosen-here")
        await db.commit()

    resp = await _sign_in_as(client, monkeypatch, preferred_username="doug")
    assert (await _user(sessionmaker)).username == "doug"
    me = await _me(client, resp)
    assert (me["username_owned_by_provider"], me["username_editable"]) == (True, False)


async def test_the_username_is_read_only_through_me(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    resp = await _sign_in_as(client, monkeypatch, preferred_username="doug")
    client.cookies.set(SESSION_COOKIE_NAME, resp.cookies[SESSION_COOKIE_NAME])

    patched = await client.patch("/api/v1/auth/me", json={"username": "admin"})
    assert patched.status_code == 409
    assert patched.json()["error"] == "username_not_editable"
    assert (await _user(sessionmaker)).username == "doug"


async def test_a_provisional_authentik_name_cant_be_chosen_in_sane_either(
    monkeypatch: pytest.MonkeyPatch,
    oauth_app: tuple[AsyncClient, async_sessionmaker],
) -> None:
    client, sessionmaker = oauth_app
    resp = await _sign_in_as(client, monkeypatch)  # no claim: provisional
    client.cookies.set(SESSION_COOKIE_NAME, resp.cookies[SESSION_COOKIE_NAME])

    patched = await client.patch("/api/v1/auth/me", json={"username": "doug"})
    assert patched.status_code == 409
    assert patched.json()["error"] == "username_not_editable"
    assert (await _user(sessionmaker)).username_provisional is True
