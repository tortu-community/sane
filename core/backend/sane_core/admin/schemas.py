# SPDX-License-Identifier: Apache-2.0
"""Request and response bodies for the admin API."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Generic, TypeVar

from pydantic import BaseModel, Field

from sane_core.admin.service import AuditRow, UserGroup
from sane_core.auth.models import User
from sane_core.auth.schemas import picture_url_for
from sane_core.service_keys.models import ServiceKey

T = TypeVar("T")


class PageOut(BaseModel, Generic[T]):
    items: list[T]
    total: int  # rows matching the filters, before paging
    limit: int
    offset: int


# -- what the caller may see ---------------------------------------------------


class ActiveGroupOut(BaseModel):
    id: str
    slug: str
    display_name: str | None
    role: str | None  # the caller's role; None for a Sane admin who isn't a member


class AdminAccessOut(BaseModel):
    """Which admin pages to show the caller. The routes check again on every call."""

    is_sane_admin: bool
    active_group: ActiveGroupOut | None
    #: Permissions the caller holds in the active group (empty with no group).
    group_permissions: list[str]
    #: Every registered permission, for a super admin's app-key form (else empty).
    registered_permissions: list[str]
    #: The roles a member can be given (Sane's and the app's), in registry order.
    roles: list[str]


# -- users -----------------------------------------------------------------------


class AdminUserOut(BaseModel):
    id: str
    email: str
    display_name: str | None
    username: str  # unique ignoring case; Authentik's, chosen, or provisional
    username_provisional: bool  # a provisional name, not chosen yet
    is_sane_admin: bool
    created_at: datetime
    deleted_at: datetime | None
    # The user's picture as an admin fetches it, or null (show initials).
    picture_url: str | None = None
    picture_small_url: str | None = None

    @classmethod
    def of(cls, user: User) -> AdminUserOut:
        path = f"/api/v1/admin/users/{user.id}/picture"
        return cls(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            username=user.username,
            username_provisional=user.username_provisional,
            is_sane_admin=user.is_sane_admin,
            created_at=user.created_at,
            deleted_at=user.deleted_at,
            picture_url=picture_url_for(path, user.picture_id),
            picture_small_url=picture_url_for(path, user.picture_small_id, small=True),
        )


class AdminUserGroupOut(BaseModel):
    id: str
    slug: str
    display_name: str | None
    role: str
    status: str  # pending, approved or removed
    since: datetime

    @classmethod
    def of(cls, group: UserGroup) -> AdminUserGroupOut:
        return cls(**group.__dict__)


class AdminUserDetail(AdminUserOut):
    groups: list[AdminUserGroupOut]


# -- audit -----------------------------------------------------------------------


class AuditEventOut(BaseModel):
    id: str
    occurred_at: datetime
    actor_kind: str
    actor_id: str | None
    actor_email: str | None  # for a user actor that still exists
    # How to show a user actor that still exists: display name, else
    # username (sane_core.users.names.user_label).
    actor_name: str | None = None
    acting_as_kind: str | None
    acting_as_id: str | None
    tenant_id: str | None
    action: str
    target_kind: str | None
    target_id: str | None
    request_id: str | None
    details: dict | None

    @classmethod
    def of(cls, row: AuditRow) -> AuditEventOut:
        e = row.event
        return cls(
            id=e.id,
            occurred_at=e.occurred_at,
            actor_kind=e.actor_kind,
            actor_id=e.actor_id,
            actor_email=row.actor_email,
            actor_name=row.actor_name,
            acting_as_kind=e.acting_as_kind,
            acting_as_id=e.acting_as_id,
            tenant_id=e.tenant_id,
            action=e.action,
            target_kind=e.target_kind,
            target_id=e.target_id,
            request_id=e.request_id,
            details=e.details,
        )


# -- service keys --------------------------------------------------------------


class ServiceKeyOut(BaseModel):
    id: str
    name: str
    owner_kind: str
    owner_id: str
    prefix: str
    permissions: list[str]
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    status: str  # active, revoked or expired

    @classmethod
    def of(cls, key: ServiceKey) -> ServiceKeyOut:
        if key.revoked_at is not None:
            state = "revoked"
        elif key.is_usable():
            state = "active"
        else:
            state = "expired"
        return cls(
            id=key.id,
            name=key.name,
            owner_kind=key.owner_kind,
            owner_id=key.owner_id,
            prefix=key.prefix,
            permissions=list(key.permissions),
            created_at=key.created_at,
            expires_at=key.expires_at,
            revoked_at=key.revoked_at,
            last_used_at=key.last_used_at,
            status=state,
        )


class ServiceKeyIssued(ServiceKeyOut):
    key: str  # the whole key, shown this once; only its hash is stored


class ServiceKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    permissions: list[str] = Field(min_length=1, max_length=100)
    expires_at: datetime | None = None  # time-zone aware, in the future


class AppServiceKeyCreate(ServiceKeyCreate):
    app_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9][a-z0-9._-]*$")


def as_utc(value: datetime | None) -> datetime | None:
    """A query or body time as aware UTC; a naive one is taken to be UTC."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
