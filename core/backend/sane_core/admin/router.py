# SPDX-License-Identifier: Apache-2.0
"""Install-wide admin routes, mounted at ``/api/v1/admin``.

Everything here but ``GET /access`` needs a Sane super admin
(:func:`sane_core.access.require_sane_admin`): signed out is a 401, signed in
without the flag a 403 (``admin_required``). Lists are paged on the server:
``limit`` (1 to 100, default 25) and ``offset``, and answer
``{items, total, limit, offset}``.

| Route | Does |
|---|---|
| ``GET /access`` | which admin pages the caller may open (any signed-in user) |
| ``GET /users`` | users, with search, status filter, sort and paging |
| ``GET /users/{id}`` | one user and the groups they have a membership in |
| ``DELETE /users/{id}`` | soft-delete a user (``soft_delete_user``) |
| ``GET /users/{id}/picture`` | a user's profile picture (``?size=small``) |
| ``DELETE /users/{id}/picture`` | remove a user's profile picture |
| ``GET /audit`` | every audit row, filtered by group, action, actor and time |
| ``GET /service-keys`` | the app's keys (owner kind ``app``) |
| ``POST /service-keys`` | issue an app key; the whole key comes back once |
| ``POST /service-keys/{id}/revoke`` | revoke an app key |
| ``GET /plugins``, ``PUT /plugins/{id}`` | plugin switches (:mod:`sane_core.admin.plugins`) |
| ``POST /restart`` | restart the server process (:mod:`sane_core.admin.plugins`) |

A group's own audit log and keys are in :mod:`sane_core.admin.group_router`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response, status

from sane_core.access.checker import check_permission
from sane_core.access.deps import SaneAdmin
from sane_core.access.registry import get_access_registry
from sane_core.admin import service as svc
from sane_core.admin.keys import issue_key_over_http
from sane_core.admin.plugins import router as plugins_router
from sane_core.admin.schemas import (
    ActiveGroupOut,
    AdminAccessOut,
    AdminUserDetail,
    AdminUserGroupOut,
    AdminUserOut,
    AppServiceKeyCreate,
    AuditEventOut,
    PageOut,
    ServiceKeyIssued,
    ServiceKeyOut,
    as_utc,
)
from sane_core.auth.deps import CurrentSession, CurrentUser
from sane_core.auth.models import User
from sane_core.auth.two_step import TwoStepSetupRequiredError
from sane_core.deps import DbSession
from sane_core.errors import NotFoundError, SaneError
from sane_core.service_keys import ServiceKey, ServiceKeyOwner, revoke_service_key
from sane_core.service_keys.models import ServiceKeyOwnerKind
from sane_core.tenancy.groups import get_membership
from sane_core.tenancy.models import MembershipStatus, Tenant
from sane_core.users.picture import Size, read_picture, remove_picture
from sane_core.users.picture_router import picture_response
from sane_core.users.service import soft_delete_user

router = APIRouter()

Limit = Annotated[int, Query(ge=1, le=svc.MAX_PAGE_SIZE)]
Offset = Annotated[int, Query(ge=0)]


class CannotDeleteSelfError(SaneError):
    """A super admin tried to delete their own account from the admin pages."""

    slug = "cannot_delete_self"
    status = 409

    def __init__(self) -> None:
        super().__init__(
            "You can't delete your own account here.",
            hint="Ask another Sane admin to do it.",
        )


@router.get("/access", response_model=AdminAccessOut)
async def admin_access(user: CurrentUser, session: CurrentSession, db: DbSession) -> AdminAccessOut:
    """Which admin pages to show: the super admin flag and the active group's permissions.

    Only for showing and hiding links; every admin route checks again.
    """
    registry = get_access_registry()
    active: ActiveGroupOut | None = None
    held: list[str] = []
    group_id = session.active_tenant_id
    group = await db.get(Tenant, group_id) if group_id else None
    if group is not None:
        membership = await get_membership(db, user_id=user.id, tenant_id=group.id)
        approved = membership is not None and membership.status == MembershipStatus.APPROVED
        if approved or user.is_sane_admin:
            active = ActiveGroupOut(
                id=group.id,
                slug=group.slug,
                display_name=group.display_name,
                role=membership.role_key if approved and membership else None,
            )
            for spec in registry.permissions:
                try:
                    allowed = await check_permission(
                        db,
                        user_id=user.id,
                        tenant_id=group.id,
                        permission=spec.key,
                        is_sane_admin=user.is_sane_admin,
                    )
                except TwoStepSetupRequiredError:
                    # Held, but usable only once two-step sign-in is on: the
                    # page's own request says so and the screens send them there.
                    allowed = True
                if allowed:
                    held.append(spec.key)
    return AdminAccessOut(
        is_sane_admin=user.is_sane_admin,
        active_group=active,
        group_permissions=sorted(held),
        registered_permissions=(
            sorted(p.key for p in registry.permissions) if user.is_sane_admin else []
        ),
        roles=[r.key for r in registry.roles],
    )


# -- users -----------------------------------------------------------------------


@router.get("/users", response_model=PageOut[AdminUserOut])
async def list_users(
    *,
    _admin: SaneAdmin,
    db: DbSession,
    q: Annotated[str | None, Query(max_length=255)] = None,
    status: svc.UserStatus = "all",
    sort: svc.UserSort = "created_at",
    order: svc.SortOrder = "desc",
    limit: Limit = svc.DEFAULT_PAGE_SIZE,
    offset: Offset = 0,
) -> PageOut[AdminUserOut]:
    """Users, deleted ones included (``status`` narrows), searched by email or name."""
    page = await svc.list_users(
        db, q=q, status=status, sort=sort, order=order, limit=limit, offset=offset
    )
    return PageOut(
        items=[AdminUserOut.of(u) for u in page.items],
        total=page.total,
        limit=limit,
        offset=offset,
    )


async def _user_or_404(db: DbSession, user_id: str) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise NotFoundError("That user doesn't exist.")
    return user


@router.get("/users/{user_id}", response_model=AdminUserDetail)
async def get_user(user_id: str, _admin: SaneAdmin, db: DbSession) -> AdminUserDetail:
    user = await _user_or_404(db, user_id)
    groups = await svc.list_user_groups(db, user.id)
    return AdminUserDetail(
        **AdminUserOut.of(user).model_dump(),
        groups=[AdminUserGroupOut.of(g) for g in groups],
    )


@router.delete("/users/{user_id}", response_model=AdminUserOut)
async def delete_user(user_id: str, admin: SaneAdmin, db: DbSession) -> AdminUserOut:
    """Soft-delete a user (:func:`soft_delete_user`): their sessions end, open
    invites to them are revoked, their rows are kept. Deleting twice changes
    nothing. A super admin can't delete themself here.
    """
    user = await _user_or_404(db, user_id)
    if user.id == admin.id:
        raise CannotDeleteSelfError
    await soft_delete_user(db, user, actor=admin)
    return AdminUserOut.of(user)


@router.get(
    "/users/{user_id}/picture",
    response_class=Response,
    responses={200: {"content": {"image/webp": {}}}, 404: {"description": "No picture"}},
)
async def get_user_picture(
    request: Request,
    user_id: str,
    _admin: SaneAdmin,
    db: DbSession,
    size: Size = "large",
) -> Response:
    """A user's profile picture (deleted users included), for the admin pages; 404 without one."""
    user = await _user_or_404(db, user_id)
    found = await read_picture(user, size)
    if found is None:
        raise NotFoundError(key="sane.error.picture_not_found")
    storage_id, data = found
    return picture_response(request, storage_id, data, current=False)


