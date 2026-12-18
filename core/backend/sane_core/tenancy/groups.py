# SPDX-License-Identifier: Apache-2.0
"""Groups: creating them, inviting people, roles and leaving.

Plain async service functions over an :class:`AsyncSession`; they flush but
never commit, so the caller (a route's ``get_db``) owns the transaction.

Rules enforced here:

* A group always has at least one approved admin: the last admin can't be
  removed or given another role.
* An invite is accepted only by a signed-in user whose email matches the
  invite's, once, before it expires. The raw token is shown once and only its
  hash is stored.
* Roles must be registered in :mod:`sane_core.access`; :func:`sync_roles`
  copies the registry into the ``roles`` table so memberships can point at it.
* A join request is a ``pending`` membership. Asking again while pending
  changes nothing; an approved member can't ask; someone removed or declined
  may ask again. Only a ``pending`` request can be approved or declined, and
  declining marks it ``removed``. Requests and decisions are audited.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.access.registry import ADMIN_ROLE, AccessRegistry, get_access_registry
from sane_core.audit.service import record_audit
from sane_core.auth.models import Session, User
from sane_core.auth.two_step import require_admin_two_step
from sane_core.errors import SaneError
from sane_core.tenancy.models import (
    Invite,
    Membership,
    MembershipStatus,
    Role,
    Tenant,
)
from sane_core.users.names import Person

INVITE_TTL = timedelta(days=7)

#: The role a join request asks for; the approving admin may pick another.
JOIN_REQUEST_ROLE = "member"


SLUG_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,98}[a-z0-9])?$")

# Each GroupError code and the HTTP status the API answers with.
GROUP_ERROR_STATUS: dict[str, int] = {
    "invalid_slug": 422,
    "group_slug_taken": 409,
    "group_not_found": 404,
    "unknown_role": 422,
    "not_a_member": 404,
    "last_admin": 409,
    "admin_required": 403,
    "invalid_email": 422,
    "already_member": 409,
    "invite_not_found": 404,
    "invite_invalid": 410,
    "invite_email_mismatch": 403,
    "account_deleted": 409,
    "join_request_not_found": 404,
}


class GroupError(SaneError, ValueError):
    """A group action that isn't allowed. ``code`` is a stable slug for the API.

    It is a :class:`~sane_core.errors.SaneError`, so a route can let it
    propagate and the app answers with the shared error envelope. The message
    is the string ``sane.error.<code>`` unless *key* names another one.
    """

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        key: str | None = None,
        params: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message, key=key or f"sane.error.{code}", params=params)
        self.code = code
        self.slug = code
        self.status = GROUP_ERROR_STATUS.get(code, 400)


@dataclass(frozen=True)
class IssuedInvite:
    invite: Invite
    raw_token: str  # put this in the link; it is not stored


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    # Postgres hands back aware datetimes; a naive one (set in Python) is UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def hash_invite_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


# -- roles ---------------------------------------------------------------------


async def sync_roles(session: AsyncSession, registry: AccessRegistry | None = None) -> None:
    """Make the ``roles`` table match the registry (adds and relabels; never deletes)."""
    registry = registry or get_access_registry()
    existing = {r.key: r for r in (await session.execute(select(Role))).scalars()}
    for spec in registry.roles:
        row = existing.get(spec.key)
        if row is None:
            session.add(Role(key=spec.key, owner=spec.owner, label_key=spec.label_key))
        elif (row.owner, row.label_key) != (spec.owner, spec.label_key):
            row.owner = spec.owner
            row.label_key = spec.label_key
    await session.flush()


def _require_role(role_key: str) -> None:
    if not get_access_registry().has_role(role_key):
        raise GroupError("unknown_role", params={"role": role_key})


# -- groups and memberships ----------------------------------------------------


async def create_group(
    session: AsyncSession, *, owner: User, slug: str, display_name: str | None = None
) -> Tenant:
    """Create a group; *owner* becomes its first admin."""
    slug = slug.strip().lower()
    if not SLUG_PATTERN.fullmatch(slug):
        raise GroupError("invalid_slug")
    taken = await session.execute(select(Tenant.id).where(Tenant.slug == slug))
    if taken.scalar_one_or_none() is not None:
        raise GroupError("group_slug_taken", params={"slug": slug})
    await sync_roles(session)
    group = Tenant(slug=slug, display_name=display_name)
    session.add(group)
    await session.flush()
    session.add(
        Membership(
            user_id=owner.id,
            tenant_id=group.id,
            role_key=ADMIN_ROLE,
            status=MembershipStatus.APPROVED,
        )
    )
    await session.flush()
    return group


async def get_group_by_slug(session: AsyncSession, slug: str) -> Tenant:
    result = await session.execute(select(Tenant).where(Tenant.slug == slug.strip().lower()))
    group = result.scalar_one_or_none()
    if group is None:
        raise GroupError("group_not_found")
    return group


async def get_group(session: AsyncSession, tenant_id: str) -> Tenant:
    group = await session.get(Tenant, tenant_id)
    if group is None:
        raise GroupError("group_not_found")
    return group


async def rename_group(
    session: AsyncSession, *, tenant_id: str, display_name: str | None
) -> Tenant:
    group = await get_group(session, tenant_id)
    group.display_name = display_name
    await session.flush()
    return group


async def list_user_groups(session: AsyncSession, user_id: str) -> list[tuple[Tenant, str]]:
    """The groups *user_id* is an approved member of, with their role in each."""
    result = await session.execute(
        select(Tenant, Membership.role_key)
        .join(Membership, Membership.tenant_id == Tenant.id)
        .where(Membership.user_id == user_id, Membership.status == MembershipStatus.APPROVED)
        .order_by(Membership.created_at)
    )
    return [(group, role_key) for group, role_key in result.all()]


async def get_membership(
    session: AsyncSession, *, user_id: str, tenant_id: str
) -> Membership | None:
    result = await session.execute(
        select(Membership).where(Membership.user_id == user_id, Membership.tenant_id == tenant_id)
    )
    return result.scalar_one_or_none()


async def approved_group_ids(session: AsyncSession, user_id: str) -> list[str]:
    result = await session.execute(
        select(Membership.tenant_id)
        .where(Membership.user_id == user_id, Membership.status == MembershipStatus.APPROVED)
        .order_by(Membership.created_at)
    )
    return list(result.scalars())


async def list_members(session: AsyncSession, tenant_id: str) -> list[Membership]:
    result = await session.execute(
        select(Membership)
        .where(Membership.tenant_id == tenant_id, Membership.status != MembershipStatus.REMOVED)
        .order_by(Membership.created_at)
    )
    return list(result.scalars())


async def list_members_with_people(
    session: AsyncSession, tenant_id: str
) -> list[tuple[Membership, Person]]:
    """Like :func:`list_members`, paired with each member's email, name and username."""
    result = await session.execute(
        select(Membership, User.email, User.display_name, User.username)
        .join(User, User.id == Membership.user_id)
        .where(Membership.tenant_id == tenant_id, Membership.status != MembershipStatus.REMOVED)
        .order_by(Membership.created_at)
    )
    return [
        (membership, Person(email=email, display_name=display_name, username=username))
        for membership, email, display_name, username in result.all()
    ]


