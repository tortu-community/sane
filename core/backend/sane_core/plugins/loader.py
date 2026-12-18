"""Plugin loader — entry-point discovery, pin gate, statuses, route mounting.

The host mechanics ADR_S0013 locked:

- discovery via ``importlib.metadata.entry_points(group="sane.plugins")``
  behind an injectable seam (research R1);
- gated by the consuming app's ``[tool.sane.plugins]`` pin allow-list read
  with stdlib ``tomllib`` (research R2) — built-ins (``sane-core``'s own
  distribution) bypass the gate;
- deterministic load order (sorted by entry-point name, then distribution);
- per-plugin load boundary: a raising plugin is recorded ``failed`` with a
  secret-free summary and never aborts the boot (research R3);
- opt-out flags via ``SANE_PLUGINS_DISABLED`` (research R4);
- plugins an admin switched off in settings (``sane.plugin_switches``,
  :mod:`sane_core.plugins.switches`) are not imported at boot, and a plugin
  switched off while the process runs answers 404 ``plugin_off`` on its routes;
- plugin routers mounted inside a route error boundary (research R7);
- boot statuses terminal for the process lifetime: a switch changes what a
  plugin does, never what was imported (that takes a restart).

Runs inside ``create_sane_app()`` BEFORE the API router is included
(research R5) — FastAPI routes must exist at app construction.
"""

from __future__ import annotations

import contextlib
import enum
import importlib.metadata
import importlib.util
import logging
import re
import tomllib
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from sane_core.config import get_settings
from sane_core.errors import SaneError
from sane_core.plugins import registry, switches
from sane_core.plugins.base import BasePlugin, PluginManifest
from sane_core.plugins.sockets import host
from sane_core.plugins.sockets.base import Cardinality, format_error_summary

if TYPE_CHECKING:
    from fastapi import APIRouter

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "sane.plugins"
CORE_DISTRIBUTION = "sane-core"

# Exact version pins: "0.3.1"-style (optionally with pre-release/build tail).
_VERSION_PIN_RE = re.compile(r"\d+(\.\d+){0,2}([.+-][0-9A-Za-z.+-]*)?")


#: ``PluginStatus.reason`` for a plugin not imported because it was switched off.
SWITCHED_OFF = "switched_off"

#: sane-core's AI built-ins. AI is opt-in: a default install has none of it.
#: Each is skipped before import unless SANE_MODEL_PROVIDER is set
#: (:data:`AI_OFF`) and the ``ai`` extra is installed (:data:`AI_NOT_INSTALLED`).
AI_PLUGINS: frozenset[str] = frozenset({"design-agent"})
AI_OFF = "ai_off"
AI_NOT_INSTALLED = "ai_not_installed"


def _ai_installed() -> bool:
    """True when the ``ai`` extra's model library can be imported."""
    return importlib.util.find_spec("pydantic_ai") is not None


class PluginLoadError(RuntimeError):
    """Hard startup error — the process must not boot (startup-failure table)."""


class PluginState(enum.StrEnum):
    """Terminal per-plugin state, decided at boot (ADR_S0013 §5)."""

    LOADED = "loaded"
    FAILED = "failed"
    SKIPPED = "skipped"
    INCOMPATIBLE = "incompatible"


@dataclass
class PluginStatus:
    """One discovered plugin's boot outcome (data-model.md).

    ``plugin_id`` falls back to the entry-point name when the class never
    loaded; ``error`` is a secret-free summary (full traceback goes to
    server logs only).
    """

    plugin_id: str
    distribution: str
    state: PluginState
    reason: str | None = None
    error: str | None = None
    manifest: PluginManifest | None = None
    distribution_version: str = "0.0.0"


# Process-wide host state — terminal for the process lifetime. The loaded
# flag lives in a mutable holder so writers never need ``global``.
_STATUSES: list[PluginStatus] = []
_STATE = {"loaded": False}


# ---------------------------------------------------------------------------
# Seams (research R1) — tests inject synthetic entry points / lookups
# ---------------------------------------------------------------------------


def _default_entry_points() -> Iterable:
    return importlib.metadata.entry_points(group=ENTRY_POINT_GROUP)


def _default_dist_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _core_metadata_available() -> bool:
    return _default_dist_version(CORE_DISTRIBUTION) is not None


