"""Soft-deleted users keep their rows but can't sign in or be invited."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.access import reset_access_registry
from sane_core.auth.models import ExternalIdentity, Session, User
from sane_core.auth.service import (
    AccountDeletedError,
    create_session,
    create_user,
    get_or_create_user_by_verified_email,
    get_session_by_token,
)
from sane_core.tenancy import GroupError, Membership, create_group, create_invite
from sane_core.users import soft_delete_user
from tests.usernames import username_for

EMAIL = "gone@example.com"
PASSWORD = "correct-horse-battery-staple"


@pytest.fixture(autouse=True)
def _fresh_access() -> None:
    reset_access_registry()
    yield
    reset_access_registry()


@pytest.fixture
async def db(db_session: AsyncSession) -> AsyncSession:
    return db_session


async def _count(db: AsyncSession, model: type, *where: object) -> int:
    return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


@pytest.mark.asvs("V7.4.2")
async def test_soft_delete_ends_sessions_revokes_invites_and_keeps_rows(
    db: AsyncSession,
) -> None:
    owner = await create_user(db, email="owner@example.com", password=PASSWORD)
    user = await create_user(db, email=EMAIL, password=PASSWORD)
    group = await create_group(db, owner=owner, slug="family")
    other = await create_group(db, owner=owner, slug="work")
    db.add(Membership(user_id=user.id, tenant_id=group.id, role_key="member", status="approved"))
    issued = await create_invite(
        db, tenant_id=other.id, email=EMAIL, role_key="member", invited_by=owner
    )
    await create_session(db, user=user)
    await create_session(db, user=user)
    await create_session(db, user=owner)

    await soft_delete_user(db, user)

    assert user.deleted_at is not None and user.is_deleted
    assert user.sessions == []
    assert await _count(db, Session, Session.user_id == user.id) == 0
    assert await _count(db, Session, Session.user_id == owner.id) == 1
    assert issued.invite.revoked_at is not None
    # The user and what points at them are kept.
    assert await _count(db, User, User.id == user.id) == 1
    assert await _count(db, Membership, Membership.user_id == user.id) == 1

    first = user.deleted_at
    await soft_delete_user(db, user)  # again: nothing changes
    assert user.deleted_at == first


@pytest.mark.asvs("V7.4.2")
async def test_no_sign_in_path_opens_a_session(db: AsyncSession) -> None:
    user = await create_user(db, email=EMAIL, password=None, email_verified=True)
    db.add(ExternalIdentity(user_id=user.id, provider="google", subject="g-1", email_at_link=EMAIL))
    await db.flush()
    await soft_delete_user(db, user)

    with pytest.raises(AccountDeletedError) as err:
        await create_session(db, user=user)
    assert (err.value.slug, err.value.status) == ("account_deleted", 403)
    with pytest.raises(AccountDeletedError):  # OAuth: known identity
        await get_or_create_user_by_verified_email(
            db, email=EMAIL, provider="google", subject="g-1"
        )
    with pytest.raises(AccountDeletedError):  # OAuth or magic link: email match
        await get_or_create_user_by_verified_email(db, email=EMAIL)


@pytest.mark.asvs("V7.4.2")
async def test_a_leftover_session_no_longer_authenticates(db: AsyncSession) -> None:
    user = await create_user(db, email=EMAIL, password=PASSWORD)
    _session, raw = await create_session(db, user=user)
    assert await get_session_by_token(db, raw) is not None
    user.deleted_at = func.now()  # deleted without going through the service
    await db.flush()
    await db.refresh(user)
    assert await get_session_by_token(db, raw) is None


async def test_a_deleted_user_cannot_be_invited(db: AsyncSession) -> None:
    owner = await create_user(db, email="owner@example.com", password=PASSWORD)
    user = await create_user(db, email=EMAIL, password=PASSWORD)
    group = await create_group(db, owner=owner, slug="family")
    await soft_delete_user(db, user)
    with pytest.raises(GroupError) as err:
        await create_invite(
            db, tenant_id=group.id, email=" Gone@Example.com", role_key="member", invited_by=owner
        )
    assert (err.value.code, err.value.status) == ("account_deleted", 409)


async def test_routes_refuse_a_deleted_user(client: AsyncClient, db_session: AsyncSession) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "username": username_for(EMAIL), "password": PASSWORD},
    )
    assert response.status_code == 201
    user = (await db_session.execute(select(User).where(User.email == EMAIL))).scalar_one()
    await soft_delete_user(db_session, user)
    await db_session.commit()

    assert (await client.get("/api/v1/auth/me")).status_code == 401
    login = await client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert login.status_code == 401
    assert login.json()["detail"] == "Invalid credentials"  # same answer as a wrong password
    again = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "username": username_for(EMAIL), "password": PASSWORD},
    )
    assert again.status_code == 409  # the email stays taken
