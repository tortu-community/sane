# SPDX-License-Identifier: Apache-2.0
"""Tests for Microsoft OAuth (T024, feature 001-auth-providers).

Mirrors :mod:`tests.auth.test_oauth_google` with provider-mocked JWKS and
in-process signed test tokens — the network is never touched. Adds the
Microsoft-specific surface from research.md R3:

- Authority selection per ``AUTH_MICROSOFT_ACCOUNT_TYPES`` (personal |
  work_school | both) drives the authorize / token / JWKS URLs.
- App-side ``tid`` claim enforcement on the ID token regardless of which
  authority was used — defense in depth (FR-005).
- Email claim required on the token (Microsoft personal tokens are
  considered verified by virtue of the consent + tid surface).
- FR-014 sealed-cookie ``next`` validation (same rules as Google).
- ``GET /providers`` omits ``microsoft`` from ``oauth`` when disabled, and
  direct calls to authorize/callback 404 when disabled (B2.2 hide_mvp).
"""

from __future__ import annotations

import re
import time
from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from httpx import ASGITransport, AsyncClient
from joserfc import jwt as joserfc_jwt
from joserfc.jwk import RSAKey
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sane_core.auth.deps import SESSION_COOKIE_NAME
from sane_core.auth.models import ExternalIdentity, Session, User
from sane_core.auth.service import create_user
from sane_core.config import get_settings
from sane_core.database import get_db, reset_engine
from sane_core.main import create_app
from sane_core.plugins.builtin.oauth_connect import oauth as oauth_mod
from sane_core.plugins.builtin.oauth_connect.oauth import MICROSOFT_CONSUMER_TID, _seal_state

# Single shared RSA key per module — JWKS is the public half.
_TEST_KEY = RSAKey.generate_key(2048, parameters={"kid": "ms-test-key-1"})
_TEST_JWKS = {"keys": [_TEST_KEY.as_dict(private=False)]}

MS_CLIENT_ID = "ms-client-id"
MS_CLIENT_SECRET = "ms-client-secret"

WORK_TENANT_ID = "11111111-2222-3333-4444-555555555555"

# Real Entra ID v2.0 tokens carry the issuing tenant in ``iss``
# (``https://login.microsoftonline.com/{tid}/v2.0``) whichever authority the
# app used. ``_mint_id_token`` builds that form from ``tid`` unless a test
# passes ``iss`` explicitly. The literal authority forms below never appear
# on a real token and must be refused (H6).
ISS_LITERAL_CONSUMERS = "https://login.microsoftonline.com/consumers/v2.0"
ISS_LITERAL_ORGANIZATIONS = "https://login.microsoftonline.com/organizations/v2.0"


def _real_iss(tid: str) -> str:
    return f"https://login.microsoftonline.com/{tid}/v2.0"


# ---------------------------------------------------------------------------
# Fixture factory — install Microsoft env + db wiring + httpx test client
# ---------------------------------------------------------------------------


async def _build_client(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    *,
    account_types: str = "personal",
    enabled: bool = True,
) -> tuple[AsyncClient, async_sessionmaker]:
    """Return ``(client, sessionmaker)`` for a Microsoft-configured app.

    The Microsoft method is enabled with stable test credentials and the
    requested account-types policy. Other methods stay on the conftest
    defaults so we don't disturb baseline behavior.
    """
    monkeypatch.setenv("AUTH_MICROSOFT_ENABLED", "true" if enabled else "false")
    monkeypatch.setenv("AUTH_MICROSOFT_CLIENT_ID", MS_CLIENT_ID)
    monkeypatch.setenv("AUTH_MICROSOFT_CLIENT_SECRET", MS_CLIENT_SECRET)
    monkeypatch.setenv("AUTH_MICROSOFT_ACCOUNT_TYPES", account_types)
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
    client = AsyncClient(transport=transport, base_url="http://test")
    return client, sessionmaker


@pytest.fixture
async def after_each_reset_engine() -> AsyncGenerator[None, None]:
    """Reset the engine after every test — mirrors the providers test pattern."""
    yield
    await reset_engine()