async def list_members_with_email(
    session: AsyncSession, tenant_id: str
) -> list[tuple[Membership, str]]:
    """Like :func:`list_members`, paired with each member's email."""
    return [(m, person.email) for m, person in await list_members_with_people(session, tenant_id)]


async def _approved_admin_count(session: AsyncSession, tenant_id: str) -> int:
    result = await session.execute(
        select(func.count())
        .select_from(Membership)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.role_key == ADMIN_ROLE,
            Membership.status == MembershipStatus.APPROVED,
        )
    )
    return int(result.scalar_one())


async def _require_member(session: AsyncSession, *, user_id: str, tenant_id: str) -> Membership:
    membership = await get_membership(session, user_id=user_id, tenant_id=tenant_id)
    if membership is None or membership.status == MembershipStatus.REMOVED:
        raise GroupError("not_a_member")
    return membership


async def _guard_last_admin(session: AsyncSession, membership: Membership) -> None:
    if (
        membership.role_key == ADMIN_ROLE
        and membership.status == MembershipStatus.APPROVED
        and await _approved_admin_count(session, membership.tenant_id) <= 1
    ):
        raise GroupError("last_admin")


async def _require_admin_to_grant_admin(
    session: AsyncSession, *, actor: User, tenant_id: str
) -> None:
    """Only a group admin (or a Sane super admin) can make someone an admin."""
    if actor.is_sane_admin:
        return
    membership = await get_membership(session, user_id=actor.id, tenant_id=tenant_id)
    if (
        membership is None
        or membership.status != MembershipStatus.APPROVED
        or membership.role_key != ADMIN_ROLE
    ):
        raise GroupError("admin_required", key="sane.error.group_admin_required")


async def set_member_role(
    session: AsyncSession,
    *,
    tenant_id: str,
    user_id: str,
    role_key: str,
    changed_by: User | None = None,
) -> Membership:
    """Give a member another role. With *changed_by*, only an admin can grant admin."""
    _require_role(role_key)
    if role_key == ADMIN_ROLE and changed_by is not None:
        await _require_admin_to_grant_admin(session, actor=changed_by, tenant_id=tenant_id)
    membership = await _require_member(session, user_id=user_id, tenant_id=tenant_id)
    if role_key != membership.role_key:
        await _guard_last_admin(session, membership)
        membership.role_key = role_key
        await session.flush()
    return membership


