# SPDX-License-Identifier: Apache-2.0
"""Connecting outside accounts through the oauth-connect plugin.

The provider's token endpoint is a mock transport on Authlib's client, so
the real code exchange runs; the stored credential is read back through
the Connections service to prove tokens land in the store, encrypted.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from authlib.integrations.httpx_client._compat import httpx2 as authlib_httpx
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from cryptography.fernet import Fernet
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.config import Settings, get_settings
from sane_core.connections import crypto
from sane_core.connections import service as connections_service
from sane_core.connections.models import Connection, ConnectionType
from sane_core.plugins.builtin.oauth_connect import connect as connect_mod
from sane_core.plugins.builtin.oauth_connect import flows
from sane_core.plugins.builtin.oauth_connect.connect import CONNECT_STATE_COOKIE
from tests.usernames import username_for

BASE = "https://app.example.com"
CALLBACK = f"{BASE}/api/v1/auth/connect/google/callback"
START = "/api/v1/auth/connect/google/start"
CALLBACK_PATH = "/api/v1/auth/connect/google/callback"
PASSWORD = "correct-horse-battery-staple"


@pytest.fixture(autouse=True)
def _connect_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("APP_BASE_URL", BASE)
    monkeypatch.setenv("OAUTH_CONNECT_GOOGLE_ENABLED", "true")
    monkeypatch.setenv("OAUTH_CONNECT_GOOGLE_CLIENT_ID", "connect-cid")
    monkeypatch.setenv("OAUTH_CONNECT_GOOGLE_CLIENT_SECRET", "connect-secret")
    monkeypatch.setenv(
        "OAUTH_CONNECT_GOOGLE_SCOPES", "openid email https://www.googleapis.com/auth/drive.readonly"
    )
    get_settings.cache_clear()
    crypto.reset_cache()
    yield
    crypto.reset_cache()


def _token_endpoint(
    monkeypatch: pytest.MonkeyPatch, status: int = 200, body: dict[str, Any] | None = None
) -> list[Any]:
    seen: list[Any] = []
    payload = (
        body
        if body is not None
        else {
            "access_token": "ya29.access",
            "refresh_token": "1//refresh-token",
            "token_type": "Bearer",
            "expires_in": 3599,
        }
    )

    def _handler(request: Any) -> Any:
        seen.append(request)
        return authlib_httpx.Response(status, json=payload)

    monkeypatch.setattr(flows, "_transport", authlib_httpx.MockTransport(_handler))
    return seen


async def _sign_in(client: AsyncClient, email: str = "owner@example.com") -> None:
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "username": username_for(email), "password": PASSWORD},
    )
    assert resp.status_code == 201, resp.text


async def _start(client: AsyncClient, query: str = "") -> tuple[str, dict[str, list[str]]]:
    resp = await client.get(f"{START}{query}", follow_redirects=False)
    assert resp.status_code == 302, resp.text
    sealed = resp.cookies.get(CONNECT_STATE_COOKIE)
    assert sealed is not None
    return sealed, parse_qs(urlparse(resp.headers["location"]).query)


async def _connections(db_session: AsyncSession) -> list[Connection]:
    return list((await db_session.execute(select(Connection))).scalars().all())


# ---------------------------------------------------------------------------
# Provider settings
# ---------------------------------------------------------------------------


async def test_providers_lists_enabled_connect_providers(client: AsyncClient) -> None:
    await _sign_in(client)
    resp = await client.get("/api/v1/auth/connect/providers")
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "id": "google",
            "connection_type": "google-oauth",
            "scopes": ["openid", "email", "https://www.googleapis.com/auth/drive.readonly"],
        }
    ]


async def test_providers_needs_a_session(client: AsyncClient) -> None:
    resp = await client.get("/api/v1/auth/connect/providers")
    assert resp.status_code == 401


async def test_providers_empty_when_connect_off(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    monkeypatch.setenv("OAUTH_CONNECT_GOOGLE_ENABLED", "false")
    get_settings.cache_clear()
    await _sign_in(client)
    assert (await client.get("/api/v1/auth/connect/providers")).json() == []


def test_connect_client_falls_back_to_sign_in_client() -> None:
    settings = Settings(
        env="test",
        secret_key="a" * 64,
        oauth_connect_google_enabled=True,
        oauth_connect_google_client_id="",
        oauth_connect_google_client_secret="",
        auth_google_enabled=True,
        auth_google_client_id="signin-cid",
        auth_google_client_secret="signin-secret",
    )
    assert settings.google_connect_effectively_enabled
    assert settings.google_connect_client_id == "signin-cid"
    assert settings.google_connect_client_secret == "signin-secret"


def test_connect_enabled_without_client_warns_in_dev() -> None:
    with pytest.warns(RuntimeWarning, match="OAUTH_CONNECT_GOOGLE_ENABLED"):
        settings = Settings(
            env="development",
            secret_key="a" * 64,
            connections_master_key=Fernet.generate_key().decode(),
            oauth_connect_google_enabled=True,
            oauth_connect_google_client_id="",
            oauth_connect_google_client_secret="",
            auth_google_enabled=False,
            auth_google_client_id="",
            auth_google_client_secret="",
            auth_magic_link_enabled=False,
        )
    assert not settings.google_connect_effectively_enabled


def test_connect_enabled_without_client_fails_in_production() -> None:
    with pytest.raises(ValueError, match="OAUTH_CONNECT_GOOGLE_ENABLED"):
        Settings(
            env="production",
            secret_key="a" * 64,
            connections_master_key=Fernet.generate_key().decode(),
            oauth_connect_google_enabled=True,
            oauth_connect_google_client_id="",
            oauth_connect_google_client_secret="",
            auth_google_enabled=False,
            auth_google_client_id="",
            auth_google_client_secret="",
            auth_magic_link_enabled=False,
        )


# ---------------------------------------------------------------------------
# Start
# ---------------------------------------------------------------------------


async def test_start_redirects_with_state_pkce_offline_and_exact_redirect(
    client: AsyncClient,
) -> None:
    await _sign_in(client)
    resp = await client.get(
        START, headers={"Host": "evil.example", "X-Forwarded-Host": "evil.example"}
    )
    assert resp.status_code == 302
    target = urlparse(resp.headers["location"])
    params = parse_qs(target.query)
    assert target.netloc == "accounts.google.com"
    assert params["client_id"] == ["connect-cid"]
    assert params["redirect_uri"] == [CALLBACK]  # from APP_BASE_URL, not Host
    assert params["code_challenge_method"] == ["S256"]
    assert params["access_type"] == ["offline"]
    assert params["prompt"] == ["consent"]
    assert params["scope"] == ["openid email https://www.googleapis.com/auth/drive.readonly"]
    sealed = flows.unseal_state(resp.cookies[CONNECT_STATE_COOKIE], get_settings())
    assert sealed is not None
    assert params["state"] == [sealed["state"]]
    assert params["code_challenge"] == [create_s256_code_challenge(sealed["code_verifier"])]
    assert sealed["name"] == "Google"
    assert sealed["next"] == "/connections"


async def test_start_needs_a_session(client: AsyncClient) -> None:
    resp = await client.get(START)
    assert resp.status_code == 401


async def test_start_unknown_or_disabled_provider_404(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    await _sign_in(client)
    assert (await client.get("/api/v1/auth/connect/dropbox/start")).status_code == 404
    monkeypatch.setenv("OAUTH_CONNECT_GOOGLE_ENABLED", "false")
    get_settings.cache_clear()
    assert (await client.get(START)).status_code == 404
    assert (await client.get(f"{CALLBACK_PATH}?code=c&state=s")).status_code == 404


async def test_start_without_master_key_is_503(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    await _sign_in(client)
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", "")
    get_settings.cache_clear()
    crypto.reset_cache()
    resp = await client.get(START)
    assert resp.status_code == 503
    assert "CONNECTIONS_MASTER_KEY" in resp.json()["detail"]


@pytest.mark.parametrize("bad_next", ["https://evil.example/x", "//evil.example", "/\\evil"])
async def test_start_unsafe_next_falls_back(client: AsyncClient, bad_next: str) -> None:
    await _sign_in(client)
    sealed, _ = await _start(client, f"?next={bad_next}")
    assert flows.unseal_state(sealed, get_settings())["next"] == "/connections"


# ---------------------------------------------------------------------------
# Callback
# ---------------------------------------------------------------------------


async def test_callback_stores_tokens_in_connections_store(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient, db_session: AsyncSession
) -> None:
    seen = _token_endpoint(monkeypatch)
    await _sign_in(client)
    _, params = await _start(client, "?name=Work%20Drive&next=/settings")
    resp = await client.get(
        f"{CALLBACK_PATH}?code=auth-code&state={params['state'][0]}", follow_redirects=False
    )
    assert resp.status_code == 302
    location = urlparse(resp.headers["location"])
    assert location.netloc == ""
    assert location.path == "/settings"
    query = parse_qs(location.query)
    assert query["connected"] == ["google"]

    # Authlib posted the code, the PKCE verifier and the exact redirect URI.
    body = parse_qs(seen[0].content.decode())
    assert body["code"] == ["auth-code"]
    assert body["redirect_uri"] == [CALLBACK]
    assert "code_verifier" in body

    rows = await _connections(db_session)
    assert len(rows) == 1
    row = rows[0]
    assert row.id == query["connection_id"][0]
    assert row.provider_type is ConnectionType.GOOGLE_OAUTH
    assert row.name == "Work Drive"
    assert "1//refresh-token" not in row.encrypted_credentials  # encrypted at rest
    creds = await connections_service.reveal_credentials_for_delegation(row)
    assert creds == {
        "type": "google-oauth",
        "client_id": "connect-cid",
        "client_secret": "connect-secret",
        "refresh_token": "1//refresh-token",
    }
    # The state cookie is cleared.
    assert CONNECT_STATE_COOKIE in resp.headers["set-cookie"]


async def test_reconnecting_same_name_replaces_tokens(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient, db_session: AsyncSession
) -> None:
    await _sign_in(client)
    for refresh in ("1//first", "1//second"):
        _token_endpoint(
            monkeypatch,
            body={"access_token": "a", "refresh_token": refresh, "token_type": "Bearer"},
        )
        _, params = await _start(client)
        resp = await client.get(f"{CALLBACK_PATH}?code=c&state={params['state'][0]}")
        assert parse_qs(urlparse(resp.headers["location"]).query)["connected"] == ["google"]
    rows = await _connections(db_session)
    assert len(rows) == 1
    await db_session.refresh(rows[0])
    creds = await connections_service.reveal_credentials_for_delegation(rows[0])
    assert creds["refresh_token"] == "1//second"


async def _refused(client: AsyncClient, url: str) -> dict[str, list[str]]:
    resp = await client.get(url, follow_redirects=False)
    assert resp.status_code == 302
    location = urlparse(resp.headers["location"])
    assert location.netloc == ""
    return {"path": [location.path], **parse_qs(location.query)}


async def test_callback_state_mismatch_refused(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient, db_session: AsyncSession
) -> None:
    seen = _token_endpoint(monkeypatch)
    await _sign_in(client)
    await _start(client)
    result = await _refused(client, f"{CALLBACK_PATH}?code=c&state=forged")
    assert result["connect_error"] == ["invalid"]
    assert seen == []
    assert await _connections(db_session) == []


async def test_callback_without_cookie_or_state_refused(client: AsyncClient) -> None:
    await _sign_in(client)
    result = await _refused(client, f"{CALLBACK_PATH}?code=c&state=s")
    assert result["connect_error"] == ["invalid"]
    await _start(client)
    result = await _refused(client, f"{CALLBACK_PATH}?code=c")
    assert result["connect_error"] == ["invalid"]


async def test_callback_for_another_user_refused(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient, db_session: AsyncSession
) -> None:
    """A flow started by one user can't store tokens on another's account."""
    seen = _token_endpoint(monkeypatch)
    await _sign_in(client, "alice@example.com")
    sealed, params = await _start(client)
    await client.post("/api/v1/auth/logout")
    await _sign_in(client, "mallory@example.com")
    client.cookies.set(CONNECT_STATE_COOKIE, sealed)
    result = await _refused(client, f"{CALLBACK_PATH}?code=c&state={params['state'][0]}")
    assert result["connect_error"] == ["invalid"]
    assert seen == []
    assert await _connections(db_session) == []


async def test_callback_for_another_provider_refused(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    await _sign_in(client)
    user_id = (await client.get("/api/v1/auth/me")).json()["id"]
    sealed = flows.seal_state(
        {
            "state": "s",
            "code_verifier": "v" * 64,
            "provider": "github",
            "user_id": user_id,
            "name": "x",
            "next": "/",
        },
        get_settings(),
    )
    client.cookies.set(CONNECT_STATE_COOKIE, sealed)
    result = await _refused(client, f"{CALLBACK_PATH}?code=c&state=s")
    assert result["connect_error"] == ["invalid"]


async def test_callback_next_on_query_is_ignored(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    _token_endpoint(monkeypatch)
    await _sign_in(client)
    _, params = await _start(client, "?next=/settings")
    result = await _refused(
        client, f"{CALLBACK_PATH}?code=c&state={params['state'][0]}&next=https://evil.example"
    )
    assert result["path"] == ["/settings"]


async def test_callback_provider_error_is_cancelled(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient, db_session: AsyncSession
) -> None:
    seen = _token_endpoint(monkeypatch)
    await _sign_in(client)
    _, params = await _start(client)
    result = await _refused(
        client, f"{CALLBACK_PATH}?error=access_denied&state={params['state'][0]}"
    )
    assert result["connect_error"] == ["cancelled"]
    assert seen == []
    assert await _connections(db_session) == []


async def test_callback_without_code_refused(client: AsyncClient) -> None:
    await _sign_in(client)
    _, params = await _start(client)
    result = await _refused(client, f"{CALLBACK_PATH}?state={params['state'][0]}")
    assert result["connect_error"] == ["invalid"]


async def test_callback_exchange_failure(
    monkeypatch: pytest.MonkeyPatch,
    client: AsyncClient,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _token_endpoint(monkeypatch, status=400, body={"error": "invalid_grant"})
    await _sign_in(client)
    _, params = await _start(client)
    with caplog.at_level(logging.INFO, logger=connect_mod.__name__):
        result = await _refused(client, f"{CALLBACK_PATH}?code=c&state={params['state'][0]}")
    assert result["connect_error"] == ["exchange_failed"]
    assert await _connections(db_session) == []
    assert any("reason=exchange_failed" in r.message for r in caplog.records)


async def test_callback_without_refresh_token(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient, db_session: AsyncSession
) -> None:
    _token_endpoint(monkeypatch, body={"access_token": "a", "token_type": "Bearer"})
    await _sign_in(client)
    _, params = await _start(client)
    result = await _refused(client, f"{CALLBACK_PATH}?code=c&state={params['state'][0]}")
    assert result["connect_error"] == ["no_refresh_token"]
    assert await _connections(db_session) == []


async def test_callback_logs_never_carry_tokens(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    _token_endpoint(monkeypatch)
    await _sign_in(client)
    _, params = await _start(client)
    with caplog.at_level(logging.DEBUG):
        await client.get(f"{CALLBACK_PATH}?code=secret-code&state={params['state'][0]}")
    # Sane's own log lines (the test client's request log echoes its URL).
    text = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("sane_core"))
    assert "outcome=ok" in text
    for secret in ("secret-code", "1//refresh-token", "ya29.access", "connect-secret"):
        assert secret not in text


async def test_callback_needs_a_session(client: AsyncClient) -> None:
    resp = await client.get(f"{CALLBACK_PATH}?code=c&state=s")
    assert resp.status_code == 401


async def test_connect_start_and_callback_are_rate_limited(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    """Start and callback share RATE_LIMIT_OAUTH_CONNECT, by client IP."""
    await _sign_in(client)
    monkeypatch.setenv("RATE_LIMIT_OAUTH_CONNECT", "2/minute")
    get_settings.cache_clear()
    await _start(client)
    first = await client.get(CALLBACK_PATH, params={"state": "x", "code": "y"})
    assert first.status_code == 302
    second = await client.get(START, follow_redirects=False)
    assert second.status_code == 429
    assert second.json()["error"] == "rate_limited"
    assert int(second.headers["retry-after"]) >= 1
