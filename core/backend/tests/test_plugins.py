"""Tests for the plugin registry, base ABC, manifest shape, and /api/v1/plugins router."""

from __future__ import annotations

from collections.abc import Iterator
from typing import ClassVar

import pytest
from httpx import AsyncClient

from sane_core.config import get_settings
from sane_core.connections.models import ConnectionType
from sane_core.plugins import loader, registry
from sane_core.plugins.base import (
    BasePlugin,
    Maturity,
    Modality,
    PluginNavItem,
    TargetDescriptor,
)
from sane_core.plugins.builtin.design_agent import DesignAgentPlugin
from sane_core.plugins.loader import PluginState, PluginStatus
from sane_core.plugins.sockets import host as socket_host
from sane_core.plugins.sockets.base import SocketBinding
from tests.fakes.blog import FAKE_BLOG_DIST
from tests.fakes.blog.plugins import AggregatePlugin, PublishPlugin

# The publish/aggregate fulfillers come from the test-only fake package,
# booted through the real loader for every test in this module (the real
# sane-plugin-publish / -aggregate packages were never built).
pytestmark = pytest.mark.usefixtures("fake_blog_plugins")

# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class _TempPlugin(BasePlugin):
    id: ClassVar[str] = "__test_temp__"
    name: ClassVar[str] = "Temp"
    version: ClassVar[str] = "0.0.1"
    description: ClassVar[str] = "Test plugin"
    required_connections: ClassVar[list[ConnectionType]] = [ConnectionType.LLM_OPENAI]
    capabilities: ClassVar[list[str]] = ["test"]
    nav: ClassVar[list[PluginNavItem]] = [PluginNavItem(label="X", path="/x")]

    async def initialize(self) -> None:
        return None


def _cleanup_temp() -> None:
    registry._REGISTRY.pop("__test_temp__", None)


def test_register_and_get_plugin() -> None:
    _cleanup_temp()
    registry.register(_TempPlugin)
    try:
        assert registry.get("__test_temp__") is _TempPlugin
    finally:
        _cleanup_temp()


def test_register_duplicate_raises() -> None:
    _cleanup_temp()
    registry.register(_TempPlugin)
    try:
        with pytest.raises(ValueError, match="already registered"):
            registry.register(_TempPlugin)
    finally:
        _cleanup_temp()


def test_get_unknown_returns_none() -> None:
    assert registry.get("does-not-exist") is None


def test_list_plugins_includes_registered() -> None:
    _cleanup_temp()
    registry.register(_TempPlugin)
    try:
        classes = registry.list_plugins()
        assert _TempPlugin in classes
    finally:
        _cleanup_temp()


def test_list_manifests_returns_public_shape() -> None:
    _cleanup_temp()
    registry.register(_TempPlugin)
    try:
        manifests = registry.list_manifests()
        temp = next(m for m in manifests if m.id == "__test_temp__")
        assert temp.name == "Temp"
        assert temp.required_connections == [ConnectionType.LLM_OPENAI]
        assert temp.nav[0].label == "X"
    finally:
        _cleanup_temp()


@pytest.fixture
def _host_state() -> Iterator[None]:
    """Snapshot + restore the whole plugin-host state around a test."""
    saved_registry = dict(registry._REGISTRY)
    saved_statuses = list(loader._STATUSES)
    saved_loaded = loader._STATE["loaded"]
    saved_sockets = dict(socket_host._SOCKETS)
    saved_bindings = {k: list(v) for k, v in socket_host._BINDINGS.items()}
    saved_defaults = dict(socket_host._DEFAULTS)
    saved_route_table = dict(socket_host._ROUTE_TABLE)
    saved_reserved = set(socket_host._RESERVED_PREFIXES)
    yield
    registry._REGISTRY.clear()
    registry._REGISTRY.update(saved_registry)
    loader._STATUSES[:] = saved_statuses
    loader._STATE["loaded"] = saved_loaded
    socket_host._SOCKETS.clear()
    socket_host._SOCKETS.update(saved_sockets)
    socket_host._BINDINGS.clear()
    socket_host._BINDINGS.update(saved_bindings)
    socket_host._DEFAULTS.clear()
    socket_host._DEFAULTS.update(saved_defaults)
    socket_host._ROUTE_TABLE.clear()
    socket_host._ROUTE_TABLE.update(saved_route_table)
    socket_host._RESERVED_PREFIXES.clear()
    socket_host._RESERVED_PREFIXES.update(saved_reserved)


