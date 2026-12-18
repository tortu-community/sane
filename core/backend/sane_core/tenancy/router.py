# SPDX-License-Identifier: Apache-2.0
"""The groups API: create groups, invite people, manage members and roles.

Mounted at ``/api/v1/groups``. Signed-in people can also ask to join a group
by its handle (``POST /join-requests``); a group admin approves or declines
(``/{group_id}/join-requests``). Every route needs a signed-in user (the session
cookie); the group comes from the path, not from the tenancy firewall, so these
routes work whether or not an app turns tenancy on. An app that does turn it on
lists ``/api/v1/groups`` in ``TENANCY_EXEMPT_PREFIXES`` (like ``/api/v1/auth``),
so someone with no group yet can still create one or accept an invite.

Who may do what comes from :mod:`sane_core.access`: a route names the Sane
permission it needs, and a Sane super admin may do everything. Someone who
isn't a member of a group gets ``group_not_found`` (404), the same answer as a
group that doesn't exist.

Errors use the shared envelope ``{error, message, hint?, trace_id}``; the
``error`` slugs are listed in :data:`sane_core.tenancy.groups.GROUP_ERROR_STATUS`.
"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field

from sane_core.access.checker import check_permission
from sane_core.access.registry import ADMIN_ROLE, AccessClashError, get_access_registry
from sane_core.auth.deps import CurrentSession, CurrentUser
from sane_core.auth.email import get_magic_link_provider
from sane_core.auth.models import User
from sane_core.auth.two_step import require_admin_two_step
from sane_core.config import Settings, get_settings
from sane_core.deps import DbSession
from sane_core.errors import AuthzError
from sane_core.security.ratelimit import rate_limit
from sane_core.tenancy import groups as svc
from sane_core.tenancy.groups import GroupError
from sane_core.tenancy.models import Invite, Membership, MembershipStatus, Tenant
from sane_core.users.names import Person, user_label

logger = logging.getLogger(__name__)

router = APIRouter()


# -- request and response bodies -----------------------------------------------


class GroupCreate(BaseModel):
    slug: str = Field(min_length=1, max_length=100)
    display_name: str | None = Field(default=None, max_length=200)


class GroupUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=200)


class GroupOut(BaseModel):
    id: str
    slug: str
    display_name: str | None
    role: str | None  # the caller's role; None for a super admin who isn't a member


class MyGroups(BaseModel):
    active_group_id: str | None
    groups: list[GroupOut]


class ActiveGroupSet(BaseModel):
    group_id: str | None


class MemberOut(BaseModel):
    user_id: str
    email: str
    #: How to show the member: display name, else username
    #: (sane_core.users.names.user_label).
    name: str
    username: str
    role: str
    status: str
    joined_at: datetime


class RoleChange(BaseModel):
    role: str = Field(min_length=1, max_length=100)


class InviteCreate(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    role: str = Field(default="member", min_length=1, max_length=100)


class InviteOut(BaseModel):
    id: str
    email: str
    role: str
    expires_at: datetime
    created_at: datetime


class InviteCreated(InviteOut):
    accept_url: str  # shown once; the invite only works for its email address
    email_sent: bool


class InviteAccept(BaseModel):
    token: str = Field(min_length=1, max_length=200)


class JoinRequestCreate(BaseModel):
    slug: str = Field(min_length=1, max_length=100)  # the group's handle


class JoinRequestOut(BaseModel):
    group_id: str
    slug: str
    display_name: str | None
    status: str  # "pending" until an admin decides


class JoinRequestPending(BaseModel):
    user_id: str
    email: str
    name: str  # display name, else username (like MemberOut.name)
    username: str
    requested_at: datetime


class JoinRequestApproval(BaseModel):
    role: str = Field(default=svc.JOIN_REQUEST_ROLE, min_length=1, max_length=100)


# -- permission check for /groups/{group_id}/... ---------------------------------


@dataclass(frozen=True)
class GroupAccess:
    user: User
    group: Tenant
    role: str | None


def require_group_permission(permission: str) -> Callable[..., Awaitable[GroupAccess]]:
    """Dependency: the caller must hold *permission* in the path's group."""
    if not get_access_registry().has_permission(permission):
        raise AccessClashError(f"Permission {permission!r} isn't registered.")

    async def _dependency(group_id: str, user: CurrentUser, db: DbSession) -> GroupAccess:
        membership = await svc.get_membership(db, user_id=user.id, tenant_id=group_id)
        approved = membership is not None and membership.status == MembershipStatus.APPROVED
        if not approved and not user.is_sane_admin:
            raise GroupError("group_not_found")
        group = await svc.get_group(db, group_id)
        if not await check_permission(
            db,
            user_id=user.id,
            tenant_id=group_id,
            permission=permission,
            is_sane_admin=user.is_sane_admin,
        ):
            raise AuthzError(key="sane.error.permission_denied", params={"permission": permission})
        return GroupAccess(user=user, group=group, role=membership.role_key if approved else None)

    return _dependency