# ---------------------------------------------------------------------------
# ID-token minting + provider patching
# ---------------------------------------------------------------------------


def _mint_id_token(
    *,
    aud: str = MS_CLIENT_ID,
    iss: str | None = None,
    sub: str = "ms-sub-1",
    email: str | None = "user@example.com",
    tid: str | None = MICROSOFT_CONSUMER_TID,
    exp_offset: int = 3600,
    preferred_username: str | None = None,
) -> str:
    """Return an RS256 ID token; ``email``/``tid`` None means claim absent."""
    now = int(time.time())
    header: dict[str, Any] = {"alg": "RS256", "kid": _TEST_KEY.kid}
    if iss is None:
        iss = _real_iss(tid) if tid is not None else ISS_LITERAL_ORGANIZATIONS
    claims: dict[str, Any] = {
        "iss": iss,
        "aud": aud,
        "sub": sub,
        "iat": now,
        "exp": now + exp_offset,
    }
    if email is not None:
        claims["email"] = email
    if tid is not None:
        claims["tid"] = tid
    if preferred_username is not None:
        claims["preferred_username"] = preferred_username
    return joserfc_jwt.encode(header, claims, _TEST_KEY)


def _patch_provider(
    monkeypatch: pytest.MonkeyPatch,
    *,
    id_token: str | None = None,
    token_resp: dict[str, Any] | None = None,
    jwks: dict[str, Any] | None = None,
) -> None:
    """Replace ``_exchange_code`` + ``_fetch_jwks`` with in-process stubs."""
    chosen_jwks = jwks if jwks is not None else _TEST_JWKS
    chosen_token_resp = (
        token_resp
        if token_resp is not None
        else {
            "access_token": "access-token-value",
            "id_token": id_token if id_token is not None else _mint_id_token(),
            "token_type": "Bearer",
            "expires_in": 3600,
        }
    )

    async def _fake_exchange(**_kwargs: Any) -> dict[str, Any]:
        return chosen_token_resp

    async def _fake_jwks(_url: str) -> dict[str, Any]:
        return chosen_jwks

    monkeypatch.setattr(oauth_mod, "_exchange_code", _fake_exchange)
    monkeypatch.setattr(oauth_mod, "_fetch_jwks", _fake_jwks)


async def _authorize_and_collect(
    client: AsyncClient,
    *,
    next_param: str | None = None,
) -> tuple[str, str]:
    """Hit ``/authorize`` and return ``(state, sealed_cookie)``."""
    url = "/api/v1/auth/oauth/microsoft/authorize"
    if next_param is not None:
        url = f"{url}?next={next_param}"
    resp = await client.get(url, follow_redirects=False)
    assert resp.status_code == 302, resp.text
    sealed = resp.cookies.get("oauth_state")
    assert sealed is not None
    target = urlparse(resp.headers["location"])
    state = parse_qs(target.query)["state"][0]
    return state, sealed


# ---------------------------------------------------------------------------
# /authorize — authority selection + sealed cookie
# ---------------------------------------------------------------------------


