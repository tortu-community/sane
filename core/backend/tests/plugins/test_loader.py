"""Loader: pin gate, skip/missing/disabled, determinism, duplicate ids (T009/T029/T030/T032/T033)."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient

from sane_core.config import get_settings
from sane_core.plugins import loader, registry
from sane_core.plugins.loader import PluginLoadError, PluginState
from sane_core.plugins.sockets import host
from sane_core.plugins.sockets.publish import PUBLISH
from tests.plugins.fixtures import (
    CORE_DIST,
    EXTERNAL_DIST,
    EXTERNAL_DIST_NAME,
    EXTERNAL_DIST_VERSION,
    FIXTURE_FANOUT,
    DuplicateIdPluginA,
    DuplicateIdPluginB,
    FakeDistribution,
    FakeEntryPoint,
    IncompatibleSocketVersionPlugin,
    RouteBearingPlugin,
    SecondWellBehavedPlugin,
    WellBehavedPlugin,
    WrongImplShapePlugin,
    write_pyproject,
)
from tests.usernames import username_for

EMAIL = "loader-tester@example.com"
PASSWORD = "correct-horse-battery-staple"


def _run_loader(
    eps: list[FakeEntryPoint],
    tmp_path: Path,
    *,
    pins: dict[str, str] | None = None,
    include_sane_table: bool = True,
    raw_plugins_toml: str | None = None,
    disabled: list[str] | None = None,
    api_router: APIRouter | None = None,
    register_fixture_socket: bool = True,
):
    """Reset the host and run the loader against synthetic entry points."""
    loader.reset_for_testing()
    if register_fixture_socket:
        host.register_socket(FIXTURE_FANOUT)
    pyproject = write_pyproject(
        tmp_path,
        pins,
        include_sane_table=include_sane_table,
        raw_plugins_toml=raw_plugins_toml,
    )
    return loader.load_plugins(
        api_router,
        entry_points_provider=lambda: list(eps),
        pyproject_path=pyproject,
        disabled=disabled,
        dist_version_lookup=lambda name: None,
    )


def _status_by_id(statuses, plugin_id: str):
    return next(s for s in statuses if s.plugin_id == plugin_id)


# ---------------------------------------------------------------------------
# Pin gate (research R2)
# ---------------------------------------------------------------------------


def test_pinned_at_installed_version_loads(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=EXTERNAL_DIST)]
    statuses = _run_loader(eps, tmp_path, pins={EXTERNAL_DIST_NAME: EXTERNAL_DIST_VERSION})
    status = _status_by_id(statuses, "fixture-well-behaved")
    assert status.state is PluginState.LOADED
    assert registry.get("fixture-well-behaved") is WellBehavedPlugin


def test_installed_but_unpinned_is_skipped_not_pinned(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=EXTERNAL_DIST)]
    with caplog.at_level(logging.INFO, logger="sane_core.plugins.loader"):
        statuses = _run_loader(eps, tmp_path, pins={})
    status = _status_by_id(statuses, "fixture-well-behaved")
    assert status.state is PluginState.SKIPPED
    assert status.reason == "not_pinned"
    assert registry.get("fixture-well-behaved") is None
    assert "plugin.skipped reason=not_pinned" in caplog.text


def test_pin_version_mismatch_is_skipped_not_pinned(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=EXTERNAL_DIST)]
    statuses = _run_loader(eps, tmp_path, pins={EXTERNAL_DIST_NAME: "9.9.9"})
    status = _status_by_id(statuses, "fixture-well-behaved")
    assert status.state is PluginState.SKIPPED
    assert status.reason == "not_pinned"
    assert "9.9.9" in (status.error or "")


def test_pin_naming_missing_distribution_is_startup_error(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST)]
    with pytest.raises(PluginLoadError, match=r"plugin\.missing name=sane-plugin-ghost"):
        _run_loader(eps, tmp_path, pins={"sane-plugin-ghost": "1.0.0"})


def test_pin_naming_uninstalled_publish_dist_names_the_real_distribution(
    tmp_path: Path,
) -> None:
    """US2.4 (spec 003 T020): a pin table naming ``sane-plugin-publish`` at a
    version that is not installed (the entry-point provider and the version
    lookup seams both report it absent) fails startup loudly with
    ``plugin.missing`` naming the real distribution — the same behavior an
    operator sees after 0.5.0 when they pin without installing."""
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST)]
    with pytest.raises(
        PluginLoadError,
        match=r"plugin\.missing name=sane-plugin-publish pinned=9\.9\.9",
    ):
        _run_loader(eps, tmp_path, pins={"sane-plugin-publish": "9.9.9"})


def test_malformed_pin_value_is_startup_error_naming_entry(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST)]
    with pytest.raises(PluginLoadError, match="sane-plugin-fixture"):
        _run_loader(
            eps,
            tmp_path,
            raw_plugins_toml='"sane-plugin-fixture" = "not a version!!"',
        )


def test_non_string_pin_value_is_startup_error(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST)]
    with pytest.raises(PluginLoadError, match="sane-plugin-fixture"):
        _run_loader(eps, tmp_path, raw_plugins_toml='"sane-plugin-fixture" = true')


def test_absent_tool_sane_table_means_builtins_only_no_error(tmp_path: Path) -> None:
    eps = [
        FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST),
        FakeEntryPoint("fixture-second", SecondWellBehavedPlugin, dist=EXTERNAL_DIST),
    ]
    statuses = _run_loader(eps, tmp_path, include_sane_table=False)
    assert _status_by_id(statuses, "fixture-well-behaved").state is PluginState.LOADED
    assert _status_by_id(statuses, "fixture-second").state is PluginState.SKIPPED


def test_sane_core_distribution_bypasses_pin_gate(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST)]
    statuses = _run_loader(eps, tmp_path, pins={})
    assert _status_by_id(statuses, "fixture-well-behaved").state is PluginState.LOADED


def test_git_pin_form_is_gated_by_distribution_name(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=EXTERNAL_DIST)]
    statuses = _run_loader(
        eps,
        tmp_path,
        pins={EXTERNAL_DIST_NAME: "git+https://github.com/Tortu-Sane/fixture@v0.1.0"},
    )
    assert _status_by_id(statuses, "fixture-well-behaved").state is PluginState.LOADED


def test_missing_core_metadata_is_startup_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loader, "_core_metadata_available", lambda: False)
    with pytest.raises(PluginLoadError, match="metadata_missing"):
        _run_loader([FakeEntryPoint("x", WellBehavedPlugin, dist=CORE_DIST)], tmp_path)


# ---------------------------------------------------------------------------
# Determinism + duplicate ids
# ---------------------------------------------------------------------------


def _shuffle_set() -> list[FakeEntryPoint]:
    return [
        FakeEntryPoint("fixture-second", SecondWellBehavedPlugin, dist=CORE_DIST),
        FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=EXTERNAL_DIST),
        FakeEntryPoint("fixture-routes", RouteBearingPlugin, dist=CORE_DIST),
    ]


def test_same_pins_identical_load_order_across_runs(tmp_path: Path) -> None:
    pins = {EXTERNAL_DIST_NAME: EXTERNAL_DIST_VERSION}
    first = _run_loader(_shuffle_set(), tmp_path, pins=pins)
    second = _run_loader(list(reversed(_shuffle_set())), tmp_path, pins=pins)
    assert [s.plugin_id for s in first] == [s.plugin_id for s in second]
    # Sorted by plugin id (entry-point name).
    assert [s.plugin_id for s in first] == sorted(s.plugin_id for s in first)


def test_duplicate_plugin_id_later_fails_earlier_serves(tmp_path: Path) -> None:
    eps = [
        FakeEntryPoint("fixture-dup-b", DuplicateIdPluginB, dist=CORE_DIST),
        FakeEntryPoint("fixture-dup-a", DuplicateIdPluginA, dist=CORE_DIST),
    ]
    statuses = _run_loader(eps, tmp_path)
    # Deterministic order: fixture-dup-a loads first, fixture-dup-b fails.
    assert statuses[0].plugin_id == "fixture-dup"
    assert statuses[0].state is PluginState.LOADED
    assert statuses[1].plugin_id == "fixture-dup-b"
    assert statuses[1].state is PluginState.FAILED
    assert "already registered" in (statuses[1].error or "")
    assert registry.get("fixture-dup") is DuplicateIdPluginA


def test_status_sweep_every_entry_point_in_exactly_one_state(tmp_path: Path) -> None:
    """SC-002/SC-003 sweep: one row per entry point; two boots agree."""
    eps = [
        FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST),
        FakeEntryPoint("fixture-second", SecondWellBehavedPlugin, dist=EXTERNAL_DIST),
        FakeEntryPoint("fixture-incompatible", IncompatibleSocketVersionPlugin, dist=CORE_DIST),
        FakeEntryPoint("fixture-broken", None, dist=CORE_DIST, load_exc=ImportError("nope")),
    ]
    first = _run_loader(eps, tmp_path, disabled=["fixture-second"])
    second = _run_loader(eps, tmp_path, disabled=["fixture-second"])
    assert len(first) == len(eps)
    assert [s.plugin_id for s in first] == [s.plugin_id for s in second]
    states = {s.plugin_id: s.state for s in first}
    assert states == {
        "fixture-broken": PluginState.FAILED,
        "fixture-incompatible": PluginState.INCOMPATIBLE,
        "fixture-second": PluginState.SKIPPED,
        "fixture-well-behaved": PluginState.LOADED,
    }


def test_loader_startup_cost_under_budget(tmp_path: Path) -> None:
    """SC-008: discovery + gate + registration < 100 ms at ~10 plugins.

    Asserted at 10x the budget to absorb CI variance (tasks.md T033).
    """
    plugin_classes = [WellBehavedPlugin, SecondWellBehavedPlugin, RouteBearingPlugin]
    eps = []
    for index in range(9):
        dist = FakeDistribution(name=f"sane-plugin-perf-{index}", version="0.1.0")
        cls = plugin_classes[index % len(plugin_classes)]
        # Unique-id shims so registration doesn't collide.
        shim = type(f"PerfPlugin{index}", (cls,), {"id": f"fixture-perf-{index}"})
        eps.append(FakeEntryPoint(f"fixture-perf-{index}", shim, dist=dist))
    pins = {f"sane-plugin-perf-{i}": "0.1.0" for i in range(9)}

    start = time.perf_counter()
    statuses = _run_loader(eps, tmp_path, pins=pins)
    elapsed = time.perf_counter() - start

    assert all(s.state is PluginState.LOADED for s in statuses)
    assert elapsed < 1.0, f"loader took {elapsed:.3f}s for {len(eps)} plugins (budget 0.1s)"


# ---------------------------------------------------------------------------
# Opt-out flags (T030 — US5)
# ---------------------------------------------------------------------------


def test_disabled_plugin_skipped_not_registered_router_unmounted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    api_router = APIRouter()
    eps = [
        FakeEntryPoint("fixture-routes", RouteBearingPlugin, dist=CORE_DIST),
        FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST),
    ]
    with caplog.at_level(logging.INFO, logger="sane_core.plugins.loader"):
        statuses = _run_loader(eps, tmp_path, disabled=["fixture-routes"], api_router=api_router)

    status = _status_by_id(statuses, "fixture-routes")
    assert status.state is PluginState.SKIPPED
    assert status.reason == "disabled"
    assert registry.get("fixture-routes") is None
    assert "plugin.skipped reason=disabled id=fixture-routes" in caplog.text
    # Other plugins unaffected.
    assert _status_by_id(statuses, "fixture-well-behaved").state is PluginState.LOADED
    # Router never mounted.
    mounted_paths = [getattr(r, "path", "") for r in api_router.routes]
    assert not any("fixture-routes" in p for p in mounted_paths)


async def test_disabled_plugin_routes_return_404(tmp_path: Path) -> None:
    api_router = APIRouter()
    eps = [FakeEntryPoint("fixture-routes", RouteBearingPlugin, dist=CORE_DIST)]
    _run_loader(eps, tmp_path, disabled=["fixture-routes"], api_router=api_router)

    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/plugins/fixture-routes/ok")
    assert response.status_code == 404


def test_disabled_flag_works_for_builtin_distribution(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST)]
    statuses = _run_loader(eps, tmp_path, disabled=["fixture-well-behaved"])
    status = _status_by_id(statuses, "fixture-well-behaved")
    assert status.state is PluginState.SKIPPED
    assert status.reason == "disabled"


def test_unknown_disabled_id_warns_not_fatal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST)]
    with caplog.at_level(logging.WARNING, logger="sane_core.plugins.loader"):
        statuses = _run_loader(eps, tmp_path, disabled=["no-such-plugin"])
    assert "plugin.disabled_unknown id=no-such-plugin" in caplog.text
    assert _status_by_id(statuses, "fixture-well-behaved").state is PluginState.LOADED


def test_disabled_plugin_bindings_not_resolvable(tmp_path: Path) -> None:
    # fulfiller-shaped fixture: a plugin whose binding would resolve on
    # fixture/fanout gets disabled — nothing resolves.
    eps = [FakeEntryPoint("fixture-wrong-shape", WrongImplShapePlugin, dist=CORE_DIST)]
    _run_loader(eps, tmp_path, disabled=["fixture-wrong-shape"])
    assert host.resolve(FIXTURE_FANOUT) == []


def test_flag_removed_restores_plugin_fully(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST)]
    _run_loader(eps, tmp_path, disabled=["fixture-well-behaved"])
    assert registry.get("fixture-well-behaved") is None

    statuses = _run_loader(eps, tmp_path, disabled=[])
    assert _status_by_id(statuses, "fixture-well-behaved").state is PluginState.LOADED
    assert registry.get("fixture-well-behaved") is WellBehavedPlugin


def test_disabled_flag_read_from_settings_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SANE_PLUGINS_DISABLED", "fixture-well-behaved")
    get_settings.cache_clear()
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST)]
    loader.reset_for_testing()
    pyproject = write_pyproject(tmp_path, None)
    statuses = loader.load_plugins(
        None,
        entry_points_provider=lambda: eps,
        pyproject_path=pyproject,
        dist_version_lookup=lambda name: None,
    )
    status = _status_by_id(statuses, "fixture-well-behaved")
    assert status.state is PluginState.SKIPPED
    assert status.reason == "disabled"


# ---------------------------------------------------------------------------
# Version-incompat + wrong-shape end-to-end (T029 — US4)
# ---------------------------------------------------------------------------


def test_incompatible_socket_version_binding_excluded_from_resolve(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-incompatible", IncompatibleSocketVersionPlugin, dist=CORE_DIST)]
    statuses = _run_loader(eps, tmp_path)
    status = _status_by_id(statuses, "fixture-incompatible")
    assert status.state is PluginState.INCOMPATIBLE
    assert "core/publish" in (status.error or "")

    records = host.records_for_plugin("fixture-incompatible")
    assert [r.compat for r in records] == ["incompatible"]
    assert all(r.plugin_id != "fixture-incompatible" for r in host.resolve(PUBLISH))


async def test_incompatible_plugin_surfaced_on_plugins_api(
    client: AsyncClient, tmp_path: Path
) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "username": username_for(EMAIL), "password": PASSWORD},
    )
    assert response.status_code == 201

    eps = [FakeEntryPoint("fixture-incompatible", IncompatibleSocketVersionPlugin, dist=CORE_DIST)]
    _run_loader(eps, tmp_path)

    response = await client.get("/api/v1/plugins")
    assert response.status_code == 200
    row = next(p for p in response.json() if p["id"] == "fixture-incompatible")
    assert row["status"]["state"] == "incompatible"
    assert row["fulfills"][0]["compat"] == "incompatible"
    assert row["fulfills"][0]["socket"] == "core/publish"


def test_wrong_shape_binding_invalid_other_bindings_still_serve(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-wrong-shape", WrongImplShapePlugin, dist=CORE_DIST)]
    statuses = _run_loader(eps, tmp_path)
    status = _status_by_id(statuses, "fixture-wrong-shape")
    assert status.state is PluginState.INCOMPATIBLE

    records = host.records_for_plugin("fixture-wrong-shape")
    assert sorted(r.compat for r in records) == ["bound", "invalid"]
    # The valid binding still resolves.
    resolved = host.resolve(FIXTURE_FANOUT)
    assert [r.plugin_id for r in resolved] == ["fixture-wrong-shape"]