def _group_out(group: Tenant, role: str | None) -> GroupOut:
    return GroupOut(id=group.id, slug=group.slug, display_name=group.display_name, role=role)


def _invite_out(invite: Invite) -> InviteOut:
    return InviteOut(
        id=invite.id,
        email=invite.email,
        role=invite.role_key,
        expires_at=invite.expires_at,
        created_at=invite.created_at,
    )


def _member_out(membership: Membership, person: User | Person) -> MemberOut:
    return MemberOut(
        user_id=membership.user_id,
        email=person.email,
        name=user_label(person),
        username=person.username,
        role=membership.role_key,
        status=membership.status,
        joined_at=membership.created_at,
    )


# -- invite email ----------------------------------------------------------------


_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def _accept_url(settings: Settings, raw_token: str) -> str:
    """The frontend page that accepts an invite.

    Built from configuration (the first ALLOWED_ORIGINS entry), never from the
    request's Host header, so a forged Host can't send the token elsewhere.
    """
    origins = settings.cors_origins
    if not origins:  # pragma: no cover - Settings always has a default origin
        msg = "ALLOWED_ORIGINS must name the frontend's origin to build invite links"
        raise RuntimeError(msg)
    return f"{origins[0].rstrip('/')}/groups/accept?token={raw_token}"


def _group_label(group: Tenant) -> str:
    name = group.display_name or group.slug
    return _CONTROL.sub(" ", name).strip()[:100]


def _inviter_label(inviter: User) -> str:
    """Who sent the invite, as Sane shows them (display name, else username)."""
    return _CONTROL.sub(" ", user_label(inviter)).strip()[:200]


async def _send_invite_email(
    settings: Settings, *, to: str, group: Tenant, inviter: User, url: str
) -> bool:
    """Email the invite. Returns False if email isn't set up or sending failed."""
    if not settings.email_configured:
        return False
    label = _group_label(group)
    who = _inviter_label(inviter)
    text = (
        f"{who} invited you to join {label}.\n\n"
        f"Accept the invite: {url}\n\n"
        f"The link works for 7 days, and only when you sign in as {to}."
    )
    body = (
        f"<p>{html.escape(who)} invited you to join "
        f"<strong>{html.escape(label)}</strong>.</p>"
        f'<p><a href="{html.escape(url)}">Accept the invite</a></p>'
        f"<p>The link works for 7 days, and only when you sign in as {html.escape(to)}.</p>"
    )
    try:
        await get_magic_link_provider(settings).send_message(
            to, subject=f"You're invited to join {label}", text=text, html=body
        )
    except Exception as exc:
        logger.warning("groups.invite.email_failed error_type=%s", type(exc).__name__)
        return False
    return True


# -- routes ----------------------------------------------------------------------


@router.post("", response_model=GroupOut, status_code=status.HTTP_201_CREATED)
async def create_group(body: GroupCreate, user: CurrentUser, db: DbSession) -> GroupOut:
    """Create a group. The caller becomes its first admin."""
    if get_settings().group_creation == "sane_admin":
        if not user.is_sane_admin:
            raise AuthzError(key="sane.error.group_creation_admin_only")
        await require_admin_two_step(db, user_id=user.id)
    group = await svc.create_group(db, owner=user, slug=body.slug, display_name=body.display_name)
    return _group_out(group, ADMIN_ROLE)


