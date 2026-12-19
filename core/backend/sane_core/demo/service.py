# SPDX-License-Identifier: Apache-2.0
"""Seed, wipe and reset the demo data.

* :func:`seed_demo` makes the demo group, a few demo users (``@example.com``,
  the domain reserved for examples, so no real address is ever used) and some
  sample posts, through the same service functions the API uses, then runs
  each app's and plugin's seeder. Fake values come from polyfactory with a
  fixed seed, so every run makes the same data.
* :func:`wipe_demo` deletes the demo data and nothing else: the marked users
  and groups (``demo_marks``), groups only demo users belong to (made by
  visitors while signed in as a demo user), and what hangs off them.
* :func:`reset_demo` wipes and reseeds in one transaction.

Each one refuses unless ``DEMO`` is on; the two that delete also refuse with
``ENV=production`` unless ``DEMO_ALLOW_PRODUCTION_RESET`` is set. Functions
flush but never commit: the caller owns the transaction.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import Delete, Table, delete, exists, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit.service import record_audit
from sane_core.auth.models import User
from sane_core.auth.service import create_user
from sane_core.config import Settings, get_settings
from sane_core.connections.models import Connection
from sane_core.content.service import create_post
from sane_core.database import Base
from sane_core.demo.errors import DemoOffError, DemoResetRefusedError
from sane_core.demo.factories import fake_people, fake_posts
from sane_core.demo.models import DemoMark, DemoMarkKind
from sane_core.demo.registry import DemoContext, DemoScope, all_seeders
from sane_core.service_keys.models import ServiceKey
from sane_core.tenancy.groups import approve_join_request, create_group, request_to_join
from sane_core.tenancy.models import (
    AdminActingPersona,
    Membership,
    MembershipStatus,
    Persona,
    Tenant,
    UserActivePersona,
)
from sane_core.users.service import update_profile

logger = logging.getLogger(__name__)

#: The seed every run uses unless told otherwise, so demo data repeats.
DEMO_SEED = 20261203
#: The demo group's handle.
DEMO_GROUP_SLUG = "demo"
#: The demo users' addresses. The first is the one-click sign-in user and the
#: group's admin. example.com is reserved for examples (RFC 2606): no mailbox.
DEMO_USER_EMAILS = ("demo@example.com", "demo2@example.com", "demo3@example.com")
DEMO_SIGN_IN_EMAIL = DEMO_USER_EMAILS[0]
#: Sample posts each demo user gets.
DEMO_POSTS_PER_USER = 2

# Postgres advisory-lock key: one seed or reset at a time across processes.
_LOCK_KEY = 0x53414E45_44454D4F  # "SANE" "DEMO"


@dataclass(frozen=True)
class DemoSeedResult:
    """What a seed did. ``created`` is False when demo data was already there."""

    created: bool
    users: int = 0
    posts: int = 0
    seeders: tuple[str, ...] = field(default_factory=tuple)


def check_demo_on(settings: Settings | None = None) -> None:
    """Raise :class:`DemoOffError` unless ``DEMO`` is on."""
    if not (settings or get_settings()).demo:
        raise DemoOffError


def check_demo_reset_allowed(settings: Settings | None = None) -> None:
    """Raise unless deleting demo data is allowed here.

    It needs ``DEMO`` on, and with ``ENV=production`` also
    ``DEMO_ALLOW_PRODUCTION_RESET`` (a demo site runs in production, so it
    sets both; no other production install ever should).
    """
    settings = settings or get_settings()
    check_demo_on(settings)
    if settings.is_production and not settings.demo_allow_production_reset:
        raise DemoResetRefusedError


async def _lock(db: AsyncSession) -> None:
    """Hold the demo lock until the transaction ends."""
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})


async def _delete(db: AsyncSession, statement: Delete) -> None:
    """Run a bulk delete without touching the identity map (see :func:`wipe_demo`)."""
    await db.execute(statement, execution_options={"synchronize_session": False})


async def _marked(db: AsyncSession, kind: DemoMarkKind) -> set[str]:
    result = await db.execute(select(DemoMark.target_id).where(DemoMark.kind == kind))
    return set(result.scalars())


async def is_demo_seeded(db: AsyncSession) -> bool:
    """True when the demo data exists (any demo mark)."""
    return (await db.execute(select(exists().select_from(DemoMark)))).scalar_one()


async def get_demo_sign_in_user(db: AsyncSession) -> User | None:
    """The demo user the one-click sign-in opens a session for, or None before a seed.

    Only a *marked* user with the sign-in address qualifies, so a visitor who
    registered that address on an unseeded site never gets signed in as it.
    """
    result = await db.execute(
        select(User)
        .join(DemoMark, (DemoMark.target_id == User.id) & (DemoMark.kind == DemoMarkKind.USER))
        .where(User.email == DEMO_SIGN_IN_EMAIL)
    )
    return result.scalar_one_or_none()


async def get_demo_group_id(db: AsyncSession, user: User) -> str | None:
    """The demo group's id if ``user`` is an approved member of it, else None."""
    result = await db.execute(
        select(Membership.tenant_id)
        .join(
            DemoMark,
            (DemoMark.target_id == Membership.tenant_id) & (DemoMark.kind == DemoMarkKind.GROUP),
        )
        .where(Membership.user_id == user.id, Membership.status == MembershipStatus.APPROVED)
    )
    return result.scalars().first()