async def remove_member(session: AsyncSession, *, tenant_id: str, user_id: str) -> Membership:
    """Mark the membership removed. The row (and the person's data) is kept."""
    membership = await _require_member(session, user_id=user_id, tenant_id=tenant_id)
    await _guard_last_admin(session, membership)
    membership.status = MembershipStatus.REMOVED
    await session.flush()
    return membership


async def set_active_group(
    session: AsyncSession, *, db_session: Session, user: User, tenant_id: str | None
) -> None:
    """Point a sign-in session at a group the user belongs to (``None`` clears it).

    A Sane super admin may pick any group, once they have two-step sign-in on.
    """
    if tenant_id is not None:
        membership = await get_membership(session, user_id=user.id, tenant_id=tenant_id)
        if membership is None or membership.status != MembershipStatus.APPROVED:
            if not user.is_sane_admin:
                raise GroupError("not_a_member", key="sane.error.not_a_member_self")
            await require_admin_two_step(session, user_id=user.id)
    db_session.active_tenant_id = tenant_id
    await session.flush()


# -- join requests -------------------------------------------------------------


async def request_to_join(session: AsyncSession, *, user: User, tenant_id: str) -> Membership:
    """Ask to join a group: a ``pending`` membership an admin approves or declines."""
    membership = await get_membership(session, user_id=user.id, tenant_id=tenant_id)
    if membership is not None and membership.status == MembershipStatus.APPROVED:
        raise GroupError("already_member", key="sane.error.already_member_self")
    if membership is not None and membership.status == MembershipStatus.PENDING:
        return membership
    await sync_roles(session)
    if membership is None:
        membership = Membership(
            user_id=user.id,
            tenant_id=tenant_id,
            role_key=JOIN_REQUEST_ROLE,
            status=MembershipStatus.PENDING,
        )
        session.add(membership)
    else:  # removed or declined earlier: ask again on the same row
        membership.role_key = JOIN_REQUEST_ROLE
        membership.status = MembershipStatus.PENDING
        membership.invited_by_id = None
    await session.flush()
    await record_audit(
        session,
        action="membership.request",
        actor=user,
        tenant_id=tenant_id,
        target_kind="user",
        target_id=user.id,
    )
    return membership


async def list_join_requests_with_people(
    session: AsyncSession, tenant_id: str
) -> list[tuple[Membership, Person]]:
    """The group's pending requests, oldest first, each with the asker's email and names."""
    result = await session.execute(
        select(Membership, User.email, User.display_name, User.username)
        .join(User, User.id == Membership.user_id)
        .where(Membership.tenant_id == tenant_id, Membership.status == MembershipStatus.PENDING)
        .order_by(Membership.updated_at, Membership.created_at)
    )
    return [
        (membership, Person(email=email, display_name=display_name, username=username))
        for membership, email, display_name, username in result.all()
    ]


async def list_join_requests(session: AsyncSession, tenant_id: str) -> list[tuple[Membership, str]]:
    """The group's pending requests, oldest first, each with the asker's email."""
    rows = await list_join_requests_with_people(session, tenant_id)
    return [(m, person.email) for m, person in rows]


async def _require_pending(session: AsyncSession, *, tenant_id: str, user_id: str) -> Membership:
    membership = await get_membership(session, user_id=user_id, tenant_id=tenant_id)
    if membership is None or membership.status != MembershipStatus.PENDING:
        raise GroupError("join_request_not_found")
    return membership


async def approve_join_request(
    session: AsyncSession,
    *,
    tenant_id: str,
    user_id: str,
    approved_by: User,
    role_key: str = JOIN_REQUEST_ROLE,
) -> Membership:
    """Let a pending requester in with *role_key*. Only an admin can grant admin."""
    _require_role(role_key)
    if role_key == ADMIN_ROLE:
        await _require_admin_to_grant_admin(session, actor=approved_by, tenant_id=tenant_id)
    membership = await _require_pending(session, tenant_id=tenant_id, user_id=user_id)
    requester = await session.get(User, user_id)
    if requester is None or requester.deleted_at is not None:
        raise GroupError("account_deleted", key="sane.error.member_account_deleted")
    membership.role_key = role_key
    membership.status = MembershipStatus.APPROVED
    await session.flush()
    await record_audit(
        session,
        action="membership.approve",
        actor=approved_by,
        tenant_id=tenant_id,
        target_kind="user",
        target_id=user_id,
        details={"role": role_key},
    )
    return membership