@router.get("", response_model=MyGroups)
async def list_my_groups(user: CurrentUser, session: CurrentSession, db: DbSession) -> MyGroups:
    """The caller's groups, their role in each, and the session's active group."""
    rows = await svc.list_user_groups(db, user.id)
    return MyGroups(
        active_group_id=session.active_tenant_id,
        groups=[_group_out(group, role) for group, role in rows],
    )


@router.put("/active", response_model=MyGroups)
async def set_active_group(
    body: ActiveGroupSet, user: CurrentUser, session: CurrentSession, db: DbSession
) -> MyGroups:
    """Choose which group this sign-in works in (``null`` clears the choice).

    A group the caller isn't in and a group that doesn't exist get the same
    answer (``not_a_member``), so this can't be used to find out which group
    ids exist. Only a Sane super admin, who may pick any group, is told
    ``group_not_found``.
    """
    if body.group_id is not None and user.is_sane_admin:
        await svc.get_group(db, body.group_id)
    await svc.set_active_group(db, db_session=session, user=user, tenant_id=body.group_id)
    return await list_my_groups(user, session, db)


@router.post("/accept-invite", response_model=GroupOut)
async def accept_invite(body: InviteAccept, user: CurrentUser, db: DbSession) -> GroupOut:
    """Join a group with an invite token. The caller's email must match the invite."""
    membership = await svc.accept_invite(db, raw_token=body.token, user=user)
    group = await svc.get_group(db, membership.tenant_id)
    return _group_out(group, membership.role_key)


@router.post("/join-requests", response_model=JoinRequestOut, status_code=status.HTTP_201_CREATED)
async def request_to_join(
    body: JoinRequestCreate, user: CurrentUser, db: DbSession
) -> JoinRequestOut:
    """Ask to join the group with this handle. A group admin approves or declines.

    Asking again while a request is open returns it unchanged. A member gets
    ``already_member`` (409); an unknown handle ``group_not_found`` (404).
    """
    group = await svc.get_group_by_slug(db, body.slug)
    membership = await svc.request_to_join(db, user=user, tenant_id=group.id)
    return JoinRequestOut(
        group_id=group.id,
        slug=group.slug,
        display_name=group.display_name,
        status=membership.status,
    )


@router.get("/{group_id}", response_model=GroupOut)
async def get_group(
    access: Annotated[GroupAccess, Depends(require_group_permission("group.view"))],
) -> GroupOut:
    return _group_out(access.group, access.role)


@router.patch("/{group_id}", response_model=GroupOut)
async def update_group(
    body: GroupUpdate,
    access: Annotated[GroupAccess, Depends(require_group_permission("group.edit"))],
    db: DbSession,
) -> GroupOut:
    """Rename the group. Its slug doesn't change."""
    group = await svc.rename_group(db, tenant_id=access.group.id, display_name=body.display_name)
    return _group_out(group, access.role)


@router.get("/{group_id}/members", response_model=list[MemberOut])
async def list_members(
    access: Annotated[GroupAccess, Depends(require_group_permission("members.view"))],
    db: DbSession,
) -> list[MemberOut]:
    rows = await svc.list_members_with_people(db, access.group.id)
    return [_member_out(membership, person) for membership, person in rows]


@router.patch("/{group_id}/members/{user_id}", response_model=MemberOut)
async def change_role(
    user_id: str,
    body: RoleChange,
    access: Annotated[GroupAccess, Depends(require_group_permission("members.manage"))],
    db: DbSession,
) -> MemberOut:
    """Give a member another role. Only an admin can make someone an admin."""
    membership = await svc.set_member_role(
        db,
        tenant_id=access.group.id,
        user_id=user_id,
        role_key=body.role,
        changed_by=access.user,
    )
    target = await db.get(User, membership.user_id)  # set_member_role found the membership
    return _member_out(membership, target)  # type: ignore[arg-type]