def test_clear_for_testing_wipes_whole_host(_host_state) -> None:
    """clear_for_testing delegates to the host-wide reset (research R5)."""
    if registry.get("__test_temp__") is None:
        registry.register(_TempPlugin)
    registry.clear_for_testing()
    assert registry._REGISTRY == {}
    assert loader.all_statuses() == []
    # Core sockets survive the reset; bindings do not.
    assert socket_host.get_socket("core/publish") is not None
    assert socket_host.records_for_plugin("publish") == []


# ---------------------------------------------------------------------------
# BasePlugin ABC + manifest round-trip (T008)
# ---------------------------------------------------------------------------


def test_base_plugin_is_abstract() -> None:
    with pytest.raises(TypeError):
        BasePlugin()  # type: ignore[abstract]


async def test_temp_plugin_initialize_returns_none() -> None:
    plugin = _TempPlugin()
    assert await plugin.initialize() is None


def test_base_plugin_new_classvars_default_empty() -> None:
    assert _TempPlugin.fulfills == []
    assert _TempPlugin.targets == []
    assert _TempPlugin.api_router is None
    assert _TempPlugin.api_prefix == ""


async def test_base_plugin_default_shutdown_is_noop() -> None:
    assert await _TempPlugin().shutdown() is None


def test_manifest_round_trip_includes_new_fields_default_empty() -> None:
    manifest = _TempPlugin.manifest()
    assert manifest.fulfills == []
    assert manifest.targets == []
    # Existing fields unchanged.
    assert manifest.id == "__test_temp__"
    assert manifest.capabilities == ["test"]


def test_manifest_round_trip_with_targets_and_fulfills() -> None:
    class _Adapter:
        def __init__(self, credentials: dict, http_client=None) -> None:
            self.credentials = credentials

        async def publish(self, payload):
            return None

    class _CapabilityPlugin(BasePlugin):
        id: ClassVar[str] = "__test_capability__"
        name: ClassVar[str] = "Capability"
        version: ClassVar[str] = "0.0.1"
        targets: ClassVar[list[TargetDescriptor]] = [
            TargetDescriptor(
                id="tgt",
                label="Target",
                value_prop="Does the thing.",
                modality=Modality.CLOUD,
                connection_types=[ConnectionType.PLATFORM_GHOST],
                maturity=Maturity.STUB,
            )
        ]
        fulfills: ClassVar[list[SocketBinding]] = [
            SocketBinding(
                socket="core/publish", socket_version="1.0.0", impl=_Adapter, target_id="tgt"
            )
        ]

        async def initialize(self) -> None:
            return None

    manifest = _CapabilityPlugin.manifest()
    target = manifest.targets[0]
    assert target.modality is Modality.CLOUD
    assert target.maturity is Maturity.STUB
    assert target.connection_types == [ConnectionType.PLATFORM_GHOST]
    binding = manifest.fulfills[0]
    assert binding.socket == "core/publish"
    assert binding.target_id == "tgt"
    assert binding.impl is _Adapter


def test_modality_and_maturity_wire_values() -> None:
    assert [m.value for m in Modality] == ["local", "cloud", "na"]
    assert [m.value for m in Maturity] == ["real", "stub", "planned"]


# ---------------------------------------------------------------------------
# Built-ins ride entry-point discovery (loader runs at app creation)
# ---------------------------------------------------------------------------


