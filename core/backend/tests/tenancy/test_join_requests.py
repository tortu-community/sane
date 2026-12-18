"""Join requests: a signed-in user asks to join a group, a group admin decides."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit.models import AuditEvent
from sane_core.auth.models import User
from sane_core.tenancy.models import Membership
from tests.usernames import username_for

pytestmark = pytest.mark.asvs("V2.3.1")

PASSWORD = "correct-horse-battery-staple"
API = "/api/v1/groups"

SignUp = Callable[[str], Awaitable[AsyncClient]]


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


async def _me(client: AsyncClient) -> str:
    return (await client.get("/api/v1/auth/me")).json()["id"]


async def _setup(sign_up: SignUp) -> tuple[AsyncClient, AsyncClient, str, str]:
    """Ada owns group ``home``; Bob asks to join. Returns (ada, bob, gid, bob_id)."""
    ada = await sign_up("ada@example.com")
    resp = await ada.post(API, json={"slug": "home", "display_name": "Our home"})
    gid = resp.json()["id"]
    bob = await sign_up("bob@example.com")
    resp = await bob.post(f"{API}/join-requests", json={"slug": "HOME"})
    assert resp.status_code == 201, resp.text
    assert resp.json() == {
        "group_id": gid,
        "slug": "home",
        "display_name": "Our home",
        "status": "pending",
    }
    return ada, bob, gid, await _me(bob)


async def _actions(db: AsyncSession) -> list[tuple[str, str | None, str | None]]:
    rows = await db.execute(select(AuditEvent).order_by(AuditEvent.occurred_at))
    return [(e.action, e.target_id, (e.details or {}).get("role")) for e in rows.scalars()]


async def test_needs_sign_in(client: AsyncClient) -> None:
    assert (await client.post(f"{API}/join-requests", json={"slug": "home"})).status_code == 401


async def test_unknown_group(sign_up: SignUp) -> None:
    bob = await sign_up("bob@example.com")
    resp = await bob.post(f"{API}/join-requests", json={"slug": "nowhere"})
    assert resp.status_code == 404
    assert resp.json()["error"] == "group_not_found"


async def test_request_then_approve(sign_up: SignUp, db_session: AsyncSession) -> None:
    ada, bob, gid, bob_id = await _setup(sign_up)

    # Pending: not a member yet, so no access and the group isn't in Bob's list.
    assert (await bob.get(f"{API}/{gid}")).status_code == 404
    assert (await bob.get(API)).json()["groups"] == []
    assert (await bob.put(f"{API}/active", json={"group_id": gid})).status_code == 404

    # Asking again changes nothing.
    again = await bob.post(f"{API}/join-requests", json={"slug": "home"})
    assert again.status_code == 201
    assert again.json()["status"] == "pending"

    pending = (await ada.get(f"{API}/{gid}/join-requests")).json()
    assert [(p["user_id"], p["email"]) for p in pending] == [(bob_id, "bob@example.com")]

    resp = await ada.post(f"{API}/{gid}/join-requests/{bob_id}/approve")
    assert resp.status_code == 200, resp.text
    assert resp.json()["role"] == "member"
    assert resp.json()["status"] == "approved"

    assert (await ada.get(f"{API}/{gid}/join-requests")).json() == []
    assert [g["id"] for g in (await bob.get(API)).json()["groups"]] == [gid]
    resp = await bob.post(f"{API}/join-requests", json={"slug": "home"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "already_member"

    assert await _actions(db_session) == [
        ("membership.request", bob_id, None),
        ("membership.approve", bob_id, "member"),
    ]


async def test_approve_with_a_role(sign_up: SignUp) -> None:
    ada, _bob, gid, bob_id = await _setup(sign_up)
    resp = await ada.post(f"{API}/{gid}/join-requests/{bob_id}/approve", json={"role": "viewer"})
    assert resp.json()["role"] == "viewer"


async def test_approve_unknown_role(sign_up: SignUp) -> None:
    ada, _bob, gid, bob_id = await _setup(sign_up)
    resp = await ada.post(f"{API}/{gid}/join-requests/{bob_id}/approve", json={"role": "boss"})
    assert resp.status_code == 422
    assert resp.json()["error"] == "unknown_role"


async def test_decline_then_ask_again(sign_up: SignUp, db_session: AsyncSession) -> None:
    ada, bob, gid, bob_id = await _setup(sign_up)
    resp = await ada.post(f"{API}/{gid}/join-requests/{bob_id}/decline")
    assert resp.status_code == 204
    assert (await ada.get(f"{API}/{gid}/join-requests")).json() == []
    members = (await ada.get(f"{API}/{gid}/members")).json()
    assert [m["email"] for m in members] == ["ada@example.com"]

    # Nothing left to decide.
    for verb in ("approve", "decline"):
        resp = await ada.post(f"{API}/{gid}/join-requests/{bob_id}/{verb}")
        assert resp.status_code == 404
        assert resp.json()["error"] == "join_request_not_found"

    # Bob may ask again; the same row goes back to pending.
    resp = await bob.post(f"{API}/join-requests", json={"slug": "home"})
    assert resp.json()["status"] == "pending"
    rows = await db_session.execute(select(Membership).where(Membership.user_id == bob_id))
    assert [m.status for m in rows.scalars()] == ["pending"]
    assert [a for a, _t, _r in await _actions(db_session)] == [
        "membership.request",
        "membership.decline",
        "membership.request",
    ]


@pytest.mark.isolation
async def test_only_members_managers_decide(sign_up: SignUp) -> None:
    ada, bob, gid, bob_id = await _setup(sign_up)
    # Bob (pending) can't see the requests or approve himself.
    assert (await bob.get(f"{API}/{gid}/join-requests")).status_code == 404
    assert (await bob.post(f"{API}/{gid}/join-requests/{bob_id}/approve")).status_code == 404

    # A plain member can't either.
    cy = await sign_up("cy@example.com")
    await cy.post(f"{API}/join-requests", json={"slug": "home"})
    cy_id = await _me(cy)
    await ada.post(f"{API}/{gid}/join-requests/{cy_id}/approve")
    resp = await cy.get(f"{API}/{gid}/join-requests")
    assert resp.status_code == 403
    resp = await cy.post(f"{API}/{gid}/join-requests/{bob_id}/decline")
    assert resp.status_code == 403
    assert resp.json()["error"] == "not_allowed"


async def test_an_admin_may_let_someone_in_as_admin(sign_up: SignUp) -> None:
    ada, _bob, gid, bob_id = await _setup(sign_up)
    resp = await ada.post(f"{API}/{gid}/join-requests/{bob_id}/approve", json={"role": "admin"})
    assert resp.status_code == 200
    assert resp.json()["role"] == "admin"


async def test_a_deleted_requester_cannot_be_let_in(
    sign_up: SignUp, db_session: AsyncSession
) -> None:
    ada, _bob, gid, bob_id = await _setup(sign_up)
    await db_session.execute(
        update(User).where(User.id == bob_id).values(deleted_at=User.created_at)
    )
    await db_session.commit()
    resp = await ada.post(f"{API}/{gid}/join-requests/{bob_id}/approve")
    assert resp.status_code == 409
    assert resp.json()["error"] == "account_deleted"


async def test_a_removed_member_may_ask_again(sign_up: SignUp) -> None:
    ada, bob, gid, bob_id = await _setup(sign_up)
    await ada.post(f"{API}/{gid}/join-requests/{bob_id}/approve")
    assert (await bob.delete(f"{API}/{gid}/members/{bob_id}")).status_code == 204  # Bob leaves
    resp = await bob.post(f"{API}/join-requests", json={"slug": "home"})
    assert resp.json()["status"] == "pending"
    pending = (await ada.get(f"{API}/{gid}/join-requests")).json()
    assert [p["user_id"] for p in pending] == [bob_id]