async def demo_scope(db: AsyncSession) -> DemoScope:
    """The users and groups that are demo data.

    Marked users and groups, plus every group whose members (in any status)
    are all demo users: those were made by visitors signed in as one.
    """
    user_ids = await _marked(db, DemoMarkKind.USER)
    group_ids = await _marked(db, DemoMarkKind.GROUP)
    if user_ids:
        has_demo_member = exists().where(
            Membership.tenant_id == Tenant.id, Membership.user_id.in_(user_ids)
        )
        has_other_member = exists().where(
            Membership.tenant_id == Tenant.id, Membership.user_id.not_in(user_ids)
        )
        result = await db.execute(select(Tenant.id).where(has_demo_member, ~has_other_member))
        group_ids |= set(result.scalars())
    return DemoScope(user_ids=frozenset(user_ids), group_ids=frozenset(group_ids))


def _restricts_group_delete(table: Table) -> bool:
    """True for a table whose rows belong to a group and block deleting it.

    That is a ``tenant_id`` foreign key to ``tenants.id`` without ``ON DELETE
    CASCADE`` or ``SET NULL``: every ``TenantScopedMixin`` table (an app's
    group-owned rows included) and ``personas``.
    """
    column = table.columns.get("tenant_id")
    if column is None:
        return False
    return any(
        fk.column.table.name == Tenant.__tablename__
        and (fk.ondelete or "").upper() not in ("CASCADE", "SET NULL")
        for fk in column.foreign_keys
    )


async def _delete_group_rows(db: AsyncSession, group_ids: list[str]) -> None:
    """Delete every row in Sane's metadata that would stop the groups being deleted."""
    personas = select(Persona.persona_id).where(Persona.tenant_id.in_(group_ids))
    await _delete(
        db, delete(UserActivePersona).where(UserActivePersona.active_persona_id.in_(personas))
    )
    await _delete(
        db, delete(AdminActingPersona).where(AdminActingPersona.acting_persona_id.in_(personas))
    )
    for table in reversed(Base.metadata.sorted_tables):
        if _restricts_group_delete(table):
            await _delete(db, delete(table).where(table.c.tenant_id.in_(group_ids)))


