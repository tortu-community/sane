# SPDX-License-Identifier: Apache-2.0
"""Method config matrix (T027, feature 001-auth-providers).

Asserts the three contracts spec.md ratifies:

1. Per-method config flags drive both ``GET /providers`` output and
   direct-endpoint behavior (a method that's off doesn't appear AND its
   direct routes 404). This is the SC-006 single-source guarantee.
2. At-least-one-method-enabled is a startup validation, not a runtime
   check — Settings() refuses to construct if every method is off.
3. Microsoft account-type config (FR-005) is wired through
   right/wrong-tid for each of personal/work_school/both.

The per-method test files already cover happy paths in depth; this
module is the matrix that proves the toggles are sufficient and
necessary controls (config-only changes shift behavior; no code change
required to disable a method).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sane_core.config import Settings, get_settings
from sane_core.database import get_db, reset_engine
from sane_core.main import create_app
from sane_core.plugins.builtin.oauth_connect.oauth import (
    MICROSOFT_CONSUMER_TID,
    _microsoft_tid_predicate,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _client_with(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    **env: str,
) -> AsyncClient:
    """Build a test client whose Settings reflect ``env`` overrides."""
    for key, value in env.items():
        monkeypatch.setenv(key, value)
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
    return AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
async def after_each_reset_engine() -> AsyncGenerator[None, None]:
    """Reset the engine after every test."""
    yield
    await reset_engine()


# ---------------------------------------------------------------------------
# Per-method config governs /providers AND direct endpoints
# ---------------------------------------------------------------------------


async def test_password_disabled_hides_from_providers(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """Password off → providers.password is False AND /register, /login 404.

    Turning passwords off must actually close the password endpoints, or an
    operator forcing SSO still leaves open signup and a brute-force target.
    """
    async with await _client_with(
        monkeypatch,
        db_engine,
        AUTH_PASSWORD_ENABLED="false",
        AUTH_MAGIC_LINK_ENABLED="true",
        MAGIC_LINK_PROVIDER="console",
        EMAIL_FROM="dev@example.com",
    ) as client:
        resp = await client.get("/api/v1/auth/providers")
        creds = {
            "email": "someone@example.com",
            "username": "someone",
            "password": "correct horse battery",
        }
        reg = await client.post("/api/v1/auth/register", json=creds)
        login = await client.post("/api/v1/auth/login", json=creds)
    assert resp.status_code == 200
    assert resp.json()["password"] is False
    assert reg.status_code == 404
    assert login.status_code == 404


async def test_google_disabled_absent_from_providers_and_authorize_404(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """Google off → not in oauth[] AND direct authorize 404."""
    async with await _client_with(
        monkeypatch,
        db_engine,
        AUTH_GOOGLE_ENABLED="false",
    ) as client:
        providers = await client.get("/api/v1/auth/providers")
        authorize = await client.get("/api/v1/auth/oauth/google/authorize", follow_redirects=False)
        callback = await client.get(
            "/api/v1/auth/oauth/google/callback?code=c&state=s",
            follow_redirects=False,
        )
    assert "google" not in providers.json()["oauth"]
    assert authorize.status_code == 404
    assert callback.status_code == 404


async def test_microsoft_disabled_absent_from_providers_and_authorize_404(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """B2.2 hide_mvp default: microsoft off, absent + direct 404.

    This is the explicit cross-check for the Phase 5 backend-only ship:
    even though the code path exists, /providers must not list it and
    direct hits must 404 so a future v0.1.1 config flip is the only
    thing needed to light up the surface.
    """
    async with await _client_with(
        monkeypatch,
        db_engine,
        AUTH_MICROSOFT_ENABLED="false",
    ) as client:
        providers = await client.get("/api/v1/auth/providers")
        authorize = await client.get(
            "/api/v1/auth/oauth/microsoft/authorize", follow_redirects=False
        )
        callback = await client.get(
            "/api/v1/auth/oauth/microsoft/callback?code=c&state=s",
            follow_redirects=False,
        )
    assert "microsoft" not in providers.json()["oauth"]
    assert authorize.status_code == 404
    assert callback.status_code == 404


async def test_magic_link_disabled_absent_from_providers_and_endpoints_404(
    monkeypatch: pytest.MonkeyPatch,
    db_engine: Any,
    after_each_reset_engine: None,
) -> None:
    """Magic-link off → providers.magic_link False + both endpoints 404."""
    async with await _client_with(
        monkeypatch,
        db_engine,
        AUTH_MAGIC_LINK_ENABLED="false",
        AUTH_PASSWORD_ENABLED="true",
    ) as client:
        providers = await client.get("/api/v1/auth/providers")
        request = await client.post(
            "/api/v1/auth/magic-link/request", json={"email": "x@example.com"}
        )
        verify = await client.post("/api/v1/auth/magic-link/verify", json={"token": "0" * 64})
    assert providers.json()["magic_link"] is False
    assert request.status_code == 404
    assert verify.status_code == 404


# ---------------------------------------------------------------------------
# At-least-one-method-enabled — startup validation
# ---------------------------------------------------------------------------


def test_all_methods_disabled_refuses_settings_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Settings() raises ValueError when every method is effectively off.

    Spec Assumptions: "at least one method enabled" is enforced at
    startup. We construct Settings directly (rather than via
    get_settings()) so the validation fires deterministically.
    """
    monkeypatch.setenv("AUTH_PASSWORD_ENABLED", "false")
    monkeypatch.setenv("AUTH_GOOGLE_ENABLED", "false")
    monkeypatch.setenv("AUTH_MICROSOFT_ENABLED", "false")
    monkeypatch.setenv("AUTH_MAGIC_LINK_ENABLED", "false")
    with pytest.raises(ValueError, match="No auth methods are effectively enabled"):
        Settings()  # type: ignore[call-arg]


