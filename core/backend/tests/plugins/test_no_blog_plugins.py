"""US2 degradation matrix — 0.5.0 without the blog plugin packages (spec 003 T019).

Pin-down tests: boot the host with an empty pin table (the seam spec 002
built — an explicit pyproject path at a tmp_path carrying ``[tool.sane]``
with no plugins table) and the entry-point provider filtered to sane-core's
own distribution. The substrate must boot cleanly, list only its own
built-ins (``design-agent`` and ``oauth-connect``), resolve no ``core/publish`` / ``core/aggregate`` bindings, and record
the exact SKIPPED / degradation rows v0.4.0 recorded for non-publishing
connection types — no crash, no silent success (SC-006 detail-text parity).

State is snapshotted/restored around every test by this package's autouse
``_host_state`` fixture (tests/plugins/conftest.py).
"""

from __future__ import annotations

import importlib.metadata
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient

from sane_core.config import get_settings
from sane_core.connections import crypto
from sane_core.plugins import loader, registry
from sane_core.plugins.loader import PluginState
from sane_core.plugins.sockets import host
from sane_core.plugins.sockets.aggregate import AGGREGATE
from sane_core.plugins.sockets.publish import PUBLISH
from sane_core.registry import service as registry_service
from sane_core.registry.schemas import ManifestSchema
from sane_core.workspace import aggregator as aggregator_module
from tests.plugins.fixtures import write_pyproject
from tests.usernames import username_for

EMAIL = "bare-substrate@example.com"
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
    "sane_api": {"health": "/api/v1/health", "analytics": "/api/v1/sane/analytics"},
    "required_connections": [],
    "auth": {"type": "sane-sso"},
}


def _core_only_entry_points() -> list:
    """The real ``sane.plugins`` entry points, filtered to sane-core's dist —
    exactly what discovery sees when the plugin packages are not installed."""
    return [
        ep
        for ep in importlib.metadata.entry_points(group="sane.plugins")
        if getattr(getattr(ep, "dist", None), "name", None) == "sane-core"
    ]


@pytest.fixture
def _bare_host(tmp_path: Path) -> list:
    """Reboot the plugin host as a bare substrate: empty pin table, built-ins only."""
    loader.reset_for_testing()
    pyproject = write_pyproject(tmp_path, None)  # [tool.sane], no plugins table
    return loader.load_plugins(
        None,
        entry_points_provider=_core_only_entry_points,
        pyproject_path=pyproject,
        dist_version_lookup=lambda name: None,
    )


@pytest.fixture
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


# ---------------------------------------------------------------------------
# US2.1 — boots clean; core built-ins only; no publish/aggregate bindings
# ---------------------------------------------------------------------------


def test_bare_substrate_boots_with_core_builtins_only(_bare_host: list) -> None:
    statuses = _bare_host
    assert [s.plugin_id for s in statuses] == ["design-agent", "oauth-connect"]
    for status in statuses:
        assert status.state is PluginState.LOADED
        assert status.distribution == "sane-core"
    assert registry.get("publish") is None
    assert registry.get("aggregate") is None
    assert registry.get("blog-targets") is None


async def test_plugin_listing_shows_core_builtins_only(
    client: AsyncClient, _bare_host: list
) -> None:
    await _register_user(client)
    response = await client.get("/api/v1/plugins")
    assert response.status_code == 200
    ids = [p["id"] for p in response.json()]
    assert ids == ["design-agent", "oauth-connect"]


def test_no_publish_or_aggregate_bindings_resolve(_bare_host: list) -> None:
    assert host.resolve(PUBLISH) == []
    assert host.resolve(AGGREGATE) == []
    # Core sockets themselves remain registered (substrate surface).
    assert host.get_socket("core/publish") is PUBLISH
    assert host.get_socket("core/aggregate") is AGGREGATE


# ---------------------------------------------------------------------------
# US2.2 — publish to a platform connection records SKIPPED, request 200
# ---------------------------------------------------------------------------


async def test_publish_to_ghost_connection_records_skipped_no_fulfiller(
    client: AsyncClient, _bare_host: list, _master_key
) -> None:
    await _register_user(client)
    post_resp = await client.post(
        "/api/v1/sane/content",
        json={"slug": "hello", "title": "Hello", "body_markdown": "# hi"},
    )
    assert post_resp.status_code == 201
    post_id = post_resp.json()["id"]
    conn_resp = await client.post(
        "/api/v1/connections",
        json={"name": "my-ghost", "credentials": GHOST_CREDS_JSON},
    )
    assert conn_resp.status_code == 201, conn_resp.text
    conn_id = conn_resp.json()["id"]

    response = await client.post(
        "/api/v1/workspace/publish",
        json={"post_id": post_id, "destinations": [{"connection_id": conn_id}]},
    )
    assert response.status_code == 200  # the request returns normally
    attempt = response.json()["attempts"][0]
    assert attempt["status"] == "skipped"
    # v0.4.0 detail text, byte-for-byte: no fulfiller is bound for the type.
    assert attempt["detail"] == ("Connection type 'platform-ghost' is not a publishing platform.")


# ---------------------------------------------------------------------------
# US2.3 — stats roll-up degrades per-row; other sources still report
# ---------------------------------------------------------------------------


async def test_stats_rollup_degrades_for_ghost_but_satellite_still_reports(
    client: AsyncClient, _bare_host: list, _master_key, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register_user(client)
    await client.post(
        "/api/v1/connections",
        json={"name": "my-ghost", "credentials": GHOST_CREDS_JSON},
    )

    async def _fetch(url, *, client=None):
        return ManifestSchema.model_validate(MANIFEST)

    monkeypatch.setattr(registry_service, "fetch_manifest", _fetch)
    reg_resp = await client.post(
        "/api/v1/registry/register", json={"base_url": MANIFEST["base_url"]}
    )
    assert reg_resp.status_code == 201

    def handler(request: httpx.Request) -> httpx.Response:
        assert "sat-a.example.com" in str(request.url)
        return httpx.Response(200, json={"views": 7, "subscribers": 3, "engagement": 0.5})

    real_async_client = aggregator_module.httpx.AsyncClient

    def fake_async_client(*args, **kwargs):
        return real_async_client(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(aggregator_module.httpx, "AsyncClient", fake_async_client)

    response = await client.get("/api/v1/workspace/analytics")
    assert response.status_code == 200
    rows = {r["source"]: r for r in response.json()["rows"]}
    # Ghost row carries the degradation detail (v0.4.0 text, byte-for-byte).
    assert rows["platform-ghost"]["detail"] == "Not a publishing platform."
    assert rows["platform-ghost"]["subscribers"] is None
    # The registered-app source still reports.
    assert rows["sane-app"]["views"] == 7
    assert rows["sane-app"]["subscribers"] == 3
