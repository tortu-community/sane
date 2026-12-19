"""Tests for publisher fan-out + /api/v1/workspace/publish router."""

from __future__ import annotations

import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient

from sane_core.config import get_settings
from sane_core.connections import crypto
from sane_core.connections.models import ConnectionType
from sane_core.plugins.sockets import host as socket_host
from sane_core.plugins.sockets.publish import PUBLISH
from sane_core.registry import service as registry_service
from sane_core.registry.schemas import ManifestSchema
from sane_core.workspace import publisher as publisher_module
from sane_core.workspace.models import PublicationAttempt, PublicationStatus
from tests.fakes.blog.adapters import ghost as ghost_module
from tests.usernames import username_for

# Tier-3 dispatch needs a core/publish + core/aggregate fulfiller bound; the
# real sane-plugin-publish / -aggregate packages were never built, so every
# test here boots the host with the test-only fake (tests/fakes/blog).
pytestmark = pytest.mark.usefixtures("fake_blog_plugins")

EMAIL = "editor@example.com"
PASSWORD = "correct-horse-battery-staple"

GHOST_CREDS_JSON = {
    "type": "platform-ghost",
    "admin_api_url": "https://ghost.example.com/ghost/api/admin",
    "admin_api_key": (
        "5f4b1a1234567890abcdef:6a7b1c2d3e4f56789012345678901234abcdef0123456789abcdef0123456789"
    ),
}