# ---------------------------------------------------------------------------
# Pin allow-list (research R2)
# ---------------------------------------------------------------------------


def _parse_pyproject(path: Path) -> dict:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        msg = f"plugin.host.pin_table_malformed path={path}: {exc}"
        raise PluginLoadError(msg) from exc
    except OSError as exc:
        msg = f"plugin.host.pin_table_unreadable path={path}: {exc}"
        raise PluginLoadError(msg) from exc


def _find_pyproject_with_sane_table(start: Path | None = None) -> Path | None:
    """Walk up from CWD to the nearest pyproject.toml with a [tool.sane] table."""
    current = (start or Path.cwd()).resolve()
    for directory in (current, *current.parents):
        candidate = directory / "pyproject.toml"
        if candidate.is_file():
            data = _parse_pyproject(candidate)
            tool = data.get("tool")
            if isinstance(tool, dict) and "sane" in tool:
                return candidate
    return None


def _valid_pin(value: str) -> bool:
    if value.startswith("git+"):
        return "@" in value
    return _VERSION_PIN_RE.fullmatch(value) is not None


def read_pin_table(explicit_path: Path | None) -> dict[str, str]:
    """Return the ``[tool.sane.plugins]`` pin allow-list.

    Absent file/table ⇒ empty allow-list ⇒ built-ins only (normal, not an
    error). Malformed TOML or an unparseable pin value is a hard startup
    error naming the entry — a typo must not silently drop a plugin.
    """
    path = explicit_path or _find_pyproject_with_sane_table()
    if path is None:
        return {}
    data = _parse_pyproject(Path(path))
    tool = data.get("tool")
    sane = tool.get("sane") if isinstance(tool, dict) else None
    plugins = sane.get("plugins") if isinstance(sane, dict) else None
    if plugins is None:
        return {}
    if not isinstance(plugins, dict):
        msg = f"plugin.host.pin_table_malformed path={path}: [tool.sane.plugins] is not a table"
        raise PluginLoadError(msg)

    pins: dict[str, str] = {}
    for name, value in plugins.items():
        if not isinstance(value, str) or not value or not _valid_pin(value):
            msg = (
                f"plugin.host.pin_malformed entry={name!r} value={value!r} — expected an "
                'exact version string (e.g. "0.3.1") or a git+...@ref requirement string'
            )
            raise PluginLoadError(msg)
        pins[name] = value
    return pins


def _pin_authorizes(
    dist_name: str, dist_version: str, pins: dict[str, str]
) -> tuple[bool, str | None]:
    """Pin-gate one distribution. Returns (authorized, mismatch-detail)."""
    if dist_name == CORE_DISTRIBUTION:
        # Built-ins are implicitly allowed by distribution identity (R2).
        return True, None
    pin = pins.get(dist_name)
    if pin is None:
        return False, None
    if pin.startswith("git+"):
        # Gated by name; installed version logged for audit (pip does not
        # preserve the git ref in metadata reliably).
        logger.info("plugin.pin.git name=%s installed=%s pin=%s", dist_name, dist_version, pin)
        return True, None
    if pin == dist_version:
        return True, None
    return False, f"pinned {pin} but installed version is {dist_version}"


# ---------------------------------------------------------------------------
# Route error boundary (research R3.3 / R7)
# ---------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def route_error_boundary(plugin_id: str) -> AsyncIterator[None]:
    """Reusable async boundary — the single source of truth for the
    plugin-route error contract (ADR_S0013 §4).

    Converts an unhandled plugin exception into an attributed 500 with no
    stack trace and no secret values. Plugin-raised ``HTTPException``s
    (scoped 503s etc.) and FastAPI request validation errors (handled
    upstream as 422) pass through unchanged. Used by the per-plugin router
    dependency (:func:`_route_boundary`) and the ``core/page-view`` endpoint
    (``sane_core.plugins.router``) alike — no second boundary mechanism.
    """
    try:
        yield
    except StarletteHTTPException:
        raise
    except RequestValidationError:
        # FastAPI's own handler turns this into a 422 — not a plugin bug.
        raise
    except SaneError as exc:
        # A core error with a 4xx status (a rate limit, a not-found) is an
        # answer, not a plugin bug: the app's error handler gives it its own
        # status and envelope. A 5xx SaneError is still wrapped below.
        if exc.status < 500:
            raise
        logger.exception("plugin.route_error id=%s", plugin_id)
        raise HTTPException(
            status_code=500,
            detail=f"Plugin '{plugin_id}' failed to handle the request",
        ) from exc
    except Exception as exc:
        # Full traceback server-side, attributed to the plugin id.
        logger.exception("plugin.route_error id=%s", plugin_id)
        raise HTTPException(
            status_code=500,
            detail=f"Plugin '{plugin_id}' failed to handle the request",
        ) from exc