def test_design_agent_registered_through_loader() -> None:
    # conftest imports sane_core.main, which builds the app; create_sane_app runs
    # the loader (entry-point discovery) before including the API router.
    assert registry.get("design-agent") is not None
    manifest = registry.get("design-agent").manifest()  # type: ignore[union-attr]
    assert manifest.name == "Design Agent"
    assert "theme-generation" in manifest.capabilities
    status = loader.get_status("design-agent")
    assert status is not None
    assert status.state is PluginState.LOADED


def test_core_builtins_are_design_agent_and_oauth_connect() -> None:
    """0.5.0: the blog built-ins left the tree (spec 003 US1). The plugins
    shipped by the sane-core distribution are design-agent and the default-on
    sign-in plugin, oauth-connect."""
    core_ids = sorted(s.plugin_id for s in loader.all_statuses() if s.distribution == "sane-core")
    assert core_ids == ["design-agent", "oauth-connect"]
    assert registry.get("blog-targets") is None
    assert loader.get_status("blog-targets") is None


def test_publish_and_aggregate_registered_through_loader_from_their_dists() -> None:
    """US1.1: the external fulfillers load through the loader from their own
    pinned (non-sane-core) distribution — here the test-only fake dist."""
    assert registry.get("publish") is PublishPlugin
    assert registry.get("aggregate") is AggregatePlugin
    for plugin_id in ("publish", "aggregate"):
        status = loader.get_status(plugin_id)
        assert status is not None
        assert status.state is PluginState.LOADED
        assert status.distribution == FAKE_BLOG_DIST.name
        assert status.distribution_version == FAKE_BLOG_DIST.version


def test_publish_manifest_declares_targets_and_publish_bindings() -> None:
    """Three targets (ghost REAL, substack/medium STUB) + three publish
    bindings — target semantics preserved from v0.4.0's blog-targets."""
    manifest = PublishPlugin.manifest()
    by_id = {t.id: t for t in manifest.targets}
    assert set(by_id) == {"ghost", "substack", "medium"}
    assert by_id["ghost"].maturity is Maturity.REAL
    assert by_id["substack"].maturity is Maturity.STUB
    assert by_id["medium"].maturity is Maturity.STUB
    assert by_id["ghost"].connection_types == [ConnectionType.PLATFORM_GHOST]
    assert all(t.modality is Modality.CLOUD for t in manifest.targets)
    assert all(t.value_prop for t in manifest.targets)

    pairs = sorted((b.socket, b.target_id) for b in manifest.fulfills)
    assert pairs == [
        ("core/publish", "ghost"),
        ("core/publish", "medium"),
        ("core/publish", "substack"),
    ]


def test_aggregate_manifest_declares_aggregate_bindings() -> None:
    """The aggregate plugin carries the three core/aggregate bindings that
    completed v0.4.0's six-binding matrix."""
    manifest = AggregatePlugin.manifest()
    pairs = sorted((b.socket, b.target_id) for b in manifest.fulfills)
    assert pairs == [
        ("core/aggregate", "ghost"),
        ("core/aggregate", "medium"),
        ("core/aggregate", "substack"),
    ]