async def wipe_demo(db: AsyncSession, *, settings: Settings | None = None) -> DemoScope:
    """Delete the demo data and nothing else; return what was deleted.

    Order: each seeder's ``wipe`` (apps in reverse registration order, then
    plugins), then Sane's own rows: group-owned rows (every table on Sane's
    metadata with a restricting ``tenant_id``), demo users' and groups'
    connections and group service keys, the groups (memberships and invites
    go with them) and the users (sessions, posts, themes go with them). Demo
    users are deleted outright, not soft-deleted, so their addresses are free
    for the next seed. Audit rows stay: the audit log is append-only.

    Bulk deletes skip the session's identity map, so this ends with
    ``expunge_all()``: objects loaded before it are detached.
    """
    check_demo_reset_allowed(settings)
    await db.flush()
    await _lock(db)
    scope = await demo_scope(db)
    for namespace, seeder in reversed(list(all_seeders().items())):
        if seeder.wipe is not None:
            logger.info("demo.wipe_seeder namespace=%s", namespace)
            await seeder.wipe(db, scope)
    users, groups = sorted(scope.user_ids), sorted(scope.group_ids)
    await _delete(db, delete(UserActivePersona).where(UserActivePersona.user_id.in_(users)))
    await _delete(db, delete(AdminActingPersona).where(AdminActingPersona.real_user_id.in_(users)))
    await _delete_group_rows(db, groups)
    await _delete(
        db,
        delete(Connection).where(
            or_(
                (Connection.owner_kind == "user") & Connection.owner_id.in_(users),
                (Connection.owner_kind == "group") & Connection.owner_id.in_(groups),
            )
        ),
    )
    await _delete(
        db,
        delete(ServiceKey).where(
            (ServiceKey.owner_kind == "group") & ServiceKey.owner_id.in_(groups)
        ),
    )
    await _delete(db, delete(Tenant).where(Tenant.id.in_(groups)))
    await _delete(db, delete(User).where(User.id.in_(users)))
    await _delete(db, delete(DemoMark).where(DemoMark.target_id.in_([*users, *groups])))
    db.expunge_all()
    await record_audit(db, action="demo.wipe", details={"users": len(users), "groups": len(groups)})
    await db.flush()
    logger.info("demo.wiped users=%d groups=%d", len(users), len(groups))
    return scope


async def _seed_users(db: AsyncSession, seed: int) -> list[User]:
    users = []
    for email, person in zip(
        DEMO_USER_EMAILS, fake_people(seed, len(DEMO_USER_EMAILS)), strict=True
    ):
        # Demo addresses are made up, so their local part is a fine username;
        # a chosen name keeps the one-click demo sign-in free of the
        # "choose a username" step.
        user = await create_user(
            db, email=email, email_verified=True, username=email.partition("@")[0]
        )
        await update_profile(db, user, display_name=person.display_name)
        db.add(DemoMark(kind=DemoMarkKind.USER, target_id=user.id))
        users.append(user)
    return users


async def seed_demo(
    db: AsyncSession, *, seed: int = DEMO_SEED, settings: Settings | None = None
) -> DemoSeedResult:
    """Make the demo data unless it already exists.

    Creates the demo users (the first is the group's admin and the one-click
    sign-in user), the demo group with the others approved as members, a few
    published posts each, then runs every registered seeder in order.
    Returns ``created=False`` and changes nothing when demo data is there.
    """
    check_demo_on(settings)
    await _lock(db)
    if await is_demo_seeded(db):
        return DemoSeedResult(created=False)
    users = await _seed_users(db, seed)
    owner = users[0]
    group = await create_group(db, owner=owner, slug=DEMO_GROUP_SLUG, display_name="Demo group")
    db.add(DemoMark(kind=DemoMarkKind.GROUP, target_id=group.id))
    for member in users[1:]:
        await request_to_join(db, user=member, tenant_id=group.id)
        await approve_join_request(db, tenant_id=group.id, user_id=member.id, approved_by=owner)
    posts = 0
    for number, user in enumerate(users):
        for payload in fake_posts(seed + number, DEMO_POSTS_PER_USER):
            await create_post(db, owner=user, payload=payload)
            posts += 1
    await db.flush()
    context = DemoContext(group=group, users=tuple(users), seed=seed)
    seeders = all_seeders()
    for namespace, seeder in seeders.items():
        logger.info("demo.seed_seeder namespace=%s", namespace)
        await seeder.seed(db, context)
    await record_audit(
        db,
        action="demo.seed",
        tenant_id=group.id,
        details={"users": len(users), "posts": posts, "seeders": sorted(seeders)},
    )
    await db.flush()
    logger.info("demo.seeded users=%d posts=%d seeders=%d", len(users), posts, len(seeders))
    return DemoSeedResult(created=True, users=len(users), posts=posts, seeders=tuple(seeders))


async def reset_demo(
    db: AsyncSession, *, seed: int = DEMO_SEED, settings: Settings | None = None
) -> DemoSeedResult:
    """Wipe the demo data and seed it again, in the caller's transaction."""
    check_demo_reset_allowed(settings)
    await wipe_demo(db, settings=settings)
    return await seed_demo(db, seed=seed, settings=settings)
