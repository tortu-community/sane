"""Fixtures for the admin API: signed-in clients, a super admin, two groups."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.access import AccessRegistry, reset_access_registry
from sane_core.auth.models import User
from tests.usernames import username_for

PASSWORD = "correct-horse-battery-staple"
GROUPS = "/api/v1/groups"
ADMIN = "/api/v1/admin"

SignUp = Callable[[str], Awaitable[AsyncClient]]


@pytest.fixture(autouse=True)
def _registry() -> AsyncGenerator[None, None]:
    """Sane's roles plus one app permission no Sane role carries."""
    registry = AccessRegistry.with_sane_defaults()
    registry.add_permission("helm.sync", owner="helm")
    reset_access_registry(registry)
    yield
    reset_access_registry()


@pytest.fixture
async def sign_up(app) -> AsyncGenerator[SignUp, None]:
    """``await sign_up(email)`` -> a client signed in as a new user."""
    clients: list[AsyncClient] = []

    async def _sign_up(email: str) -> AsyncClient:
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        clients.append(client)
        resp = await client.post(
            "/api/v1/auth/register",
            json={"email": email, "username": username_for(email), "password": PASSWORD},
        )
        assert resp.status_code == 201, resp.text
        return client

    yield _sign_up
    for client in clients:
        await client.aclose()


async def user_id(client: AsyncClient) -> str:
    return (await client.get("/api/v1/auth/me")).json()["id"]


async def make_sane_admin(db: AsyncSession, client: AsyncClient) -> str:
    uid = await user_id(client)
    await db.execute(update(User).where(User.id == uid).values(is_sane_admin=True))
    await db.commit()
    return uid


async def create_group(client: AsyncClient, slug: str) -> str:
    resp = await client.post(GROUPS, json={"slug": slug})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def add_member(owner: AsyncClient, member: AsyncClient, gid: str, slug: str) -> str:
    """``member`` asks to join and ``owner`` approves; returns the member's id."""
    assert (await member.post(f"{GROUPS}/join-requests", json={"slug": slug})).status_code == 201
    mid = await user_id(member)
    resp = await owner.post(f"{GROUPS}/{gid}/join-requests/{mid}/approve")
    assert resp.status_code == 200, resp.text
    return mid


@dataclass
class World:
    """Root (super admin, in no group); Ada admins ``home``, Bob is a member
    there; Cy admins ``away``; Dee is signed in and in no group."""

    root: AsyncClient
    ada: AsyncClient
    bob: AsyncClient
    cy: AsyncClient
    dee: AsyncClient
    home: str
    away: str
    root_id: str
    ada_id: str
    bob_id: str
    cy_id: str
    dee_id: str


@pytest.fixture
async def world(sign_up: SignUp, db_session: AsyncSession) -> World:
    root = await sign_up("root@example.com")
    ada = await sign_up("ada@example.com")
    bob = await sign_up("bob@example.com")
    cy = await sign_up("cy@example.com")
    dee = await sign_up("dee@example.com")
    home = await create_group(ada, "home")
    away = await create_group(cy, "away")
    bob_id = await add_member(ada, bob, home, "home")
    return World(
        root=root,
        ada=ada,
        bob=bob,
        cy=cy,
        dee=dee,
        home=home,
        away=away,
        root_id=await make_sane_admin(db_session, root),
        ada_id=await user_id(ada),
        bob_id=bob_id,
        cy_id=await user_id(cy),
        dee_id=await user_id(dee),
    )
