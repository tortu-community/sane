"""Groups: create, invite, accept, roles, removal, active group, role sync."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.access import AccessRegistry, reset_access_registry
from sane_core.auth.models import User
from sane_core.auth.service import create_session, create_user
from sane_core.tenancy import (
    GroupError,
    Invite,
    Membership,
    MembershipStatus,
    Persona,
    Role,
    accept_invite,
    approved_group_ids,
    create_group,
    create_invite,
    list_members,
    list_open_invites,
    remove_member,
    revoke_invite,
    set_active_group,
    set_member_role,
    sync_roles,
)
from sane_core.tenancy.groups import hash_invite_token


@pytest.fixture(autouse=True)
def _fresh_access() -> None:
    reset_access_registry()
    yield
    reset_access_registry()


@pytest.fixture
async def db(db_session: AsyncSession) -> AsyncSession:
    return db_session


async def _user(db: AsyncSession, name: str) -> User:
    return await create_user(db, email=f"{name}@example.com", password="x" * 12)


async def test_create_group_makes_the_owner_admin(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    group = await create_group(db, owner=owner, slug=" Family ", display_name="Family")
    assert group.slug == "family"
    [membership] = await list_members(db, group.id)
    assert (membership.user_id, membership.role_key, membership.status) == (
        owner.id,
        "admin",
        MembershipStatus.APPROVED,
    )
    assert await approved_group_ids(db, owner.id) == [group.id]
    roles = set((await db.execute(select(Role.key))).scalars())
    assert roles == {"admin", "member", "viewer"}


async def test_group_slug_is_unique(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    await create_group(db, owner=owner, slug="family")
    with pytest.raises(GroupError) as err:
        await create_group(db, owner=owner, slug="FAMILY")
    assert err.value.code == "group_slug_taken"


async def test_invite_and_accept(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    group = await create_group(db, owner=owner, slug="family")
    issued = await create_invite(
        db, tenant_id=group.id, email=" Kid@Example.com ", role_key="member", invited_by=owner
    )
    assert issued.invite.email == "kid@example.com"
    assert issued.invite.token_hash == hash_invite_token(issued.raw_token)
    assert issued.raw_token not in issued.invite.token_hash
    assert [i.id for i in await list_open_invites(db, group.id)] == [issued.invite.id]

    kid = await create_user(db, email="KID@example.com", password="x" * 12)
    membership = await accept_invite(db, raw_token=issued.raw_token, user=kid)
    assert (membership.role_key, membership.status, membership.invited_by_id) == (
        "member",
        MembershipStatus.APPROVED,
        owner.id,
    )
    assert issued.invite.accepted_by_id == kid.id
    assert await list_open_invites(db, group.id) == []

    # Used once only.
    with pytest.raises(GroupError) as err:
        await accept_invite(db, raw_token=issued.raw_token, user=kid)
    assert err.value.code == "invite_invalid"


async def test_invite_needs_the_invited_email(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    group = await create_group(db, owner=owner, slug="family")
    issued = await create_invite(
        db, tenant_id=group.id, email="kid@example.com", role_key="member", invited_by=owner
    )
    mallory = await _user(db, "mallory")
    with pytest.raises(GroupError) as err:
        await accept_invite(db, raw_token=issued.raw_token, user=mallory)
    assert err.value.code == "invite_email_mismatch"
    assert issued.invite.accepted_at is None


@pytest.mark.asvs("V6.4.1")
@pytest.mark.parametrize("how", ["unknown", "revoked", "expired"])
async def test_unusable_invites_look_the_same(db: AsyncSession, how: str) -> None:
    owner = await _user(db, "owner")
    group = await create_group(db, owner=owner, slug="family")
    issued = await create_invite(
        db, tenant_id=group.id, email="kid@example.com", role_key="member", invited_by=owner
    )
    token = issued.raw_token
    if how == "unknown":
        token = "not-a-real-token"
    elif how == "revoked":
        await revoke_invite(db, tenant_id=group.id, invite_id=issued.invite.id)
    else:
        issued.invite.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await db.flush()
    kid = await _user(db, "kid")
    with pytest.raises(GroupError) as err:
        await accept_invite(db, raw_token=token, user=kid)
    assert err.value.code == "invite_invalid"


async def test_new_invite_revokes_the_old_one(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    group = await create_group(db, owner=owner, slug="family")
    first = await create_invite(
        db, tenant_id=group.id, email="kid@example.com", role_key="member", invited_by=owner
    )
    second = await create_invite(
        db, tenant_id=group.id, email="kid@example.com", role_key="viewer", invited_by=owner
    )
    assert first.invite.revoked_at is not None
    assert [i.id for i in await list_open_invites(db, group.id)] == [second.invite.id]


async def test_invite_rules(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    group = await create_group(db, owner=owner, slug="family")
    with pytest.raises(GroupError) as err:
        await create_invite(
            db, tenant_id=group.id, email="OWNER@example.com", role_key="member", invited_by=owner
        )
    assert err.value.code == "already_member"
    with pytest.raises(GroupError) as err:
        await create_invite(
            db, tenant_id=group.id, email="kid@example.com", role_key="boss", invited_by=owner
        )
    assert err.value.code == "unknown_role"
    with pytest.raises(GroupError) as err:
        await create_invite(
            db, tenant_id=group.id, email="no-at-sign", role_key="member", invited_by=owner
        )
    assert err.value.code == "invalid_email"


@pytest.mark.isolation
async def test_revoke_invite_from_another_group_is_not_found(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    group = await create_group(db, owner=owner, slug="family")
    other = await create_group(db, owner=owner, slug="work")
    issued = await create_invite(
        db, tenant_id=group.id, email="kid@example.com", role_key="member", invited_by=owner
    )
    with pytest.raises(GroupError) as err:
        await revoke_invite(db, tenant_id=other.id, invite_id=issued.invite.id)
    assert err.value.code == "invite_not_found"
    # Revoking twice is harmless.
    await revoke_invite(db, tenant_id=group.id, invite_id=issued.invite.id)
    when = issued.invite.revoked_at
    await revoke_invite(db, tenant_id=group.id, invite_id=issued.invite.id)
    assert issued.invite.revoked_at == when


async def test_rejoining_reuses_the_membership(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    kid = await _user(db, "kid")
    group = await create_group(db, owner=owner, slug="family")
    first = await create_invite(
        db, tenant_id=group.id, email=kid.email, role_key="member", invited_by=owner
    )
    membership = await accept_invite(db, raw_token=first.raw_token, user=kid)
    await remove_member(db, tenant_id=group.id, user_id=kid.id)
    assert membership.status == MembershipStatus.REMOVED
    assert [m.user_id for m in await list_members(db, group.id)] == [owner.id]

    again = await create_invite(
        db, tenant_id=group.id, email=kid.email, role_key="viewer", invited_by=owner
    )
    rejoined = await accept_invite(db, raw_token=again.raw_token, user=kid)
    assert rejoined.id == membership.id
    assert (rejoined.status, rejoined.role_key) == (MembershipStatus.APPROVED, "viewer")


async def test_accepting_as_a_member_keeps_the_role(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    kid = await _user(db, "kid")
    group = await create_group(db, owner=owner, slug="family")
    issued = await create_invite(
        db, tenant_id=group.id, email=kid.email, role_key="admin", invited_by=owner
    )
    db.add(
        Membership(
            user_id=kid.id, tenant_id=group.id, role_key="viewer", status=MembershipStatus.APPROVED
        )
    )
    await db.flush()
    membership = await accept_invite(db, raw_token=issued.raw_token, user=kid)
    assert membership.role_key == "viewer"


async def test_last_admin_is_kept(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    kid = await _user(db, "kid")
    group = await create_group(db, owner=owner, slug="family")
    with pytest.raises(GroupError) as err:
        await set_member_role(db, tenant_id=group.id, user_id=owner.id, role_key="member")
    assert err.value.code == "last_admin"
    with pytest.raises(GroupError) as err:
        await remove_member(db, tenant_id=group.id, user_id=owner.id)
    assert err.value.code == "last_admin"

    db.add(
        Membership(
            user_id=kid.id, tenant_id=group.id, role_key="member", status=MembershipStatus.APPROVED
        )
    )
    await db.flush()
    await set_member_role(db, tenant_id=group.id, user_id=kid.id, role_key="admin")
    await set_member_role(db, tenant_id=group.id, user_id=owner.id, role_key="member")
    # Setting the same role again is a no-op, even for the last admin.
    await set_member_role(db, tenant_id=group.id, user_id=kid.id, role_key="admin")


@pytest.mark.isolation
async def test_role_and_removal_need_a_member(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    stranger = await _user(db, "stranger")
    group = await create_group(db, owner=owner, slug="family")
    for action in (
        set_member_role(db, tenant_id=group.id, user_id=stranger.id, role_key="member"),
        remove_member(db, tenant_id=group.id, user_id=stranger.id),
    ):
        with pytest.raises(GroupError) as err:
            await action
        assert err.value.code == "not_a_member"
    with pytest.raises(GroupError) as err:
        await set_member_role(db, tenant_id=group.id, user_id=owner.id, role_key="boss")
    assert err.value.code == "unknown_role"


@pytest.mark.isolation
async def test_active_group(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    stranger = await _user(db, "stranger")
    group = await create_group(db, owner=owner, slug="family")
    db_session, _ = await create_session(db, user=stranger)
    with pytest.raises(GroupError) as err:
        await set_active_group(db, db_session=db_session, user=stranger, tenant_id=group.id)
    assert err.value.code == "not_a_member"

    stranger.is_sane_admin = True  # a super admin may pick any group
    await set_active_group(db, db_session=db_session, user=stranger, tenant_id=group.id)
    assert db_session.active_tenant_id == group.id
    await set_active_group(db, db_session=db_session, user=stranger, tenant_id=None)
    assert db_session.active_tenant_id is None


async def test_sync_roles_adds_and_relabels(db: AsyncSession) -> None:
    await sync_roles(db)
    registry = AccessRegistry.with_sane_defaults()
    registry.add_permission("bugout.landmarks.edit", owner="bugout")
    registry.add_role("bugout.responder", owner="bugout", permissions=["bugout.landmarks.edit"])
    member = (await db.execute(select(Role).where(Role.key == "member"))).scalar_one()
    member.label_key = "stale"
    await db.flush()
    await sync_roles(db, registry)
    rows = {r.key: r for r in (await db.execute(select(Role))).scalars()}
    assert rows["bugout.responder"].owner == "bugout"
    assert rows["member"].label_key == "sane.role.member"


async def test_rows_must_point_at_a_real_group(db: AsyncSession) -> None:
    db.add(Persona(persona_id="p", tenant_id="no-such-group", display_name="p", provenance="x"))
    with pytest.raises(IntegrityError):
        await db.flush()


async def test_a_group_with_rows_cannot_be_deleted(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    group = await create_group(db, owner=owner, slug="family")
    db.add(Persona(persona_id="p", tenant_id=group.id, display_name="p", provenance="x"))
    await db.flush()
    with pytest.raises(IntegrityError):
        await db.execute(text("DELETE FROM sane.tenants WHERE id = :id"), {"id": group.id})


async def test_invite_rows_hold_no_raw_token(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    group = await create_group(db, owner=owner, slug="family")
    issued = await create_invite(
        db, tenant_id=group.id, email="kid@example.com", role_key="member", invited_by=owner
    )
    stored = (await db.execute(select(Invite))).scalar_one()
    assert issued.raw_token not in {stored.token_hash, stored.email, stored.id}


async def test_only_admins_invite_admins(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    kid = await _user(db, "kid")
    root = await _user(db, "root")
    root.is_sane_admin = True
    group = await create_group(db, owner=owner, slug="family")
    db.add(
        Membership(
            user_id=kid.id, tenant_id=group.id, role_key="member", status=MembershipStatus.APPROVED
        )
    )
    await db.flush()
    with pytest.raises(GroupError) as err:
        await create_invite(
            db, tenant_id=group.id, email="x@example.com", role_key="admin", invited_by=kid
        )
    assert err.value.code == "admin_required"
    await create_invite(
        db, tenant_id=group.id, email="x@example.com", role_key="member", invited_by=kid
    )
    await create_invite(
        db, tenant_id=group.id, email="y@example.com", role_key="admin", invited_by=owner
    )
    await create_invite(
        db, tenant_id=group.id, email="z@example.com", role_key="admin", invited_by=root
    )


async def test_only_admins_make_admins(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    kid = await _user(db, "kid")
    root = await _user(db, "root")
    root.is_sane_admin = True
    group = await create_group(db, owner=owner, slug="family")
    db.add(
        Membership(
            user_id=kid.id, tenant_id=group.id, role_key="member", status=MembershipStatus.APPROVED
        )
    )
    await db.flush()
    with pytest.raises(GroupError) as err:
        await set_member_role(
            db, tenant_id=group.id, user_id=kid.id, role_key="admin", changed_by=kid
        )
    assert err.value.code == "admin_required"
    assert err.value.status == 403
    await set_member_role(db, tenant_id=group.id, user_id=kid.id, role_key="admin", changed_by=root)
    await set_member_role(
        db, tenant_id=group.id, user_id=kid.id, role_key="member", changed_by=owner
    )
    await set_member_role(
        db, tenant_id=group.id, user_id=kid.id, role_key="admin", changed_by=owner
    )


async def test_group_errors_carry_their_http_status(db: AsyncSession) -> None:
    owner = await _user(db, "owner")
    with pytest.raises(GroupError) as err:
        await create_group(db, owner=owner, slug="Not OK")
    assert (err.value.slug, err.value.status) == ("invalid_slug", 422)
    assert GroupError("something_new", "x").status == 400


async def test_member_and_request_lists_by_email_still_answer_emails(db: AsyncSession) -> None:
    """The older email-only lists answer as before, beside the ones with names."""
    from sane_core.tenancy import groups as svc  # noqa: PLC0415

    owner = await _user(db, "owner")
    asker = await _user(db, "asker")
    asker.username = "asks-a-lot"
    group = await create_group(db, owner=owner, slug="home")
    await svc.request_to_join(db, user=asker, tenant_id=group.id)

    # Every membership but removed ones, the pending request included.
    assert [email for _m, email in await svc.list_members_with_email(db, group.id)] == [
        "owner@example.com",
        "asker@example.com",
    ]
    assert [email for _m, email in await svc.list_join_requests(db, group.id)] == [
        "asker@example.com"
    ]
    [(_m, person)] = await svc.list_join_requests_with_people(db, group.id)
    assert (person.email, person.username, person.label) == (
        "asker@example.com",
        "asks-a-lot",
        "asks-a-lot",
    )
