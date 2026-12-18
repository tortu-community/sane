"""Developer Tools request/response schemas. See ADR-0008."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class DevConfigResponse(BaseModel):
    """GET /api/v1/dev/config — current instance capability state.

    Returned to admins regardless of whether dev tools are enabled, so the
    Settings UI can render the toggle. Non-admins see 404.
    """

    developer_tools_enabled: bool
    developer_tools_enabled_at: datetime | None = None
    developer_tools_enabled_by_email: EmailStr | None = None
    #: Who turned them on, as Sane shows them: display name, else username
    #: (:func:`sane_core.users.names.user_label`).
    developer_tools_enabled_by_name: str | None = None
    audit_log_rows: int = 0
    audit_log_threshold: int = Field(
        default=100_000,
        description="Row count at which the Settings UI surfaces a size alert.",
    )


class DevConfigToggleRequest(BaseModel):
    """PUT /api/v1/dev/config body."""

    developer_tools_enabled: bool


class AutomationTokenResponse(BaseModel):
    """POST /api/v1/dev/automation-token response body.

    The raw token is returned exactly once at creation time. Only the SHA-256
    hash is persisted, so if the caller loses this value they must mint a new
    one.
    """

    model_config = ConfigDict(json_schema_extra={"example": {"token": "...", "expires_at": "..."}})

    token: str = Field(description="Raw session token (64 hex chars). Show once.")
    expires_at: datetime
