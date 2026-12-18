"""End-to-end tests for /api/v1/connections routes."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient

from sane_core.config import get_settings
from sane_core.connections import crypto
from tests.usernames import username_for

VALID_EMAIL = "operator@example.com"
VALID_PASSWORD = "correct-horse-battery-staple"


@pytest.fixture(autouse=True)
def _master_key(monkeypatch: pytest.MonkeyPatch):
    """Configure a Fernet master key for every test in this module."""
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", key)
    get_settings.cache_clear()
    crypto.reset_cache()
    yield
    crypto.reset_cache()


async def _register(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    assert response.status_code == 201


# ---------------------------------------------------------------------------
# Auth enforcement
# ---------------------------------------------------------------------------


async def test_list_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.get("/api/v1/connections")
    assert response.status_code == 401


async def test_create_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/connections",
        json={
            "name": "x",
            "credentials": {"type": "github-pat", "token": "ghp_example_123"},
        },
    )
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


@pytest.mark.asvs("V15.3.1")
async def test_create_github_connection_returns_public_shape(
    client: AsyncClient,
) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/connections",
        json={
            "name": "personal github",
            "credentials": {
                "type": "github-pat",
                "token": "ghp_abcdef0123456789",
            },
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "personal github"
    assert body["provider_type"] == "github-pat"
    assert body["health_status"] == "unknown"
    assert "encrypted_credentials" not in body
    assert "token" not in body


async def test_create_duplicate_name_returns_409(client: AsyncClient) -> None:
    await _register(client)
    payload = {
        "name": "dup",
        "credentials": {"type": "github-pat", "token": "ghp_dup_123456789"},
    }
    first = await client.post("/api/v1/connections", json=payload)
    assert first.status_code == 201
    second = await client.post("/api/v1/connections", json=payload)
    assert second.status_code == 409


async def test_create_invalid_provider_type_returns_422(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/connections",
        json={
            "name": "bad",
            "credentials": {"type": "not-a-real-provider", "token": "x"},
        },
    )
    assert response.status_code == 422


async def test_create_when_master_key_missing_returns_503(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dev UX: if the operator forgot to set CONNECTIONS_MASTER_KEY, we tell them why."""
    await _register(client)
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", "")
    get_settings.cache_clear()
    crypto.reset_cache()

    response = await client.post(
        "/api/v1/connections",
        json={
            "name": "x",
            "credentials": {"type": "github-pat", "token": "ghp_example_123"},
        },
    )
    assert response.status_code == 503
    assert "CONNECTIONS_MASTER_KEY" in response.json()["detail"]


# ---------------------------------------------------------------------------
# List / Get
# ---------------------------------------------------------------------------


async def test_list_returns_only_owners_connections(client: AsyncClient) -> None:
    # User 1 creates two connections
    await client.post(
        "/api/v1/auth/register",
        json={"email": "u1@example.com", "username": "u1-user", "password": VALID_PASSWORD},
    )
    await client.post(
        "/api/v1/connections",
        json={"name": "u1-a", "credentials": {"type": "github-pat", "token": "ghp_u1a_12345"}},
    )
    await client.post(
        "/api/v1/connections",
        json={"name": "u1-b", "credentials": {"type": "github-pat", "token": "ghp_u1b_12345"}},
    )
    response = await client.get("/api/v1/connections")
    assert response.status_code == 200
    assert len(response.json()) == 2

    # User 1 logs out; User 2 logs in and sees nothing.
    await client.post("/api/v1/auth/logout")
    client.cookies.clear()
    await client.post(
        "/api/v1/auth/register",
        json={"email": "u2@example.com", "username": "u2-user", "password": VALID_PASSWORD},
    )
    response = await client.get("/api/v1/connections")
    assert response.status_code == 200
    assert response.json() == []


async def test_get_by_id_returns_public_shape(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/connections",
        json={"name": "x", "credentials": {"type": "github-pat", "token": "ghp_getx_12345"}},
    )
    cid = create.json()["id"]
    response = await client.get(f"/api/v1/connections/{cid}")
    assert response.status_code == 200
    assert response.json()["id"] == cid
    assert "token" not in response.json()


async def test_get_unknown_returns_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.get("/api/v1/connections/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404


@pytest.mark.asvs("V8.2.2")
async def test_get_others_connection_returns_404(client: AsyncClient) -> None:
    """Cross-user access MUST return 404 (not 403) to avoid id enumeration."""
    await client.post(
        "/api/v1/auth/register",
        json={"email": "owner@example.com", "username": "owner", "password": VALID_PASSWORD},
    )
    create = await client.post(
        "/api/v1/connections",
        json={"name": "secret", "credentials": {"type": "github-pat", "token": "ghp_cross_12345"}},
    )
    cid = create.json()["id"]
    await client.post("/api/v1/auth/logout")
    client.cookies.clear()
    await client.post(
        "/api/v1/auth/register",
        json={"email": "other@example.com", "username": "other", "password": VALID_PASSWORD},
    )
    response = await client.get(f"/api/v1/connections/{cid}")
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------


async def test_patch_updates_name(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/connections",
        json={"name": "old", "credentials": {"type": "github-pat", "token": "ghp_patch_12345"}},
    )
    cid = create.json()["id"]
    response = await client.patch(
        f"/api/v1/connections/{cid}",
        json={"name": "new"},
    )
    assert response.status_code == 200
    assert response.json()["name"] == "new"


async def test_patch_rejects_provider_type_change(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/connections",
        json={"name": "gh", "credentials": {"type": "github-pat", "token": "ghp_immut_12345"}},
    )
    cid = create.json()["id"]
    response = await client.patch(
        f"/api/v1/connections/{cid}",
        json={
            "credentials": {
                "type": "llm-anthropic",
                "api_key": "sk-ant-test",
            }
        },
    )
    assert response.status_code == 400
    assert "immutable" in response.json()["detail"]


async def test_patch_unknown_returns_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.patch(
        "/api/v1/connections/00000000-0000-0000-0000-000000000000",
        json={"name": "x"},
    )
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


async def test_delete_returns_204(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/connections",
        json={"name": "gone", "credentials": {"type": "github-pat", "token": "ghp_gone_12345"}},
    )
    cid = create.json()["id"]
    response = await client.delete(f"/api/v1/connections/{cid}")
    assert response.status_code == 204

    # Follow-up GET → 404
    response = await client.get(f"/api/v1/connections/{cid}")
    assert response.status_code == 404


async def test_delete_unknown_returns_204_idempotent(client: AsyncClient) -> None:
    await _register(client)
    response = await client.delete("/api/v1/connections/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 204


# ---------------------------------------------------------------------------
# Test endpoint
# ---------------------------------------------------------------------------


async def test_test_endpoint_returns_ok(client: AsyncClient) -> None:
    await _register(client)
    create = await client.post(
        "/api/v1/connections",
        json={"name": "t", "credentials": {"type": "github-pat", "token": "ghp_test_12345"}},
    )
    cid = create.json()["id"]
    response = await client.post(f"/api/v1/connections/{cid}/test")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert "Phase 2 stub" in body["detail"]


async def test_test_unknown_returns_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post("/api/v1/connections/00000000-0000-0000-0000-000000000000/test")
    assert response.status_code == 404
