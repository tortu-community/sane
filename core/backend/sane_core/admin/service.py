# SPDX-License-Identifier: Apache-2.0
"""Paged, filtered reads for the admin pages.

Plain async functions over an :class:`AsyncSession`. They only read; every
change goes through the owning module's service functions. Each list returns
a :class:`Page` (the rows plus the total before paging); the routes cap
``limit`` at :data:`MAX_PAGE_SIZE`.

Group-scoped reads (:func:`list_audit_events` with ``tenant_id``,
:func:`list_service_keys_page` with a group owner) narrow to that one group
in SQL, so another group's rows are never loaded.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit.models import AuditEvent
from sane_core.auth.models import User
from sane_core.service_keys.models import ServiceKey, ServiceKeyOwnerKind
from sane_core.tenancy.models import Membership, Tenant
from sane_core.users.names import label_of

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100

UserSort = Literal["email", "display_name", "username", "created_at", "deleted_at", "is_sane_admin"]
UserStatus = Literal["all", "active", "deleted"]
SortOrder = Literal["asc", "desc"]


T = TypeVar("T")


@dataclass(frozen=True)
class Page(Generic[T]):
    items: list[T]
    total: int


async def _page(db: AsyncSession, stmt: Select[Any], *, limit: int, offset: int) -> Page[Any]:
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (await db.execute(stmt.limit(limit).offset(offset))).all()
    return Page(items=list(rows), total=total)


# -- users ---------------------------------------------------------------------


async def list_users(
    db: AsyncSession,
    *,
    q: str | None = None,
    status: UserStatus = "all",
    sort: UserSort = "created_at",
    order: SortOrder = "desc",
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> Page[User]:
    """Every user, deleted ones included unless *status* says otherwise.

    *q* matches anywhere in the email, the display name or the username,
    ignoring case.
    Ties sort by id, so paging is stable.
    """
    stmt = select(User)
    if q and q.strip():
        needle = q.strip().lower()
        stmt = stmt.where(
            or_(
                func.lower(User.email).contains(needle, autoescape=True),
                func.lower(func.coalesce(User.display_name, "")).contains(needle, autoescape=True),
                func.lower(User.username).contains(needle, autoescape=True),
            )
        )
    if status == "active":
        stmt = stmt.where(User.deleted_at.is_(None))
    elif status == "deleted":
        stmt = stmt.where(User.deleted_at.is_not(None))
    column = getattr(User, sort)
    ordered = column.asc() if order == "asc" else column.desc()
    # Nulls (no display name, not deleted) go last either way.
    stmt = stmt.order_by(column.is_(None), ordered, User.id)
    page = await _page(db, stmt, limit=limit, offset=offset)
    return Page(items=[row[0] for row in page.items], total=page.total)


@dataclass(frozen=True)
class UserGroup:
    id: str
    slug: str
    display_name: str | None
    role: str
    status: str
    since: datetime


async def list_user_groups(db: AsyncSession, user_id: str) -> list[UserGroup]:
    """Every group the user has a membership row in (any status), by handle."""
    result = await db.execute(
        select(Membership, Tenant)
        .join(Tenant, Tenant.id == Membership.tenant_id)
        .where(Membership.user_id == user_id)
        .order_by(Tenant.slug)
    )
    return [
        UserGroup(
            id=tenant.id,
            slug=tenant.slug,
            display_name=tenant.display_name,
            role=membership.role_key,
            status=membership.status,
            since=membership.created_at,
        )
        for membership, tenant in result.all()
    ]


# -- audit log -----------------------------------------------------------------


@dataclass(frozen=True)
class AuditRow:
    event: AuditEvent
    actor_email: str | None
    #: How the actor is shown (:func:`sane_core.users.names.user_label`), for a
    #: user actor that still exists.
    actor_name: str | None = None


async def list_audit_events(
    db: AsyncSession,
    *,
    tenant_id: str | None = None,
    action: str | None = None,
    actor: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> Page[AuditRow]:
    """Audit events, newest first.

    * ``tenant_id``: only that group's rows (``None``: every row).
    * ``action``: an exact action (``user.delete``), or a prefix ending in a
      dot (``membership.``).
    * ``actor``: an actor id, a user's email or a user's username (any
      case).
    * ``since`` / ``until``: ``occurred_at`` from ``since`` up to (not
      including) ``until``.
    """
    stmt = select(AuditEvent, User.email, User.display_name, User.username).outerjoin(
        User, and_(AuditEvent.actor_kind == "user", User.id == AuditEvent.actor_id)
    )
    if tenant_id is not None:
        stmt = stmt.where(AuditEvent.tenant_id == tenant_id)
    if action and action.strip():
        wanted = action.strip()
        if wanted.endswith("."):
            stmt = stmt.where(AuditEvent.action.startswith(wanted, autoescape=True))
        else:
            stmt = stmt.where(AuditEvent.action == wanted)
    if actor and actor.strip():
        who = actor.strip()
        stmt = stmt.where(
            or_(
                AuditEvent.actor_id == who,
                func.lower(User.email) == who.lower(),
                func.lower(User.username) == who.lower(),
            )
        )
    if since is not None:
        stmt = stmt.where(AuditEvent.occurred_at >= since)
    if until is not None:
        stmt = stmt.where(AuditEvent.occurred_at < until)
    stmt = stmt.order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc())
    page = await _page(db, stmt, limit=limit, offset=offset)
    return Page(
        items=[
            AuditRow(
                event=event,
                actor_email=email,
                actor_name=(
                    label_of(email=email, display_name=display_name, username=username)
                    if email is not None
                    else None
                ),
            )
            for event, email, display_name, username in page.items
        ],
        total=page.total,
    )


# -- service keys --------------------------------------------------------------


async def list_service_keys_page(
    db: AsyncSession,
    *,
    owner_kind: ServiceKeyOwnerKind,
    owner_id: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
    offset: int = 0,
) -> Page[ServiceKey]:
    """Keys of one kind of owner, newest first; ``owner_id=None`` means every owner.

    Revoked and expired keys are included, as in
    :func:`sane_core.service_keys.list_service_keys`.
    """
    stmt = select(ServiceKey).where(ServiceKey.owner_kind == owner_kind.value)
    if owner_id is not None:
        stmt = stmt.where(ServiceKey.owner_id == owner_id)
    stmt = stmt.order_by(ServiceKey.created_at.desc(), ServiceKey.id.desc())
    page = await _page(db, stmt, limit=limit, offset=offset)
    return Page(items=[row[0] for row in page.items], total=page.total)