def _route_boundary(
    plugin_id: str, *, switchable: bool = True
) -> Callable[[], AsyncIterator[None]]:
    """Yield-dependency wrapping :func:`route_error_boundary` for FastAPI's
    ``Depends`` on each plugin-mounted router.

    A plugin an admin switched off answers 404 ``plugin_off`` before any of its
    code runs. sane-core's built-ins (``switchable=False``) are never gated.
    """

    async def boundary() -> AsyncIterator[None]:
        if switchable and await switches.is_switched_off(plugin_id):
            raise switches.PluginOffError(f"The plugin '{plugin_id}' is switched off.")
        async with route_error_boundary(plugin_id):
            yield

    return boundary


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _skip_reason(
    plugin_id: str,
    dist_name: str,
    disabled_ids: set[str],
    switched_off: frozenset[str],
    *,
    ai_enabled: bool,
) -> str | None:
    """Why a discovered plugin is not imported at all, or None to load it.

    1. Opt-out flag (research R4).
    2. Switched off in settings: not imported, so its code and its optional
       dependencies stay out of the process. Built-ins can't be switched
       (shared code stays on).
    3. AI is opt-in: sane-core's AI built-ins stay out unless the operator
       chose a model provider and installed the ``ai`` extra.
    """
    if plugin_id in disabled_ids:
        logger.info("plugin.skipped reason=disabled id=%s", plugin_id)
        return "disabled"
    if plugin_id in switched_off and dist_name != CORE_DISTRIBUTION:
        logger.info("plugin.skipped reason=switched_off id=%s", plugin_id)
        return SWITCHED_OFF
    if plugin_id not in AI_PLUGINS or dist_name != CORE_DISTRIBUTION:
        return None
    if not ai_enabled:
        logger.info("plugin.skipped reason=ai_off id=%s", plugin_id)
        return AI_OFF
    if not _ai_installed():
        logger.warning(
            "plugin.skipped reason=ai_not_installed id=%s — SANE_MODEL_PROVIDER is "
            "set but the ai extra isn't installed; depend on sane-core[ai]",
            plugin_id,
        )
        return AI_NOT_INSTALLED
    return None


