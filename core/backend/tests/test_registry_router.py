"""End-to-end tests for /api/v1/registry routes.

The registry router calls ``service.register_app`` which in turn uses
``httpx.AsyncClient``. We patch ``service.fetch_manifest`` to avoid real
network calls in these integration-style tests.
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from sane_core.registry import service
from sane_core.registry.schemas import ManifestSchema
from tests.test_registry_service import VALID_MANIFEST


def _patch_fetch(
    monkeypatch: pytest.MonkeyPatch, *, manifest: dict | None = None, exc: Exception | None = None
) -> None:
    """Replace service.fetch_manifest with a stub that returns ``manifest`` or raises ``exc``."""

    async def stub(base_url: str, *, client: Any = None) -> ManifestSchema:
        if exc is not None:
            raise exc
        data = manifest if manifest is not None else VALID_MANIFEST
        return ManifestSchema.model_validate(data)

    monkeypatch.setattr(service, "fetch_manifest", stub)


async def _register(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "op@example.com",
            "username": "op-user",
            "password": "correct-horse-battery-staple",
        },
    )
    assert response.status_code == 201


# ---------------------------------------------------------------------------
# Auth enforcement
# ---------------------------------------------------------------------------


async def test_list_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.get("/api/v1/registry")
    assert response.status_code == 401


async def test_register_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/registry/register", json={"base_url": "https://x.example.com"}
    )
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Register
# ---------------------------------------------------------------------------


async def test_register_happy_path(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_fetch(monkeypatch)
    await _register(client)
    response = await client.post(
        "/api/v1/registry/register",
        json={"base_url": "https://openparcels.example.com"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["manifest_id"] == "open-parcels"
    assert body["app_type"] == "sane-app"
    assert body["status"] == "unknown"
    assert "manifest" in body


async def test_register_duplicate_returns_409(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_fetch(monkeypatch)
    await _register(client)
    first = await client.post(
        "/api/v1/registry/register", json={"base_url": "https://openparcels.example.com"}
    )
    assert first.status_code == 201
    second = await client.post(
        "/api/v1/registry/register", json={"base_url": "https://openparcels.example.com"}
    )
    assert second.status_code == 409


async def test_register_fetch_failure_returns_400(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_fetch(monkeypatch, exc=service.ManifestFetchError("Could not reach example.com"))
    await _register(client)
    response = await client.post(
        "/api/v1/registry/register", json={"base_url": "https://broken.example.com"}
    )
    assert response.status_code == 400
    assert "reach" in response.json()["detail"].lower()


async def test_register_invalid_url_returns_422(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_fetch(monkeypatch)
    await _register(client)
    response = await client.post("/api/v1/registry/register", json={"base_url": "not-a-url"})
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# List / Get / Delete
# ---------------------------------------------------------------------------


async def test_list_returns_only_owners_apps(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_fetch(monkeypatch)
    await _register(client)
    await client.post(
        "/api/v1/registry/register", json={"base_url": "https://openparcels.example.com"}
    )

    # User 2
    await client.post("/api/v1/auth/logout")
    client.cookies.clear()
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "u2@example.com",
            "username": "u2-user",
            "password": "correct-horse-battery-staple",
        },
    )
    response = await client.get("/api/v1/registry")
    assert response.status_code == 200
    assert response.json() == []


async def test_get_by_id_returns_app(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_fetch(monkeypatch)
    await _register(client)
    create = await client.post(
        "/api/v1/registry/register", json={"base_url": "https://openparcels.example.com"}
    )
    app_id = create.json()["id"]
    response = await client.get(f"/api/v1/registry/{app_id}")
    assert response.status_code == 200
    assert response.json()["id"] == app_id


async def test_get_unknown_returns_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.get("/api/v1/registry/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404


async def test_get_others_app_returns_404(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_fetch(monkeypatch)
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "owner@example.com",
            "username": "owner",
            "password": "correct-horse-battery-staple",
        },
    )
    create = await client.post(
        "/api/v1/registry/register", json={"base_url": "https://openparcels.example.com"}
    )
    app_id = create.json()["id"]

    await client.post("/api/v1/auth/logout")
    client.cookies.clear()
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "other@example.com",
            "username": "other",
            "password": "correct-horse-battery-staple",
        },
    )
    response = await client.get(f"/api/v1/registry/{app_id}")
    assert response.status_code == 404


async def test_delete_returns_204(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_fetch(monkeypatch)
    await _register(client)
    create = await client.post(
        "/api/v1/registry/register", json={"base_url": "https://openparcels.example.com"}
    )
    app_id = create.json()["id"]
    response = await client.delete(f"/api/v1/registry/{app_id}")
    assert response.status_code == 204
    # Follow-up list is empty
    list_response = await client.get("/api/v1/registry")
    assert list_response.json() == []


async def test_delete_unknown_returns_204_idempotent(client: AsyncClient) -> None:
    await _register(client)
    response = await client.delete("/api/v1/registry/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 204
