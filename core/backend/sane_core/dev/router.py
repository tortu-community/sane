"""Developer Tools routes — /api/v1/dev/*. See ADR-0008.

All routes beyond /config are gated by ``require_dev_tools`` (admin + capability
flag both required). /config itself requires only admin, so the Settings UI
can render the toggle regardless of whether the capability is currently on.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Request, status

from sane_core.auth.service import create_session
from sane_core.deps import DbSession
from sane_core.dev.deps import DevToolsUser, SaneAdminUser
from sane_core.dev.schemas import (
    AutomationTokenResponse,
    DevConfigResponse,
    DevConfigToggleRequest,
)
from sane_core.dev.service import (
    count_audit_log_rows,
    get_sane_config,
    set_developer_tools_enabled,
    write_audit_log,
)
from sane_core.security.ratelimit import client_ip
from sane_core.users.names import user_label

router = APIRouter()

# How long an automation token stays valid. Intentionally short so a leaked
# token has a small blast radius.
_AUTOMATION_TOKEN_TTL_HOURS = 1


# ---------------------------------------------------------------------------
# Config — admin-only, but NOT capability-gated. Admins need to see the toggle
# even when dev tools are disabled so they can enable them.
# ---------------------------------------------------------------------------


@router.get(
    "/config",
    response_model=DevConfigResponse,
    summary="Current dev-tools capability state (admin-only)",
)
async def get_config(user: SaneAdminUser, db: DbSession) -> DevConfigResponse:
    config = await get_sane_config(db)
    rows = await count_audit_log_rows(db)
    enabled_by = config.enabled_by
    return DevConfigResponse(
        developer_tools_enabled=config.developer_tools_enabled,
        developer_tools_enabled_at=config.developer_tools_enabled_at,
        developer_tools_enabled_by_email=enabled_by.email if enabled_by else None,
        developer_tools_enabled_by_name=user_label(enabled_by) if enabled_by else None,
        audit_log_rows=rows,
    )


@router.put(
    "/config",
    response_model=DevConfigResponse,
    summary="Flip the dev-tools capability flag (admin-only)",
)
async def toggle_config(
    payload: DevConfigToggleRequest,
    user: SaneAdminUser,
    db: DbSession,
) -> DevConfigResponse:
    config = await set_developer_tools_enabled(
        db, enabled=payload.developer_tools_enabled, actor=user
    )
    # Audit the flip regardless of capability state — this is a privileged
    # action worth recording whether the toggle was turning on or off.
    await write_audit_log(
        db,
        actor=user,
        route="/api/v1/dev/config",
        method="PUT",
        status_code=200,
        request_params={"developer_tools_enabled": payload.developer_tools_enabled},
    )
    rows = await count_audit_log_rows(db)
    enabled_by = config.enabled_by
    return DevConfigResponse(
        developer_tools_enabled=config.developer_tools_enabled,
        developer_tools_enabled_at=config.developer_tools_enabled_at,
        developer_tools_enabled_by_email=enabled_by.email if enabled_by else None,
        developer_tools_enabled_by_name=user_label(enabled_by) if enabled_by else None,
        audit_log_rows=rows,
    )


# ---------------------------------------------------------------------------
# Automation token — capability-gated. Equivalent to the interim
# /api/v1/auth/automation-token endpoint it replaces (see ADR-0008 §6).
# ---------------------------------------------------------------------------


@router.post(
    "/automation-token",
    response_model=AutomationTokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Mint a short-lived session token (admin + capability required)",
)
async def create_automation_token(
    user: DevToolsUser,
    request: Request,
    db: DbSession,
    user_agent: Annotated[str | None, Header()] = None,
) -> AutomationTokenResponse:
    # The caller already holds a full session (with its second step done, if
    # they have two-step), so the token is minted signed in.
    session, raw_token = await create_session(
        db,
        user=user,
        user_agent=f"automation:{user_agent or 'unknown'}",
        ip_address=client_ip(request),
        ttl_hours=_AUTOMATION_TOKEN_TTL_HOURS,
        second_step_done=True,
    )
    await write_audit_log(
        db,
        actor=user,
        route="/api/v1/dev/automation-token",
        method="POST",
        status_code=201,
        request_params={"ttl_hours": _AUTOMATION_TOKEN_TTL_HOURS},
        notes=f"session_id={session.id}",
    )
    return AutomationTokenResponse(token=raw_token, expires_at=session.expires_at)