def _load_one(
    ep,
    pins: dict[str, str],
    disabled_ids: set[str],
    api_router: APIRouter | None,
    switched_off: frozenset[str] = frozenset(),
    *,
    ai_enabled: bool = False,
) -> PluginStatus:
    dist = getattr(ep, "dist", None)
    dist_name = getattr(dist, "name", None) or "unknown"
    dist_version = getattr(dist, "version", None) or "0.0.0"

    # 1. Skipped before load, after discovery: the opt-out flag, an admin's
    # switch, or AI that the operator hasn't chosen (see _skip_reason).
    skip = _skip_reason(ep.name, dist_name, disabled_ids, switched_off, ai_enabled=ai_enabled)
    if skip is not None:
        return PluginStatus(
            plugin_id=ep.name,
            distribution=dist_name,
            state=PluginState.SKIPPED,
            reason=skip,
            distribution_version=dist_version,
        )

    # 2. Pin gate (research R2).
    authorized, mismatch = _pin_authorizes(dist_name, dist_version, pins)
    if not authorized:
        logger.info(
            "plugin.skipped reason=not_pinned id=%s dist=%s%s",
            ep.name,
            dist_name,
            f" ({mismatch})" if mismatch else "",
        )
        return PluginStatus(
            plugin_id=ep.name,
            distribution=dist_name,
            state=PluginState.SKIPPED,
            reason="not_pinned",
            error=mismatch,
            distribution_version=dist_version,
        )

    # 3. Load boundary (research R3.1) — load + manifest + register.
    try:
        plugin_cls = ep.load()
        if not (isinstance(plugin_cls, type) and issubclass(plugin_cls, BasePlugin)):
            msg = (
                f"Entry point {ep.name!r} resolved to {plugin_cls!r}, "
                "which is not a BasePlugin subclass"
            )
            raise TypeError(msg)
        manifest = plugin_cls.manifest()
        registry.register(plugin_cls)
    except Exception as exc:
        logger.exception("plugin.load_failed id=%s", ep.name)
        return PluginStatus(
            plugin_id=ep.name,
            distribution=dist_name,
            state=PluginState.FAILED,
            error=format_error_summary(exc),
            distribution_version=dist_version,
        )

    # 4. Socket bindings. A SINGLETON conflict propagates (startup aborts,
    # per the startup-failure table); other bad bindings degrade visibly.
    bad_bindings: list[str] = []
    for binding in plugin_cls.fulfills:
        spec = host.get_socket(binding.socket)
        if spec is not None and spec.cardinality is Cardinality.ROUTED:
            record = host.bind_routed(plugin_cls.id, binding)
        else:
            record = host.bind(plugin_cls.id, binding)
        if record.compat != host.COMPAT_BOUND:
            bad_bindings.append(
                f"{binding.socket}"
                f"{f'[{binding.target_id}]' if binding.target_id else ''}: "
                f"{record.compat} — {record.detail}"
            )

    # 5. Route mounting inside the boundary (research R7). Disabled /
    # failed / skipped plugins never reach this point.
    if api_router is not None and plugin_cls.api_router is not None:
        prefix = plugin_cls.api_prefix or f"/plugins/{plugin_cls.id}"
        api_router.include_router(
            plugin_cls.api_router,
            prefix=prefix,
            tags=[plugin_cls.id],
            dependencies=[
                Depends(_route_boundary(plugin_cls.id, switchable=dist_name != CORE_DISTRIBUTION))
            ],
        )

    if bad_bindings:
        logger.warning("plugin.incompatible id=%s bindings=%d", plugin_cls.id, len(bad_bindings))
        return PluginStatus(
            plugin_id=plugin_cls.id,
            distribution=dist_name,
            state=PluginState.INCOMPATIBLE,
            error="; ".join(bad_bindings)[:500],
            manifest=manifest,
            distribution_version=dist_version,
        )

    logger.info("plugin.loaded id=%s dist=%s version=%s", plugin_cls.id, dist_name, dist_version)
    return PluginStatus(
        plugin_id=plugin_cls.id,
        distribution=dist_name,
        state=PluginState.LOADED,
        manifest=manifest,
        distribution_version=dist_version,
    )


def load_plugins(
    api_router: APIRouter | None = None,
    *,
    entry_points_provider: Callable[[], Iterable] | None = None,
    settings=None,
    pyproject_path: Path | None = None,
    disabled: Iterable[str] | None = None,
    dist_version_lookup: Callable[[str], str | None] | None = None,
    switched_off: Iterable[str] | None = None,
) -> list[PluginStatus]:
    """Discover, gate, load, bind, and mount every ``sane.plugins`` entry point.

    Unconditional run — callers manage idempotence (:func:`ensure_loaded`)
    and test resets (:func:`reset_for_testing`). All keyword seams default
    to the real environment (research R1).
    """
    settings = settings or get_settings()
    provider = entry_points_provider or _default_entry_points
    lookup = dist_version_lookup or _default_dist_version
    disabled_ids = set(disabled) if disabled is not None else set(settings.plugins_disabled)

    if not _core_metadata_available():
        msg = (
            "plugin.host.metadata_missing — sane-core's own distribution metadata "
            "is unavailable; install the project (uv sync) before booting"
        )
        raise PluginLoadError(msg)

    # Deterministic order: sorted by entry-point name, then distribution
    # (ADR_S0013 §2 — same pins ⇒ identical load order across runs).
    eps: Sequence = sorted(
        provider(),
        key=lambda ep: (ep.name, getattr(getattr(ep, "dist", None), "name", "") or ""),
    )

    explicit_path = pyproject_path if pyproject_path is not None else settings.sane_pyproject_path
    pins = read_pin_table(explicit_path)

    # Hard error: a pin naming an uninstalled distribution (a pinned plugin
    # silently absent is exactly what the gate exists to prevent).
    installed_versions: dict[str, str] = {}
    for ep in eps:
        dist = getattr(ep, "dist", None)
        if dist is not None and getattr(dist, "name", None):
            installed_versions.setdefault(dist.name, getattr(dist, "version", "0.0.0"))
    for dist_name, pin in pins.items():
        if dist_name in installed_versions or lookup(dist_name) is not None:
            continue
        msg = f"plugin.missing name={dist_name} pinned={pin}"
        raise PluginLoadError(msg)

    # Unknown ids in the opt-out flag: warning, not fatal (the flag may
    # outlive an uninstall).
    discovered_names = {ep.name for ep in eps}
    for unknown in sorted(disabled_ids - discovered_names):
        logger.warning("plugin.disabled_unknown id=%s — no discovered plugin matches", unknown)

    # Plugins an admin switched off in settings. Read only when something
    # from outside sane-core is installed: built-ins can't be switched.
    if switched_off is not None:
        off = frozenset(switched_off)
    elif any(
        (getattr(getattr(ep, "dist", None), "name", None) or "") != CORE_DISTRIBUTION for ep in eps
    ):
        off = switches.read_off_ids_sync(settings.database_url)
        switches.remember_boot_read(off)
    else:
        off = frozenset()

    statuses = [
        _load_one(
            ep,
            pins,
            disabled_ids,
            api_router,
            off,
            ai_enabled=getattr(settings, "ai_enabled", False),
        )
        for ep in eps
    ]

    _STATUSES[:] = statuses
    _STATE["loaded"] = True
    return list(statuses)