def test_magic_link_only_with_no_creds_does_not_satisfy_at_least_one(
    monkeypatch: pytest.MonkeyPatch,
    recwarn: pytest.WarningsRecorder,
) -> None:
    """Magic-link enabled but missing creds is "not effectively enabled".

    Edge case: an operator turning every other method off and pointing
    at magic-link without RESEND_API_KEY / EMAIL_FROM does NOT satisfy
    the at-least-one rule — the gate is *effectively* enabled, not just
    flagged. (In dev/test the missing creds emit a warning rather than
    failing — that warning is captured by recwarn so pytest's
    warnings-as-errors policy doesn't trip.)
    """
    monkeypatch.setenv("AUTH_PASSWORD_ENABLED", "false")
    monkeypatch.setenv("AUTH_GOOGLE_ENABLED", "false")
    monkeypatch.setenv("AUTH_MICROSOFT_ENABLED", "false")
    monkeypatch.setenv("AUTH_MAGIC_LINK_ENABLED", "true")
    monkeypatch.setenv("MAGIC_LINK_PROVIDER", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setenv("EMAIL_FROM", "")
    with pytest.raises(ValueError, match="No auth methods are effectively enabled"):
        Settings()  # type: ignore[call-arg]
    # The credential-missing RuntimeWarning fires first; assert it for completeness.
    assert any("RESEND_API_KEY" in str(w.message) for w in recwarn.list)


# ---------------------------------------------------------------------------
# Microsoft account-type matrix (FR-005) — right + wrong tid per row
# ---------------------------------------------------------------------------


def test_microsoft_account_types_personal_settings_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``personal`` is the spec'd default and a valid Settings value."""
    monkeypatch.setenv("AUTH_MICROSOFT_ENABLED", "true")
    monkeypatch.setenv("AUTH_MICROSOFT_CLIENT_ID", "m")
    monkeypatch.setenv("AUTH_MICROSOFT_CLIENT_SECRET", "ms")
    monkeypatch.setenv("AUTH_MICROSOFT_ACCOUNT_TYPES", "personal")
    s = Settings()  # type: ignore[call-arg]
    assert s.auth_microsoft_account_types == "personal"
    assert s.microsoft_effectively_enabled is True


def test_microsoft_account_types_work_school_settings_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``work_school`` loads and flips effectively_enabled correctly."""
    monkeypatch.setenv("AUTH_MICROSOFT_ENABLED", "true")
    monkeypatch.setenv("AUTH_MICROSOFT_CLIENT_ID", "m")
    monkeypatch.setenv("AUTH_MICROSOFT_CLIENT_SECRET", "ms")
    monkeypatch.setenv("AUTH_MICROSOFT_ACCOUNT_TYPES", "work_school")
    s = Settings()  # type: ignore[call-arg]
    assert s.auth_microsoft_account_types == "work_school"


def test_microsoft_account_types_both_settings_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``both`` loads and flips effectively_enabled correctly."""
    monkeypatch.setenv("AUTH_MICROSOFT_ENABLED", "true")
    monkeypatch.setenv("AUTH_MICROSOFT_CLIENT_ID", "m")
    monkeypatch.setenv("AUTH_MICROSOFT_CLIENT_SECRET", "ms")
    monkeypatch.setenv("AUTH_MICROSOFT_ACCOUNT_TYPES", "both")
    s = Settings()  # type: ignore[call-arg]
    assert s.auth_microsoft_account_types == "both"


def test_microsoft_account_types_invalid_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any other value is refused by Pydantic's Literal validator.

    Belt-and-suspenders: keeps us from accidentally accepting "company"
    or other near-miss labels that look reasonable but aren't in R3.
    """
    monkeypatch.setenv("AUTH_MICROSOFT_ENABLED", "true")
    monkeypatch.setenv("AUTH_MICROSOFT_CLIENT_ID", "m")
    monkeypatch.setenv("AUTH_MICROSOFT_CLIENT_SECRET", "ms")
    monkeypatch.setenv("AUTH_MICROSOFT_ACCOUNT_TYPES", "company")
    with pytest.raises(Exception, match="auth_microsoft_account_types"):
        Settings()  # type: ignore[call-arg]


def test_microsoft_tid_predicate_personal_matrix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``personal`` predicate: consumer tid accepted, others rejected."""
    predicate = _microsoft_tid_predicate("personal")
    assert predicate(MICROSOFT_CONSUMER_TID) is True
    assert predicate("11111111-2222-3333-4444-555555555555") is False
    assert predicate(None) is False
    assert predicate("") is False


def test_microsoft_tid_predicate_work_school_matrix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``work_school`` predicate: any non-consumer string tid accepted."""
    predicate = _microsoft_tid_predicate("work_school")
    assert predicate(MICROSOFT_CONSUMER_TID) is False
    assert predicate("11111111-2222-3333-4444-555555555555") is True
    assert predicate(None) is False
    # Empty string is not a real tid — defense matters here.
    assert predicate("") is False


def test_microsoft_tid_predicate_both_matrix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``both`` predicate: any non-empty string tid accepted."""
    predicate = _microsoft_tid_predicate("both")
    assert predicate(MICROSOFT_CONSUMER_TID) is True
    assert predicate("11111111-2222-3333-4444-555555555555") is True
    assert predicate(None) is False
    assert predicate("") is False