@router.delete("/users/{user_id}/picture", response_model=AdminUserOut)
async def delete_user_picture(user_id: str, admin: SaneAdmin, db: DbSession) -> AdminUserOut:
    """Remove a user's profile picture (say, one that breaks the rules).

    Records ``user.picture.remove`` by the admin. Removing it twice changes
    nothing.
    """
    user = await _user_or_404(db, user_id)
    await remove_picture(db, user, actor=admin)
    return AdminUserOut.of(user)


# -- audit -----------------------------------------------------------------------


@router.get("/audit", response_model=PageOut[AuditEventOut])
async def list_audit(
    *,
    _admin: SaneAdmin,
    db: DbSession,
    group_id: Annotated[str | None, Query(max_length=36)] = None,
    action: Annotated[str | None, Query(max_length=100)] = None,
    actor: Annotated[str | None, Query(max_length=255)] = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: Limit = svc.DEFAULT_PAGE_SIZE,
    offset: Offset = 0,
) -> PageOut[AuditEventOut]:
    """Every audit row, newest first. ``action`` is exact, or a prefix ending
    in a dot; ``actor`` is an actor id, a user's email or username; ``since`` and
    ``until`` bound ``occurred_at`` (``until`` excluded)."""
    page = await svc.list_audit_events(
        db,
        tenant_id=group_id or None,
        action=action,
        actor=actor,
        since=as_utc(since),
        until=as_utc(until),
        limit=limit,
        offset=offset,
    )
    return PageOut(
        items=[AuditEventOut.of(r) for r in page.items],
        total=page.total,
        limit=limit,
        offset=offset,
    )


# -- the app's service keys ------------------------------------------------------


@router.get("/service-keys", response_model=PageOut[ServiceKeyOut])
async def list_app_keys(
    _admin: SaneAdmin,
    db: DbSession,
    limit: Limit = svc.DEFAULT_PAGE_SIZE,
    offset: Offset = 0,
) -> PageOut[ServiceKeyOut]:
    """App-owned keys (any app id), revoked and expired ones included, newest first."""
    page = await svc.list_service_keys_page(
        db, owner_kind=ServiceKeyOwnerKind.APP, limit=limit, offset=offset
    )
    return PageOut(
        items=[ServiceKeyOut.of(k) for k in page.items],
        total=page.total,
        limit=limit,
        offset=offset,
    )


@router.post("/service-keys", response_model=ServiceKeyIssued, status_code=status.HTTP_201_CREATED)
async def issue_app_key(
    body: AppServiceKeyCreate, admin: SaneAdmin, db: DbSession
) -> ServiceKeyIssued:
    """Issue a key for the app ``app_id``. The whole key is in this answer only."""
    return await issue_key_over_http(
        db, owner=ServiceKeyOwner.app(body.app_id), body=body, issued_by=admin
    )


@router.post("/service-keys/{key_id}/revoke", response_model=ServiceKeyOut)
async def revoke_app_key(key_id: str, admin: SaneAdmin, db: DbSession) -> ServiceKeyOut:
    """Revoke an app key. A group's key is revoked through its group."""
    key = await db.get(ServiceKey, key_id)
    if key is None or key.owner_kind != ServiceKeyOwnerKind.APP:
        raise NotFoundError("That service key doesn't exist.")
    revoked = await revoke_service_key(
        db, owner=ServiceKeyOwner.app(key.owner_id), key_id=key.id, revoked_by=admin
    )
    return ServiceKeyOut.of(revoked)


# Plugin switches and restarting live in their own module.
router.include_router(plugins_router)