@router.delete("/{group_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    user_id: str,
    access: Annotated[GroupAccess, Depends(require_group_permission("group.view"))],
    db: DbSession,
) -> Response:
    """Remove a member, or leave the group when *user_id* is the caller's own id.

    Removing someone else needs ``members.manage``. Their data is kept. The last
    admin can't be removed or leave.
    """
    if user_id != access.user.id and not await check_permission(
        db,
        user_id=access.user.id,
        tenant_id=access.group.id,
        permission="members.manage",
        is_sane_admin=access.user.is_sane_admin,
    ):
        raise AuthzError(
            key="sane.error.permission_denied", params={"permission": "members.manage"}
        )
    await svc.remove_member(db, tenant_id=access.group.id, user_id=user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{group_id}/join-requests", response_model=list[JoinRequestPending])
async def list_join_requests(
    access: Annotated[GroupAccess, Depends(require_group_permission("members.manage"))],
    db: DbSession,
) -> list[JoinRequestPending]:
    """Requests to join that are waiting for a decision, oldest first."""
    rows = await svc.list_join_requests_with_people(db, access.group.id)
    return [
        JoinRequestPending(
            user_id=m.user_id,
            email=person.email,
            name=person.label,
            username=person.username,
            requested_at=m.updated_at,
        )
        for m, person in rows
    ]


@router.post("/{group_id}/join-requests/{user_id}/approve", response_model=MemberOut)
async def approve_join_request(
    user_id: str,
    access: Annotated[GroupAccess, Depends(require_group_permission("members.manage"))],
    db: DbSession,
    body: JoinRequestApproval | None = None,
) -> MemberOut:
    """Let the requester in, as ``member`` unless *role* says otherwise.

    Only a group admin can let someone in as an admin.
    """
    membership = await svc.approve_join_request(
        db,
        tenant_id=access.group.id,
        user_id=user_id,
        approved_by=access.user,
        role_key=(body or JoinRequestApproval()).role,
    )
    target = await db.get(User, membership.user_id)  # approve_join_request loaded it
    return _member_out(membership, target)  # type: ignore[arg-type]


@router.post("/{group_id}/join-requests/{user_id}/decline", status_code=status.HTTP_204_NO_CONTENT)
async def decline_join_request(
    user_id: str,
    access: Annotated[GroupAccess, Depends(require_group_permission("members.manage"))],
    db: DbSession,
) -> Response:
    """Turn the request down. The requester may ask again later."""
    await svc.decline_join_request(
        db, tenant_id=access.group.id, user_id=user_id, declined_by=access.user
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{group_id}/invites", response_model=list[InviteOut])
async def list_invites(
    access: Annotated[GroupAccess, Depends(require_group_permission("members.invite"))],
    db: DbSession,
) -> list[InviteOut]:
    """Invites that are still open (not accepted, revoked or expired)."""
    return [_invite_out(i) for i in await svc.list_open_invites(db, access.group.id)]


@router.post(
    "/{group_id}/invites",
    response_model=InviteCreated,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("groups.invite"))],
)
async def create_invite(
    body: InviteCreate,
    access: Annotated[GroupAccess, Depends(require_group_permission("members.invite"))],
    db: DbSession,
) -> InviteCreated:
    """Invite someone by email. An earlier open invite to the same address is revoked.

    The invite is emailed when the app has a sender configured; either way the
    accept link comes back once, so the inviter can pass it on.
    """
    settings = get_settings()
    issued = await svc.create_invite(
        db,
        tenant_id=access.group.id,
        email=body.email,
        role_key=body.role,
        invited_by=access.user,
    )
    url = _accept_url(settings, issued.raw_token)
    sent = await _send_invite_email(
        settings, to=issued.invite.email, group=access.group, inviter=access.user, url=url
    )
    return InviteCreated(**_invite_out(issued.invite).model_dump(), accept_url=url, email_sent=sent)


@router.delete("/{group_id}/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(
    invite_id: str,
    access: Annotated[GroupAccess, Depends(require_group_permission("members.invite"))],
    db: DbSession,
) -> Response:
    await svc.revoke_invite(db, tenant_id=access.group.id, invite_id=invite_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