def ensure_loaded(api_router: APIRouter | None = None) -> None:
    """Run the loader exactly once per process (idempotent boot hook)."""
    if _STATE["loaded"]:
        return
    load_plugins(api_router)


def all_statuses() -> list[PluginStatus]:
    """Every discovered plugin's status, in deterministic load order."""
    return list(_STATUSES)


def code_loaded(status: PluginStatus) -> bool:
    """True when this process imported the plugin's code at boot."""
    return status.state in (PluginState.LOADED, PluginState.INCOMPATIBLE)


def switchable(status: PluginStatus) -> bool:
    """True when an admin may switch this plugin in settings.

    sane-core's built-ins are shared code and stay on. A plugin the deploy
    turned off (``SANE_PLUGINS_DISABLED``) or didn't pin can't be switched on
    from settings: that needs a change to the deploy.
    """
    if status.distribution == CORE_DISTRIBUTION:
        return False
    return not (status.state is PluginState.SKIPPED and status.reason in ("disabled", "not_pinned"))


def restart_required(status: PluginStatus, *, off: bool) -> bool:
    """True when the switch and what this process imported disagree.

    Switched off with its code still loaded: the code goes at the next
    restart. Switched on but not imported at boot: it loads at the next
    restart.
    """
    if not switchable(status):
        return False
    if off:
        return code_loaded(status)
    return status.state is PluginState.SKIPPED and status.reason == SWITCHED_OFF


def get_status(plugin_id: str) -> PluginStatus | None:
    """The first status row for this plugin id, or None."""
    for status in _STATUSES:
        if status.plugin_id == plugin_id:
            return status
    return None


async def shutdown_plugins() -> None:
    """Call every loaded plugin's shutdown hook, in load order.

    Each hook runs inside its own boundary — a raising hook is logged and
    never blocks the remaining hooks or app teardown (ADR_S0013 §5).
    """
    for status in list(_STATUSES):
        if status.state not in (PluginState.LOADED, PluginState.INCOMPATIBLE):
            continue
        plugin_cls = registry.get(status.plugin_id)
        if plugin_cls is None:
            continue
        try:
            await plugin_cls().shutdown()
        except Exception:
            logger.exception("plugin.shutdown_failed id=%s", status.plugin_id)


def reset_for_testing() -> None:
    """Reset the whole plugin host: statuses + registry + socket bindings.

    ``registry.clear_for_testing()`` delegates here (research R5). Routes
    already mounted on a router object cannot be unmounted — tests that
    exercise mounting pass a fresh ``APIRouter``.
    """
    _STATUSES.clear()
    _STATE["loaded"] = False
    registry._REGISTRY.clear()
    host.reset_for_testing()
    switches.reset_for_testing()
