"""Tests for analytics aggregator + /api/v1/workspace/analytics router."""

from __future__ import annotations

import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient

from sane_core.config import get_settings
from sane_core.connections import crypto
from sane_core.connections.models import ConnectionType
from sane_core.plugins.sockets import host as socket_host
from sane_core.plugins.sockets.aggregate import AGGREGATE
from sane_core.registry import service as registry_service
from sane_core.registry.schemas import ManifestSchema
from sane_core.workspace import aggregator as aggregator_module
from tests.fakes.blog.adapters import ghost as ghost_module
from tests.usernames import username_for

# Tier-3 dispatch needs a core/publish + core/aggregate fulfiller bound; the
# real sane-plugin-publish / -aggregate packages were never built, so every
# test here boots the host with the test-only fake (tests/fakes/blog).
pytestmark = pytest.mark.usefixtures("fake_blog_plugins")

EMAIL = "viewer@example.com"
PASSWORD = "correct-horse-battery-staple"

GHOST_CREDS_JSON = {
    "type": "platform-ghost",
    "admin_api_url": "https://ghost.example.com/ghost/api/admin",
    "admin_api_key": (
        "5f4b1a1234567890abcdef:6a7b1c2d3e4f56789012345678901234abcdef0123456789abcdef0123456789"
    ),
}

MANIFEST = {
    "id": "sat-a",
    "name": "Satellite A",
    "version": "1.0.0",
    "type": "sane-app",
    "base_url": "https://sat-a.example.com",
    "capabilities": ["analytics"],
    "nav": [],
    "sane_api": {
        "health": "/api/v1/health",
        "analytics": "/api/v1/sane/analytics",
    },
    "required_connections": [],
    "auth": {"type": "sane-sso"},
}


@pytest.fixture(autouse=True)
def _master_key(monkeypatch: pytest.MonkeyPatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", key)
    get_settings.cache_clear()
    crypto.reset_cache()
    yield
    crypto.reset_cache()


async def _register_user(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "username": username_for(EMAIL), "password": PASSWORD},
    )
    assert response.status_code == 201


async def _register_satellite(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> str:
    async def _fetch(url, *, client=None):
        return ManifestSchema.model_validate(MANIFEST)

    monkeypatch.setattr(registry_service, "fetch_manifest", _fetch)
    response = await client.post(
        "/api/v1/registry/register", json={"base_url": MANIFEST["base_url"]}
    )
    assert response.status_code == 201
    return response.json()["id"]


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------


async def test_analytics_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.get("/api/v1/workspace/analytics")
    assert response.status_code == 401


async def test_analytics_empty_for_new_user(client: AsyncClient) -> None:
    await _register_user(client)
    response = await client.get("/api/v1/workspace/analytics")
    assert response.status_code == 200
    assert response.json() == {"rows": []}


async def test_analytics_aggregates_tier1_and_tier3(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    # Create a Ghost connection
    await client.post(
        "/api/v1/connections",
        json={"name": "my-ghost", "credentials": GHOST_CREDS_JSON},
    )
    # Register a Tier 1 satellite
    await _register_satellite(client, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if "ghost.example.com" in str(request.url):
            return httpx.Response(200, json={"meta": {"pagination": {"total": 42}}})
        if "sat-a.example.com" in str(request.url):
            return httpx.Response(200, json={"views": 1234, "subscribers": 56, "engagement": 0.18})
        return httpx.Response(500)

    real_async_client = aggregator_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(aggregator_module.httpx, "AsyncClient", fake_async_client)

    response = await client.get("/api/v1/workspace/analytics")
    assert response.status_code == 200
    rows = response.json()["rows"]
    assert len(rows) == 2
    # Stats should surface both the Ghost subscriber count and the satellite views
    by_source = {r["source"]: r for r in rows}
    assert by_source["platform-ghost"]["subscribers"] == 42
    assert by_source["sane-app"]["views"] == 1234
    assert by_source["sane-app"]["subscribers"] == 56


async def test_analytics_handles_adapter_exception(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    await client.post(
        "/api/v1/connections",
        json={"name": "g", "credentials": GHOST_CREDS_JSON},
    )

    async def boom(self):
        raise RuntimeError("stats failed")

    monkeypatch.setattr(ghost_module.GhostAdapter, "get_stats", boom)

    response = await client.get("/api/v1/workspace/analytics")
    assert response.status_code == 200
    row = response.json()["rows"][0]
    assert "RuntimeError" in row["detail"]


async def test_analytics_handles_satellite_errors(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    await _register_satellite(client, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    real_async_client = aggregator_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(aggregator_module.httpx, "AsyncClient", fake_async_client)
    response = await client.get("/api/v1/workspace/analytics")
    row = response.json()["rows"][0]
    assert "HTTP 500" in row["detail"]


async def test_analytics_handles_satellite_network_error(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    await _register_satellite(client, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    real_async_client = aggregator_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(aggregator_module.httpx, "AsyncClient", fake_async_client)
    response = await client.get("/api/v1/workspace/analytics")
    assert "Network error" in response.json()["rows"][0]["detail"]


async def test_analytics_handles_non_json_satellite(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    await _register_satellite(client, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>")

    real_async_client = aggregator_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(aggregator_module.httpx, "AsyncClient", fake_async_client)
    response = await client.get("/api/v1/workspace/analytics")
    assert "Non-JSON" in response.json()["rows"][0]["detail"]


async def test_analytics_handles_non_object_satellite_payload(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    await _register_satellite(client, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[1, 2, 3])

    real_async_client = aggregator_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(aggregator_module.httpx, "AsyncClient", fake_async_client)
    response = await client.get("/api/v1/workspace/analytics")
    assert "not a JSON object" in response.json()["rows"][0]["detail"]


async def test_analytics_reports_non_publisher_connection(client: AsyncClient) -> None:
    """Non-publisher Connection (github-pat) surfaces as 'Not a publishing platform'."""
    await _register_user(client)
    await client.post(
        "/api/v1/connections",
        json={
            "name": "gh",
            "credentials": {"type": "github-pat", "token": "ghp_nonpub_1234567890"},
        },
    )
    response = await client.get("/api/v1/workspace/analytics")
    assert response.status_code == 200
    row = response.json()["rows"][0]
    assert row["detail"] == "Not a publishing platform."


def test_aggregator_resolves_ghost_through_socket_host() -> None:
    """Tier-3 stat pulls ride core/aggregate — the plugin with id
    ``aggregate`` binds ghost (spec 003 US1); here the fake loaded by
    ``fake_blog_plugins``."""
    record = socket_host.resolve_for_connection_type(AGGREGATE, ConnectionType.PLATFORM_GHOST)
    assert record is not None
    assert record.plugin_id == "aggregate"
    assert record.binding.target_id == "ghost"
    assert socket_host.resolve_for_connection_type(AGGREGATE, ConnectionType.GITHUB_PAT) is None


async def test_analytics_503_when_master_key_missing(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", "")
    get_settings.cache_clear()
    crypto.reset_cache()
    response = await client.get("/api/v1/workspace/analytics")
    assert response.status_code == 503
