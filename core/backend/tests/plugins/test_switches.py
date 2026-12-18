"""Plugin switches: off in settings stops routes, tasks and nav; restart unloads code."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient
from procrastinate import Blueprint
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.admin import plugins as admin_plugins
from sane_core.audit.models import AuditEvent
from sane_core.auth.models import User
from sane_core.config import get_settings
from sane_core.errors import register_exception_handlers
from sane_core.jobs.app import gate_plugin_tasks
from sane_core.plugins import loader, registry, switches
from sane_core.plugins.loader import PluginState
from sane_core.plugins.models import PluginSwitch
from sane_core.plugins.sockets import host
from tests.plugins.fixtures import (
    CORE_DIST,
    EXTERNAL_DIST,
    EXTERNAL_DIST_NAME,
    EXTERNAL_DIST_VERSION,
    FIXTURE_FANOUT,
    FakeEntryPoint,
    RouteBearingPlugin,
    WellBehavedPlugin,
    write_pyproject,
)
from tests.usernames import username_for

PASSWORD = "correct-horse-battery-staple"
ADMIN = "/api/v1/admin"
PINS = {EXTERNAL_DIST_NAME: EXTERNAL_DIST_VERSION}


@pytest.fixture(autouse=True)
def _fresh_switches() -> None:
    switches.reset_for_testing()
    yield
    switches.reset_for_testing()


def _run_loader(eps, tmp_path: Path, *, switched_off=(), api_router=None, disabled=None):
    loader.reset_for_testing()
    host.register_socket(FIXTURE_FANOUT)
    external = any(ep.dist.name == EXTERNAL_DIST_NAME for ep in eps)
    return loader.load_plugins(
        api_router,
        entry_points_provider=lambda: list(eps),
        pyproject_path=write_pyproject(tmp_path, PINS if external else None),
        disabled=disabled,
        dist_version_lookup=lambda name: None,
        switched_off=switched_off,
    )


def _status(statuses, plugin_id: str):
    return next(s for s in statuses if s.plugin_id == plugin_id)


def _app(api_router: APIRouter) -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(api_router, prefix="/api/v1")
    return app


def _set_cached_off(*ids: str) -> None:
    switches.remember_boot_read(frozenset(ids))


# ---------------------------------------------------------------------------
# Boot: a switched-off plugin isn't imported
# ---------------------------------------------------------------------------


def test_switched_off_plugin_is_not_imported(tmp_path: Path) -> None:
    eps = [
        FakeEntryPoint(
            "fixture-well-behaved", dist=EXTERNAL_DIST, load_exc=AssertionError("imported")
        )
    ]
    statuses = _run_loader(eps, tmp_path, switched_off={"fixture-well-behaved"})
    status = _status(statuses, "fixture-well-behaved")
    assert status.state is PluginState.SKIPPED
    assert status.reason == loader.SWITCHED_OFF
    assert registry.get("fixture-well-behaved") is None
    assert loader.switchable(status)
    assert not loader.code_loaded(status)
    # Off and not loaded agree; on again needs a restart to load it.
    assert not loader.restart_required(status, off=True)
    assert loader.restart_required(status, off=False)


def test_builtins_ignore_the_switch(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=CORE_DIST)]
    statuses = _run_loader(eps, tmp_path, switched_off={"fixture-well-behaved"})
    status = _status(statuses, "fixture-well-behaved")
    assert status.state is PluginState.LOADED
    assert not loader.switchable(status)
    assert not loader.restart_required(status, off=True)


def test_loaded_plugin_switched_off_needs_a_restart(tmp_path: Path) -> None:
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=EXTERNAL_DIST)]
    status = _status(_run_loader(eps, tmp_path), "fixture-well-behaved")
    assert status.state is PluginState.LOADED
    assert loader.restart_required(status, off=True)
    assert not loader.restart_required(status, off=False)


def test_deploy_disabled_and_unpinned_plugins_are_not_switchable(tmp_path: Path) -> None:
    other = FakeEntryPoint(
        "fixture-unpinned", WellBehavedPlugin, dist=type(EXTERNAL_DIST)("sane-plugin-other", "1.0")
    )
    eps = [FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=EXTERNAL_DIST), other]
    statuses = _run_loader(eps, tmp_path, disabled=["fixture-well-behaved"])
    assert not loader.switchable(_status(statuses, "fixture-well-behaved"))
    assert not loader.switchable(_status(statuses, "fixture-unpinned"))


# ---------------------------------------------------------------------------
# Runtime: routes stop at once, and start again while the code is loaded
# ---------------------------------------------------------------------------


async def test_switched_off_routes_answer_404_at_once(tmp_path: Path) -> None:
    api_router = APIRouter()
    eps = [FakeEntryPoint("fixture-routes", RouteBearingPlugin, dist=EXTERNAL_DIST)]
    _run_loader(eps, tmp_path, api_router=api_router)
    async with AsyncClient(transport=ASGITransport(app=_app(api_router)), base_url="http://t") as c:
        _set_cached_off()
        assert (await c.get("/api/v1/plugins/fixture-routes/ok")).status_code == 200
        _set_cached_off("fixture-routes")
        resp = await c.get("/api/v1/plugins/fixture-routes/ok")
        assert resp.status_code == 404
        assert resp.json()["error"] == "plugin_off"
        _set_cached_off()
        assert (await c.get("/api/v1/plugins/fixture-routes/ok")).status_code == 200


async def test_builtin_routes_are_never_gated(tmp_path: Path) -> None:
    api_router = APIRouter()
    eps = [FakeEntryPoint("fixture-routes", RouteBearingPlugin, dist=CORE_DIST)]
    _run_loader(eps, tmp_path, api_router=api_router)
    _set_cached_off("fixture-routes")
    async with AsyncClient(transport=ASGITransport(app=_app(api_router)), base_url="http://t") as c:
        assert (await c.get("/api/v1/plugins/fixture-routes/ok")).status_code == 200


def test_cache_reads_again_when_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[int] = []

    def fake_read(url=None):
        reads.append(1)
        return frozenset({"x"})

    monkeypatch.setattr(switches, "read_off_ids_sync", fake_read)
    monkeypatch.setenv("PLUGIN_SWITCH_REFRESH_SECONDS", "0")
    get_settings.cache_clear()
    assert switches.off_ids_sync() == {"x"}
    assert switches.off_ids_sync() == {"x"}
    assert len(reads) == 2
    monkeypatch.setenv("PLUGIN_SWITCH_REFRESH_SECONDS", "3600")
    get_settings.cache_clear()
    switches.off_ids_sync()
    assert len(reads) == 2


def test_unreadable_table_means_none_off(empty_database_url: str) -> None:
    assert switches.read_off_ids_sync(empty_database_url) == frozenset()


async def test_reads_the_table(db_session: AsyncSession) -> None:
    db_session.add_all(
        [PluginSwitch(plugin_id="a", is_on=False), PluginSwitch(plugin_id="b", is_on=True)]
    )
    await db_session.commit()
    assert switches.read_off_ids_sync() == frozenset({"a"})


# ---------------------------------------------------------------------------
# Jobs: a switched-off plugin's tasks are skipped
# ---------------------------------------------------------------------------


async def test_job_gate_skips_tasks_while_off() -> None:
    blueprint = Blueprint()
    ran: list[str] = []

    @blueprint.task(name="sync_work")
    def sync_work() -> str:
        ran.append("sync")
        return "done"

    @blueprint.task(name="async_work")
    async def async_work() -> str:
        ran.append("async")
        return "done"

    gate_plugin_tasks("fixture-jobs", blueprint)
    sync_gate = blueprint.tasks["sync_work"].task_middleware[0]
    async_gate = blueprint.tasks["async_work"].task_middleware[0]

    _set_cached_off("fixture-jobs")
    assert sync_gate(sync_work, None, None) is None

    async def call_async():
        return await async_work()

    assert await async_gate(call_async, None, None) is None
    assert ran == []

    _set_cached_off()
    assert sync_gate(sync_work, None, None) == "done"
    assert await async_gate(call_async, None, None) == "done"
    assert ran == ["sync", "async"]


# ---------------------------------------------------------------------------
# Admin API
# ---------------------------------------------------------------------------


@pytest.fixture
def external_plugin(tmp_path: Path):
    """The host as an app with one external plugin and the built-ins would have it."""
    eps = [
        FakeEntryPoint("fixture-well-behaved", WellBehavedPlugin, dist=EXTERNAL_DIST),
        FakeEntryPoint("fixture-routes", RouteBearingPlugin, dist=CORE_DIST),
    ]
    _run_loader(eps, tmp_path)
    switches.reset_for_testing()


async def _admin_client(app, db: AsyncSession, email: str, *, admin: bool) -> AsyncClient:
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "username": username_for(email), "password": PASSWORD},
    )
    assert resp.status_code == 201, resp.text
    if admin:
        uid = (await client.get("/api/v1/auth/me")).json()["id"]
        await db.execute(update(User).where(User.id == uid).values(is_sane_admin=True))
        await db.commit()
    return client


async def test_admin_lists_and_switches(app, db_session: AsyncSession, external_plugin) -> None:
    client = await _admin_client(app, db_session, "root@example.com", admin=True)
    try:
        listing = (await client.get(f"{ADMIN}/plugins")).json()
        rows = {r["id"]: r for r in listing["items"]}
        assert listing["restart_enabled"] is False
        assert rows["fixture-well-behaved"]["switchable"] is True
        assert rows["fixture-well-behaved"]["on"] is True
        assert rows["fixture-well-behaved"]["restart_required"] is False
        assert rows["fixture-routes"]["switchable"] is False

        resp = await client.put(f"{ADMIN}/plugins/fixture-well-behaved", json={"on": False})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["on"] is False
        assert body["code_loaded"] is True
        assert body["restart_required"] is True
        assert await switches.is_switched_off("fixture-well-behaved")

        # The plugins list hides it from the screens.
        plugins = {p["id"]: p for p in (await client.get("/api/v1/plugins")).json()}
        assert plugins["fixture-well-behaved"]["status"]["switched_off"] is True
        assert plugins["fixture-well-behaved"]["nav"] == []

        # Same state again: no second audit row.
        await client.put(f"{ADMIN}/plugins/fixture-well-behaved", json={"on": False})
        resp = await client.put(f"{ADMIN}/plugins/fixture-well-behaved", json={"on": True})
        assert resp.json()["on"] is True
        assert not await switches.is_switched_off("fixture-well-behaved")

        actions = (
            (
                await db_session.execute(
                    select(AuditEvent.action)
                    .where(AuditEvent.target_id == "fixture-well-behaved")
                    .order_by(AuditEvent.occurred_at)
                )
            )
            .scalars()
            .all()
        )
        assert actions == ["plugin.switched_off", "plugin.switched_on"]
        row = await db_session.get(PluginSwitch, "fixture-well-behaved")
        await db_session.refresh(row)
        assert row.is_on is True
        assert row.changed_by is not None
    finally:
        await client.aclose()


async def test_builtins_and_unknown_plugins_cant_be_switched(
    app, db_session: AsyncSession, external_plugin
) -> None:
    client = await _admin_client(app, db_session, "root@example.com", admin=True)
    try:
        resp = await client.put(f"{ADMIN}/plugins/fixture-routes", json={"on": False})
        assert resp.status_code == 409
        assert resp.json()["error"] == "plugin_not_switchable"
        resp = await client.put(f"{ADMIN}/plugins/no-such-plugin", json={"on": False})
        assert resp.status_code == 404
        count = (
            await db_session.execute(text("SELECT count(*) FROM sane.plugin_switches"))
        ).scalar()
        assert count == 0
    finally:
        await client.aclose()


async def test_only_super_admins(app, db_session: AsyncSession, external_plugin) -> None:
    client = await _admin_client(app, db_session, "member@example.com", admin=False)
    try:
        assert (await client.get(f"{ADMIN}/plugins")).status_code == 403
        resp = await client.put(f"{ADMIN}/plugins/fixture-well-behaved", json={"on": False})
        assert resp.status_code == 403
        assert (await client.post(f"{ADMIN}/restart")).status_code == 403
    finally:
        await client.aclose()


async def test_restart_is_off_by_default(app, db_session: AsyncSession) -> None:
    client = await _admin_client(app, db_session, "root@example.com", admin=True)
    try:
        resp = await client.post(f"{ADMIN}/restart")
        assert resp.status_code == 409
        assert resp.json()["error"] == "restart_disabled"
    finally:
        await client.aclose()


async def test_restart_signals_the_process(
    app, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADMIN_RESTART_ENABLED", "true")
    get_settings.cache_clear()
    signalled: list[bool] = []
    monkeypatch.setattr(admin_plugins, "_signal_self", lambda: signalled.append(True))
    monkeypatch.setattr(admin_plugins, "RESTART_DELAY_SECONDS", 0)
    client = await _admin_client(app, db_session, "root@example.com", admin=True)
    try:
        resp = await client.post(f"{ADMIN}/restart")
        assert resp.status_code == 202
        assert resp.json() == {"restarting": True}
        import asyncio  # noqa: PLC0415

        await asyncio.sleep(0.01)
        assert signalled == [True]
        actions = (
            (
                await db_session.execute(
                    select(AuditEvent.action).where(AuditEvent.action == "sane.restart_requested")
                )
            )
            .scalars()
            .all()
        )
        assert actions == ["sane.restart_requested"]
    finally:
        await client.aclose()