async def test_design_agent_initialize_succeeds_with_prefixed_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Commit 4.3 replaced the stub with a real agent. Use ``test`` model for no-IO."""
    monkeypatch.setenv("SANE_MODEL_NAME", "test")
    get_settings.cache_clear()
    await DesignAgentPlugin().initialize()


# ---------------------------------------------------------------------------
# Router — GET /api/v1/plugins
# ---------------------------------------------------------------------------


async def test_list_plugins_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.get("/api/v1/plugins")
    assert response.status_code == 401


async def test_list_plugins_returns_design_agent(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "user@example.com",
            "username": "user",
            "password": "correct-horse-battery-staple",
        },
    )
    response = await client.get("/api/v1/plugins")
    assert response.status_code == 200
    ids = [p["id"] for p in response.json()]
    assert "design-agent" in ids
    assert "publish" in ids
    assert "aggregate" in ids
    assert "blog-targets" not in ids  # id retired at 0.5.0 (spec 003 FR-011)


async def test_plugin_manifest_shape(client: AsyncClient) -> None:
    """Existing fields byte-compatible; new fields additive (T010)."""
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "user2@example.com",
            "username": "user2",
            "password": "correct-horse-battery-staple",
        },
    )
    response = await client.get("/api/v1/plugins")
    design_agent = next(p for p in response.json() if p["id"] == "design-agent")
    # Pre-002 fields — unchanged shape and meaning.
    assert design_agent["version"] == "0.1.0"
    assert "llm-anthropic" in design_agent["required_connections"]
    assert design_agent["nav"][0]["path"] == "/design-agent"
    assert design_agent["capabilities"] == ["theme-generation"]
    # Additive fields.
    assert design_agent["fulfills"] == []
    assert design_agent["targets"] == []
    assert design_agent["status"] == {
        "state": "loaded",
        "reason": None,
        "error": None,
        "switched_off": False,
    }


async def test_publish_and_aggregate_rows_expose_bound_bindings_and_targets(
    client: AsyncClient,
) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "user3@example.com",
            "username": "user3",
            "password": "correct-horse-battery-staple",
        },
    )
    response = await client.get("/api/v1/plugins")
    rows = {p["id"]: p for p in response.json()}

    publish_row = rows["publish"]
    assert publish_row["status"]["state"] == "loaded"
    assert len(publish_row["fulfills"]) == 3
    assert all(b["compat"] == "bound" for b in publish_row["fulfills"])
    assert all(b["socket"] == "core/publish" for b in publish_row["fulfills"])
    ghost_publish = next(b for b in publish_row["fulfills"] if b["target_id"] == "ghost")
    assert ghost_publish["socket_version"] == "1.0.0"
    assert ghost_publish["impl"] == "tests.fakes.blog.adapters.ghost:GhostAdapter"

    targets = {t["id"]: t for t in publish_row["targets"]}
    assert targets["ghost"]["maturity"] == "real"
    assert targets["substack"]["maturity"] == "stub"
    assert targets["medium"]["maturity"] == "stub"
    assert targets["ghost"]["connection_types"] == ["platform-ghost"]

    aggregate_row = rows["aggregate"]
    assert aggregate_row["status"]["state"] == "loaded"
    assert len(aggregate_row["fulfills"]) == 3
    assert all(b["compat"] == "bound" for b in aggregate_row["fulfills"])
    assert all(b["socket"] == "core/aggregate" for b in aggregate_row["fulfills"])
    ghost_aggregate = next(b for b in aggregate_row["fulfills"] if b["target_id"] == "ghost")
    assert ghost_aggregate["impl"] == "tests.fakes.blog.adapters.ghost:GhostAdapter"


async def test_failed_and_skipped_rows_are_schema_complete(
    client: AsyncClient, _host_state
) -> None:
    """Failed/skipped plugins appear with backfilled identity (T010)."""
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "user4@example.com",
            "username": "user4",
            "password": "correct-horse-battery-staple",
        },
    )
    loader._STATUSES[:] = [
        PluginStatus(
            plugin_id="sane-plugin-broken",
            distribution="sane-plugin-broken",
            state=PluginState.FAILED,
            error="ImportError: cannot import name 'missing' (plugin.py:3)",
        ),
        PluginStatus(
            plugin_id="sane-plugin-unpinned",
            distribution="sane-plugin-unpinned",
            state=PluginState.SKIPPED,
            reason="not_pinned",
            distribution_version="0.2.0",
        ),
    ]

    response = await client.get("/api/v1/plugins")
    assert response.status_code == 200
    rows = {p["id"]: p for p in response.json()}

    broken = rows["sane-plugin-broken"]
    assert broken["name"] == "sane-plugin-broken"
    assert broken["version"] == "0.0.0"
    assert broken["status"]["state"] == "failed"
    assert "ImportError" in broken["status"]["error"]
    assert broken["fulfills"] == [] and broken["targets"] == [] and broken["nav"] == []

    unpinned = rows["sane-plugin-unpinned"]
    assert unpinned["version"] == "0.2.0"
    assert unpinned["status"] == {
        "state": "skipped",
        "reason": "not_pinned",
        "error": None,
        "switched_off": False,
    }