VALID_MANIFEST = {
    "id": "satellite-a",
    "name": "Satellite A",
    "version": "1.0.0",
    "type": "sane-app",
    "base_url": "https://sat-a.example.com",
    "capabilities": ["content"],
    "nav": [],
    "sane_api": {"content": "/api/v1/sane/content", "health": "/api/v1/health"},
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


async def _create_post(client: AsyncClient) -> str:
    response = await client.post(
        "/api/v1/sane/content",
        json={"slug": "hello", "title": "Hello", "body_markdown": "# hi"},
    )
    assert response.status_code == 201
    return response.json()["id"]


async def _create_ghost_connection(client: AsyncClient) -> str:
    response = await client.post(
        "/api/v1/connections",
        json={"name": "my-ghost", "credentials": GHOST_CREDS_JSON},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _register_satellite(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, *, manifest: dict = VALID_MANIFEST
) -> str:
    """Register a satellite via the registry router with a patched fetch_manifest."""

    async def _fetch(url, *, client=None):
        return ManifestSchema.model_validate(manifest)

    monkeypatch.setattr(registry_service, "fetch_manifest", _fetch)
    response = await client.post(
        "/api/v1/registry/register", json={"base_url": manifest["base_url"]}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


# ---------------------------------------------------------------------------
# Router — /api/v1/workspace/publish
# ---------------------------------------------------------------------------


async def test_publish_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/workspace/publish",
        json={"post_id": "x" * 36, "destinations": [{"connection_id": "y" * 36}]},
    )
    assert response.status_code == 401


async def test_publish_requires_destinations(client: AsyncClient) -> None:
    await _register_user(client)
    post_id = await _create_post(client)
    response = await client.post(
        "/api/v1/workspace/publish",
        json={"post_id": post_id, "destinations": []},
    )
    assert response.status_code == 422


async def test_publish_unknown_post_returns_404(client: AsyncClient) -> None:
    await _register_user(client)
    response = await client.post(
        "/api/v1/workspace/publish",
        json={
            "post_id": "00000000-0000-0000-0000-000000000000",
            "destinations": [{"connection_id": "00000000-0000-0000-0000-000000000000"}],
        },
    )
    assert response.status_code == 404


async def test_publish_destination_must_set_exactly_one_target(
    client: AsyncClient,
) -> None:
    await _register_user(client)
    post_id = await _create_post(client)

    # Neither set
    response = await client.post(
        "/api/v1/workspace/publish",
        json={"post_id": post_id, "destinations": [{}]},
    )
    assert response.status_code == 400

    # Both set
    response = await client.post(
        "/api/v1/workspace/publish",
        json={
            "post_id": post_id,
            "destinations": [{"connection_id": "a" * 36, "registered_app_id": "b" * 36}],
        },
    )
    assert response.status_code == 400


async def test_publish_unknown_connection_returns_404(client: AsyncClient) -> None:
    await _register_user(client)
    post_id = await _create_post(client)
    response = await client.post(
        "/api/v1/workspace/publish",
        json={
            "post_id": post_id,
            "destinations": [{"connection_id": "00000000-0000-0000-0000-000000000000"}],
        },
    )
    assert response.status_code == 404


async def test_publish_unknown_registered_app_returns_404(client: AsyncClient) -> None:
    await _register_user(client)
    post_id = await _create_post(client)
    response = await client.post(
        "/api/v1/workspace/publish",
        json={
            "post_id": post_id,
            "destinations": [{"registered_app_id": "00000000-0000-0000-0000-000000000000"}],
        },
    )
    assert response.status_code == 404


async def test_publish_to_tier3_ghost_happy_path(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full round trip: create connection + post, publish, verify adapter invoked."""
    await _register_user(client)
    post_id = await _create_post(client)
    conn_id = await _create_ghost_connection(client)

    # Patch the AsyncClient construction inside publisher.publish so we can
    # intercept outbound calls regardless of adapter path.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201,
            json={"posts": [{"id": "ghost-post-1", "url": "https://ghost.example.com/hello"}]},
        )

    real_async_client = publisher_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(publisher_module.httpx, "AsyncClient", fake_async_client)

    response = await client.post(
        "/api/v1/workspace/publish",
        json={"post_id": post_id, "destinations": [{"connection_id": conn_id}]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["post_id"] == post_id
    assert len(body["attempts"]) == 1
    attempt = body["attempts"][0]
    assert attempt["status"] == "succeeded"
    assert attempt["external_id"] == "ghost-post-1"
    assert attempt["external_url"] == "https://ghost.example.com/hello"
    assert attempt["connection_id"] == conn_id


async def test_publish_to_tier1_satellite_happy_path(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    post_id = await _create_post(client)
    app_id = await _register_satellite(client, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.host == "sat-a.example.com"
        return httpx.Response(201, json={"id": "sat-post-7"})

    real_async_client = publisher_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(publisher_module.httpx, "AsyncClient", fake_async_client)

    response = await client.post(
        "/api/v1/workspace/publish",
        json={"post_id": post_id, "destinations": [{"registered_app_id": app_id}]},
    )
    assert response.status_code == 200
    attempt = response.json()["attempts"][0]
    assert attempt["status"] == "succeeded"
    assert attempt["registered_app_id"] == app_id


async def test_publish_isolates_per_destination_failures(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One destination failing shouldn't block the others."""
    await _register_user(client)
    post_id = await _create_post(client)
    conn_id = await _create_ghost_connection(client)
    app_id = await _register_satellite(client, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        # Ghost path succeeds, satellite path 500s.
        if "ghost.example.com" in str(request.url):
            return httpx.Response(201, json={"posts": [{"id": "g-1", "url": "https://ghost/g-1"}]})
        return httpx.Response(500, text="boom")

    real_async_client = publisher_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(publisher_module.httpx, "AsyncClient", fake_async_client)

    response = await client.post(
        "/api/v1/workspace/publish",
        json={
            "post_id": post_id,
            "destinations": [
                {"connection_id": conn_id},
                {"registered_app_id": app_id},
            ],
        },
    )
    assert response.status_code == 200
    attempts = response.json()["attempts"]
    statuses = sorted(a["status"] for a in attempts)
    assert statuses == ["failed", "succeeded"]


async def test_publish_skips_non_publisher_connection(client: AsyncClient) -> None:
    """A github-pat connection is not a publishing platform — status=skipped."""
    await _register_user(client)
    post_id = await _create_post(client)

    conn_resp = await client.post(
        "/api/v1/connections",
        json={
            "name": "gh",
            "credentials": {"type": "github-pat", "token": "ghp_skip_1234567890"},
        },
    )
    assert conn_resp.status_code == 201
    conn_id = conn_resp.json()["id"]

    response = await client.post(
        "/api/v1/workspace/publish",
        json={"post_id": post_id, "destinations": [{"connection_id": conn_id}]},
    )
    assert response.status_code == 200
    attempt = response.json()["attempts"][0]
    assert attempt["status"] == "skipped"
    assert "not a publishing platform" in attempt["detail"]


async def test_publish_handles_adapter_exception(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If an adapter raises, the publisher records FAILED with the exception name."""
    await _register_user(client)
    post_id = await _create_post(client)
    conn_id = await _create_ghost_connection(client)

    # Monkeypatch the GhostAdapter.publish to raise
    async def exploding_publish(self, content):
        raise RuntimeError("adapter blew up")

    monkeypatch.setattr(ghost_module.GhostAdapter, "publish", exploding_publish)

    response = await client.post(
        "/api/v1/workspace/publish",
        json={"post_id": post_id, "destinations": [{"connection_id": conn_id}]},
    )
    assert response.status_code == 200
    attempt = response.json()["attempts"][0]
    assert attempt["status"] == "failed"
    assert "RuntimeError" in attempt["detail"]


async def test_publish_handles_satellite_non_json_response(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    post_id = await _create_post(client)
    app_id = await _register_satellite(client, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"ok")  # non-JSON

    real_async_client = publisher_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(publisher_module.httpx, "AsyncClient", fake_async_client)

    response = await client.post(
        "/api/v1/workspace/publish",
        json={"post_id": post_id, "destinations": [{"registered_app_id": app_id}]},
    )
    attempt = response.json()["attempts"][0]
    assert attempt["status"] == "succeeded"
    assert "non-JSON response" in attempt["detail"]


async def test_publish_handles_satellite_network_error(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    post_id = await _create_post(client)
    app_id = await _register_satellite(client, monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    real_async_client = publisher_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(publisher_module.httpx, "AsyncClient", fake_async_client)

    response = await client.post(
        "/api/v1/workspace/publish",
        json={"post_id": post_id, "destinations": [{"registered_app_id": app_id}]},
    )
    attempt = response.json()["attempts"][0]
    assert attempt["status"] == "failed"
    assert "Network error" in attempt["detail"]


async def test_publish_503_when_master_key_missing(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    post_id = await _create_post(client)
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", "")
    get_settings.cache_clear()
    crypto.reset_cache()

    response = await client.post(
        "/api/v1/workspace/publish",
        json={
            "post_id": post_id,
            "destinations": [{"connection_id": "00000000-0000-0000-0000-000000000000"}],
        },
    )
    assert response.status_code == 503


def test_publisher_resolves_ghost_through_socket_host() -> None:
    """Tier-3 dispatch rides core/publish — the plugin with id ``publish``
    binds ghost (spec 003 US1); here the fake loaded by ``fake_blog_plugins``.
    """
    record = socket_host.resolve_for_connection_type(PUBLISH, ConnectionType.PLATFORM_GHOST)
    assert record is not None
    assert record.plugin_id == "publish"
    assert record.binding.target_id == "ghost"
    # Non-publisher connection types resolve to nothing (SKIPPED row path).
    assert socket_host.resolve_for_connection_type(PUBLISH, ConnectionType.GITHUB_PAT) is None


async def test_publication_attempt_repr() -> None:
    attempt = PublicationAttempt(
        post_id="p-1",
        connection_id="c-1",
        status=PublicationStatus.SUCCEEDED,
    )
    assert "p-1" in repr(attempt)
    assert "succeeded" in repr(attempt)