async def decline_join_request(
    session: AsyncSession, *, tenant_id: str, user_id: str, declined_by: User
) -> Membership:
    """Turn a pending request down. The row is kept, marked ``removed``."""
    membership = await _require_pending(session, tenant_id=tenant_id, user_id=user_id)
    membership.status = MembershipStatus.REMOVED
    await session.flush()
    await record_audit(
        session,
        action="membership.decline",
        actor=declined_by,
        tenant_id=tenant_id,
        target_kind="user",
        target_id=user_id,
    )
    return membership


# -- invites -------------------------------------------------------------------


async def create_invite(
    session: AsyncSession,
    *,
    tenant_id: str,
    email: str,
    role_key: str,
    invited_by: User,
    ttl: timedelta = INVITE_TTL,
) -> IssuedInvite:
    """Invite *email* to the group. Any earlier open invite for that email is revoked.

    Only an admin of the group (or a Sane super admin) can invite someone as
    admin, so a member allowed to invite can't hand out more than they have.
    """
    _require_role(role_key)
    if role_key == ADMIN_ROLE:
        await _require_admin_to_grant_admin(session, actor=invited_by, tenant_id=tenant_id)
    email = _normalize_email(email)
    if "@" not in email:
        raise GroupError("invalid_email")

    member = await session.execute(
        select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.tenant_id == tenant_id,
            Membership.status == MembershipStatus.APPROVED,
            func.lower(User.email) == email,
        )
    )
    if member.scalar_one_or_none() is not None:
        raise GroupError("already_member")
    deleted = await session.execute(
        select(User.id).where(func.lower(User.email) == email, User.deleted_at.is_not(None))
    )
    if deleted.scalar_one_or_none() is not None:
        raise GroupError("account_deleted", key="sane.error.invite_account_deleted")

    now = _now()
    open_invites = await session.execute(
        select(Invite).where(
            Invite.tenant_id == tenant_id,
            Invite.email == email,
            Invite.accepted_at.is_(None),
            Invite.revoked_at.is_(None),
        )
    )
    for old in open_invites.scalars():
        old.revoked_at = now

    raw_token = secrets.token_urlsafe(32)
    invite = Invite(
        tenant_id=tenant_id,
        email=email,
        role_key=role_key,
        token_hash=hash_invite_token(raw_token),
        expires_at=now + ttl,
        invited_by_id=invited_by.id,
    )
    session.add(invite)
    await session.flush()
    return IssuedInvite(invite=invite, raw_token=raw_token)


async def revoke_invite(session: AsyncSession, *, tenant_id: str, invite_id: str) -> Invite:
    invite = await session.get(Invite, invite_id)
    if invite is None or invite.tenant_id != tenant_id:
        raise GroupError("invite_not_found")
    if invite.accepted_at is None and invite.revoked_at is None:
        invite.revoked_at = _now()
        await session.flush()
    return invite


async def list_open_invites(session: AsyncSession, tenant_id: str) -> list[Invite]:
    result = await session.execute(
        select(Invite)
        .where(
            Invite.tenant_id == tenant_id,
            Invite.accepted_at.is_(None),
            Invite.revoked_at.is_(None),
            Invite.expires_at > _now(),
        )
        .order_by(Invite.created_at)
    )
    return list(result.scalars())


async def accept_invite(session: AsyncSession, *, raw_token: str, user: User) -> Membership:
    """Accept an invite as *user*, whose email must match the invite's.

    Every way an invite can be unusable (unknown, revoked, already used,
    expired) gives the same ``invite_invalid`` error, so the answer reveals
    nothing about invites the caller doesn't hold.
    """
    result = await session.execute(
        select(Invite).where(Invite.token_hash == hash_invite_token(raw_token))
    )
    invite = result.scalar_one_or_none()
    if (
        invite is None
        or invite.revoked_at is not None
        or invite.accepted_at is not None
        or _aware(invite.expires_at) <= _now()
    ):
        raise GroupError("invite_invalid")
    if _normalize_email(user.email) != invite.email:
        raise GroupError("invite_email_mismatch")

    membership = await get_membership(session, user_id=user.id, tenant_id=invite.tenant_id)
    if membership is None:
        membership = Membership(
            user_id=user.id,
            tenant_id=invite.tenant_id,
            role_key=invite.role_key,
            status=MembershipStatus.APPROVED,
            invited_by_id=invite.invited_by_id,
        )
        session.add(membership)
    elif membership.status != MembershipStatus.APPROVED:
        membership.role_key = invite.role_key
        membership.status = MembershipStatus.APPROVED
        membership.invited_by_id = invite.invited_by_id
    # An existing approved member keeps their current role.

    invite.accepted_at = _now()
    invite.accepted_by_id = user.id
    await session.flush()
    return membership
