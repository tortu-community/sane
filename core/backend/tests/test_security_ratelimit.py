"""Rate limits: one slowapi limiter, keyed by client IP, 429 in the error envelope."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from fastapi import Depends, FastAPI, Request
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request as StarletteRequest

from sane_core.config import get_settings
from sane_core.main import create_sane_app
from sane_core.security import client_ip, get_limiter, rate_limit

LOGIN = "/api/v1/auth/login"
REGISTER = "/api/v1/auth/register"
BAD_LOGIN = {"email": "nobody@example.com", "password": "wrong-password-123"}


def _assert_rate_limited(resp) -> None:
    assert resp.status_code == 429
    body = resp.json()
    assert body["error"] == "rate_limited"
    assert body["message"]
    assert body["trace_id"]
    assert int(resp.headers["retry-after"]) >= 1
    # Security headers still stamp the 429.
    assert resp.headers["x-content-type-options"] == "nosniff"


@pytest.mark.asvs("V6.3.1")
async def test_login_is_rate_limited(monkeypatch: pytest.MonkeyPatch, client: AsyncClient) -> None:
    monkeypatch.setenv("RATE_LIMIT_LOGIN", "2/minute")
    get_settings.cache_clear()
    first = await client.post(LOGIN, json=BAD_LOGIN)
    second = await client.post(LOGIN, json=BAD_LOGIN)
    third = await client.post(LOGIN, json=BAD_LOGIN)
    assert first.status_code == second.status_code == 401
    _assert_rate_limited(third)


@pytest.mark.asvs("V6.3.1")
async def test_register_is_rate_limited(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    monkeypatch.setenv("RATE_LIMIT_REGISTER", "1/minute")
    get_settings.cache_clear()
    ok = await client.post(
        REGISTER, json={"email": "a@example.com", "username": "a-user", "password": "pw-123456789"}
    )
    assert ok.status_code == 201
    over = await client.post(
        REGISTER, json={"email": "b@example.com", "username": "b-user", "password": "pw-123456789"}
    )
    _assert_rate_limited(over)


@pytest.mark.asvs("V6.3.1")
async def test_magic_link_verify_is_rate_limited(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    """The limit runs before the route, so even a disabled method is counted."""
    monkeypatch.setenv("RATE_LIMIT_MAGIC_LINK_VERIFY", "1/minute")
    get_settings.cache_clear()
    first = await client.post("/api/v1/auth/magic-link/verify", json={"token": "ab" * 32})
    assert first.status_code == 404  # magic link is off in the test env
    _assert_rate_limited(
        await client.post("/api/v1/auth/magic-link/verify", json={"token": "ab" * 32})
    )


async def test_limits_can_be_turned_off(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    monkeypatch.setenv("RATE_LIMIT_LOGIN", "1/minute")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    get_settings.cache_clear()
    for _ in range(3):
        assert (await client.post(LOGIN, json=BAD_LOGIN)).status_code == 401


async def test_scopes_count_separately(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    monkeypatch.setenv("RATE_LIMIT_LOGIN", "1/minute")
    get_settings.cache_clear()
    assert (await client.post(LOGIN, json=BAD_LOGIN)).status_code == 401
    ok = await client.post(
        REGISTER, json={"email": "c@example.com", "username": "c-user", "password": "pw-123456789"}
    )
    assert ok.status_code == 201


# ---------------------------------------------------------------------------
# rate_limit() as a dependency on any route
# ---------------------------------------------------------------------------


@pytest.fixture
async def custom_app() -> AsyncGenerator[tuple[FastAPI, AsyncClient], None]:
    app = create_sane_app()

    @app.post("/things", dependencies=[Depends(rate_limit("things.create", "2/minute"))])
    async def make_thing() -> dict:
        return {"ok": True}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield app, client


async def test_literal_limit_dependency(custom_app) -> None:
    _, client = custom_app
    assert (await client.post("/things")).status_code == 200
    assert (await client.post("/things")).status_code == 200
    _assert_rate_limited(await client.post("/things"))


async def test_slowapi_decorator_uses_the_same_envelope() -> None:
    """slowapi's own decorator works too (its route takes ``request``)."""
    app = create_sane_app()
    assert app.state.limiter is get_limiter()

    # slowapi keys decorated limits by function name for the process's life;
    # this name is used by this test only.
    @app.state.limiter.limit("1/minute")
    async def slowapi_decorated_only_here(request: Request) -> dict:
        return {"ok": True}

    app.get("/decorated")(slowapi_decorated_only_here)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/decorated")).status_code == 200
        _assert_rate_limited(await client.get("/decorated"))


def test_unknown_scope_without_a_limit_is_refused() -> None:
    with pytest.raises(ValueError, match="RATE_LIMIT_NO_SUCH_THING"):
        rate_limit("no.such-thing")


def test_malformed_literal_limit_is_refused() -> None:
    with pytest.raises(ValueError):
        rate_limit("things", "lots")


# ---------------------------------------------------------------------------
# Client IP and trusted proxies
# ---------------------------------------------------------------------------


def _request(peer: str | None, xff: str | None = None) -> StarletteRequest:
    headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": headers,
        "client": (peer, 1234) if peer is not None else None,
    }
    return StarletteRequest(scope)


def test_forwarded_header_ignored_by_default() -> None:
    assert client_ip(_request("10.0.0.2", "203.0.113.9")) == "10.0.0.2"


def test_no_client_is_unknown() -> None:
    assert client_ip(_request(None)) == "unknown"


def test_trusted_proxy_hands_over_the_right_most_untrusted_hop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8, 192.0.2.1")
    get_settings.cache_clear()
    # The client forged the left-most hop; the proxy appended the real one.
    req = _request("10.0.0.2", "198.51.100.7, 203.0.113.9, 192.0.2.1")
    assert client_ip(req) == "203.0.113.9"


def test_trusted_proxy_without_forwarded_header_is_the_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8")
    get_settings.cache_clear()
    assert client_ip(_request("10.0.0.2")) == "10.0.0.2"


def test_all_hops_trusted_gives_the_left_most(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8")
    get_settings.cache_clear()
    assert client_ip(_request("10.0.0.2", "10.0.0.9, 10.0.0.3")) == "10.0.0.9"


def test_untrusted_peer_cannot_forward(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8")
    get_settings.cache_clear()
    assert client_ip(_request("203.0.113.5", "198.51.100.7")) == "203.0.113.5"


def test_garbage_hop_is_not_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8")
    get_settings.cache_clear()
    assert client_ip(_request("10.0.0.2", "not-an-ip")) == "not-an-ip"


async def test_ips_behind_a_trusted_proxy_count_separately(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    monkeypatch.setenv("RATE_LIMIT_LOGIN", "1/minute")
    monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1")
    get_settings.cache_clear()
    a = await client.post(LOGIN, json=BAD_LOGIN, headers={"X-Forwarded-For": "203.0.113.1"})
    b = await client.post(LOGIN, json=BAD_LOGIN, headers={"X-Forwarded-For": "203.0.113.2"})
    assert a.status_code == b.status_code == 401
    again = await client.post(LOGIN, json=BAD_LOGIN, headers={"X-Forwarded-For": "203.0.113.1"})
    _assert_rate_limited(again)