async def test_authorize_personal_uses_consumers_authority(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """Default ``personal`` → consumers authority + scope + PKCE."""
    client, _ = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        resp = await client.get("/api/v1/auth/oauth/microsoft/authorize", follow_redirects=False)
    assert resp.status_code == 302
    assert "oauth_state" in resp.cookies
    location = urlparse(resp.headers["location"])
    assert location.netloc == "login.microsoftonline.com"
    assert location.path == "/consumers/oauth2/v2.0/authorize"
    params = parse_qs(location.query)
    assert params["client_id"] == [MS_CLIENT_ID]
    assert params["response_type"] == ["code"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["scope"] == ["openid email profile"]
    # ``access_type`` is Google-only — should not appear on Microsoft URLs.
    assert "access_type" not in params


async def test_authorize_work_school_uses_organizations_authority(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """``work_school`` → organizations authority."""
    client, _ = await _build_client(monkeypatch, db_engine, account_types="work_school")
    async with client:
        resp = await client.get("/api/v1/auth/oauth/microsoft/authorize", follow_redirects=False)
    assert resp.status_code == 302
    location = urlparse(resp.headers["location"])
    assert location.path == "/organizations/oauth2/v2.0/authorize"


async def test_authorize_both_uses_common_authority(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """``both`` → common authority."""
    client, _ = await _build_client(monkeypatch, db_engine, account_types="both")
    async with client:
        resp = await client.get("/api/v1/auth/oauth/microsoft/authorize", follow_redirects=False)
    assert resp.status_code == 302
    location = urlparse(resp.headers["location"])
    assert location.path == "/common/oauth2/v2.0/authorize"


async def test_authorize_disabled_provider_returns_404(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """B2.2 hide_mvp: AUTH_MICROSOFT_ENABLED=false → direct call 404s."""
    client, _ = await _build_client(monkeypatch, db_engine, enabled=False)
    async with client:
        resp = await client.get("/api/v1/auth/oauth/microsoft/authorize")
    assert resp.status_code == 404


async def test_callback_disabled_provider_returns_404(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """B2.2 hide_mvp: callback also 404s when the method is disabled."""
    client, _ = await _build_client(monkeypatch, db_engine, enabled=False)
    async with client:
        resp = await client.get(
            "/api/v1/auth/oauth/microsoft/callback?code=c&state=s",
            follow_redirects=False,
        )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# /callback — happy paths (personal + both)
# ---------------------------------------------------------------------------


async def test_callback_personal_happy_path_creates_user_and_identity(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """Default ``personal`` config + consumer tid + email → user + identity."""
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(
                email="new@outlook.com",
                tid=MICROSOFT_CONSUMER_TID,
            ),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302, resp.text
    assert resp.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in resp.cookies

    async with sessionmaker() as session:
        users = (await session.execute(select(User))).scalars().all()
        assert len(users) == 1
        assert users[0].email == "new@outlook.com"
        idents = (await session.execute(select(ExternalIdentity))).scalars().all()
        assert len(idents) == 1
        assert idents[0].provider == "microsoft"
        assert idents[0].subject == "ms-sub-1"
        # Microsoft identities persist the tid claim for forensics (R3).
        assert idents[0].tenant_id == MICROSOFT_CONSUMER_TID


async def test_callback_does_not_keep_microsofts_preferred_username(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """Microsoft's ``preferred_username`` is usually an email or UPN, not a username."""
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(email="new@outlook.com", preferred_username="new@outlook.com"),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302, resp.text
    async with sessionmaker() as session:
        [user] = (await session.execute(select(User))).scalars().all()
        # A provisional name, never the email Microsoft sent; the person chooses one.
        assert re.fullmatch(r"user-[0-9a-f]{8}", user.username)
        assert user.username_provisional is True
        assert user.username_editable is True


async def test_callback_both_accepts_work_school_account(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """``both`` + work/school tid + email → signed in (tid != consumer is OK)."""
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types="both")
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(
                email="alice@contoso.com",
                tid=WORK_TENANT_ID,
            ),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in resp.cookies
    async with sessionmaker() as session:
        idents = (await session.execute(select(ExternalIdentity))).scalars().all()
        assert len(idents) == 1
        assert idents[0].tenant_id == WORK_TENANT_ID


async def test_callback_both_accepts_consumer_tid(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """``both`` + consumer tid + email → signed in (tid == consumer is also OK)."""
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types="both")
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(
                email="bob@outlook.com",
                tid=MICROSOFT_CONSUMER_TID,
            ),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/"
    async with sessionmaker() as session:
        idents = (await session.execute(select(ExternalIdentity))).scalars().all()
        assert len(idents) == 1
        assert idents[0].tenant_id == MICROSOFT_CONSUMER_TID


# ---------------------------------------------------------------------------
# /callback — tid-based refusals (FR-005)
# ---------------------------------------------------------------------------


async def test_callback_personal_refuses_work_school_tid(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """Default ``personal`` + work/school tid → oauth_rejected, no session.

    Covers the spec's primary US3 scenario: an operator's MVP config (the
    default) refuses an Entra ID work account that somehow reached the
    callback. Authority selection makes this near-impossible upstream;
    the tid check is the defense-in-depth gate research.md R3 specifies.
    """
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(
                email="alice@contoso.com",
                tid=WORK_TENANT_ID,
            ),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=oauth_rejected"
    assert SESSION_COOKIE_NAME not in resp.cookies
    async with sessionmaker() as session:
        assert (await session.execute(select(User))).first() is None
        assert (await session.execute(select(Session))).first() is None


async def test_callback_work_school_refuses_consumer_tid(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """``work_school`` + consumer tid → oauth_rejected.

    Mirror case: an operator that intends to accept only org accounts
    must refuse a personal Microsoft account even if it somehow signed
    a valid token through their authority.
    """
    client, _ = await _build_client(monkeypatch, db_engine, account_types="work_school")
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(
                email="user@outlook.com",
                tid=MICROSOFT_CONSUMER_TID,
            ),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=oauth_rejected"


async def test_callback_personal_refuses_spoofed_tid(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """An attacker-forged ``tid`` claim that doesn't match the configured
    policy is caught by the app-side predicate — even though the JWT was
    signed by the JWKS we accept (the whole point of defense in depth)."""
    client, _ = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        state, sealed = await _authorize_and_collect(client)
        # The token is signed by our test JWKS so signature/iss/aud/exp
        # all validate cleanly — only the tid policy refuses.
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(
                email="forged@example.com",
                tid="ffffffff-ffff-ffff-ffff-ffffffffffff",
            ),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=oauth_rejected"


async def test_callback_missing_tid_claim_in_work_school_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """``work_school`` requires tid to be present and non-consumer — a
    missing tid claim must refuse regardless of email validity. Without a
    tid the token's issuer can't match either, so it's refused as invalid."""
    client, _ = await _build_client(monkeypatch, db_engine, account_types="work_school")
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(
                email="user@contoso.com",
                tid=None,
            ),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=oauth_invalid"
    assert SESSION_COOKIE_NAME not in resp.cookies


# ---------------------------------------------------------------------------
# /callback — email-claim required
# ---------------------------------------------------------------------------


async def test_callback_rejects_missing_email_claim(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """Per research.md R3, a Microsoft token without an email claim is
    refused — there's no other join key for the cross-method account
    model (FR-004)."""
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(
                email=None,
                tid=MICROSOFT_CONSUMER_TID,
            ),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=oauth_rejected"
    assert SESSION_COOKIE_NAME not in resp.cookies
    async with sessionmaker() as session:
        assert (await session.execute(select(User))).first() is None


# ---------------------------------------------------------------------------
# /callback — FR-014 next-from-sealed-cookie validation
# ---------------------------------------------------------------------------


async def test_callback_uses_sealed_cookie_next_ignoring_query(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """FR-014: a ``next`` on the callback URL is ignored; sealed wins."""
    client, _ = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        state, sealed = await _authorize_and_collect(client, next_param="/workspace")
        _patch_provider(monkeypatch)
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}&next=/pwned",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/workspace"


async def test_callback_rejects_sealed_absolute_next(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """FR-014: an absolute URL forged into the sealed cookie is refused."""
    client, _ = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        state = "ms-absolute-state"
        sealed = _seal_state(
            {
                "state": state,
                "code_verifier": "c" * 64,
                "provider": "microsoft",
                "next": "https://evil.example/path",
                "redirect_uri": "http://test/api/v1/auth/oauth/microsoft/callback",
            },
            get_settings(),
        )
        client.cookies.set("oauth_state", sealed)
        _patch_provider(monkeypatch)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=oauth_invalid"
    assert SESSION_COOKIE_NAME not in resp.cookies


async def test_callback_rejects_sealed_scheme_relative_next(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """FR-014: ``//evil`` rejected."""
    client, _ = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        state = "ms-scheme-rel-state"
        sealed = _seal_state(
            {
                "state": state,
                "code_verifier": "c" * 64,
                "provider": "microsoft",
                "next": "//evil.example/path",
                "redirect_uri": "http://test/api/v1/auth/oauth/microsoft/callback",
            },
            get_settings(),
        )
        client.cookies.set("oauth_state", sealed)
        _patch_provider(monkeypatch)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=oauth_invalid"


async def test_callback_cancelled_consent_redirects_with_notice(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """Provider-side refusal (consent denied) → oauth_cancelled, no session."""
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        resp = await client.get(
            "/api/v1/auth/oauth/microsoft/callback?error=access_denied",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=oauth_cancelled"
    assert SESSION_COOKIE_NAME not in resp.cookies
    async with sessionmaker() as session:
        assert (await session.execute(select(Session))).first() is None


async def test_callback_tampered_state_redirects_with_invalid(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """State mismatch → oauth_invalid."""
    client, _ = await _build_client(monkeypatch, db_engine, account_types="personal")
    async with client:
        _state, sealed = await _authorize_and_collect(client)
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            "/api/v1/auth/oauth/microsoft/callback?code=abc&state=NOT_THE_STATE",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=oauth_invalid"


async def test_callback_work_school_email_cannot_take_over_existing_account(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """A work/school token's ``email`` is admin-set and unverified, so it must
    not link onto an existing account with that address (no takeover)."""
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types="both")
    async with sessionmaker() as session:
        await create_user(session, email="admin@example.com", password="correct horse battery")
        await session.commit()
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(
                email="admin@example.com",
                tid=WORK_TENANT_ID,
            ),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login?notice=oauth_rejected"
    assert SESSION_COOKIE_NAME not in resp.cookies
    async with sessionmaker() as session:
        assert (await session.execute(select(ExternalIdentity))).first() is None


async def test_callback_work_school_already_linked_identity_signs_in(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """The takeover guard must not lock out a work/school account that is
    already linked: a returning login by the same ``sub`` signs in."""
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types="both")
    async with sessionmaker() as session:
        user = await create_user(session, email="staff@example.com")
        session.add(
            ExternalIdentity(
                user_id=user.id,
                provider="microsoft",
                subject="ms-sub-1",
                email_at_link="staff@example.com",
                tenant_id=WORK_TENANT_ID,
            )
        )
        await session.commit()
        user_id = user.id
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(
            monkeypatch,
            id_token=_mint_id_token(email="staff@example.com", tid=WORK_TENANT_ID),
        )
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert "notice=" not in resp.headers["location"]
    assert SESSION_COOKIE_NAME in resp.cookies
    async with sessionmaker() as session:
        sessions = (await session.execute(select(Session))).scalars().all()
        assert [s.user_id for s in sessions] == [user_id]
        idents = (await session.execute(select(ExternalIdentity))).scalars().all()
        assert len(idents) == 1


# ---------------------------------------------------------------------------
# H6: the issuer is the token's own tenant, never the literal authority
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("account_types", "tid", "iss"),
    [
        ("personal", MICROSOFT_CONSUMER_TID, ISS_LITERAL_CONSUMERS),
        ("work_school", WORK_TENANT_ID, ISS_LITERAL_ORGANIZATIONS),
        # iss names one tenant, tid claims another.
        ("both", WORK_TENANT_ID, _real_iss(MICROSOFT_CONSUMER_TID)),
    ],
)
async def test_callback_refuses_issuer_not_matching_tid(  # noqa: PLR0917 - pytest fixtures + params
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
    account_types: str,
    tid: str,
    iss: str,
) -> None:
    client, sessionmaker = await _build_client(monkeypatch, db_engine, account_types=account_types)
    async with client:
        state, sealed = await _authorize_and_collect(client)
        _patch_provider(monkeypatch, id_token=_mint_id_token(tid=tid, iss=iss))
        client.cookies.set("oauth_state", sealed)
        resp = await client.get(
            f"/api/v1/auth/oauth/microsoft/callback?code=abc&state={state}",
            follow_redirects=False,
        )
    assert resp.status_code == 302
    assert SESSION_COOKIE_NAME not in resp.cookies
    async with sessionmaker() as session:
        assert (await session.execute(select(User))).scalars().all() == []
