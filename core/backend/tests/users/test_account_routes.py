"""GET /auth/me/export and POST /auth/me/delete."""

from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit import AuditEvent
from sane_core.auth.models import Session, User
from sane_core.config import get_settings
from sane_core.connections import crypto
from sane_core.connections.models import Connection
from sane_core.users import UserDataRegistry, register_user_table, reset_user_data_registry
from tests.usernames import username_for
from tests.users.app_tables import Landmark

PASSWORD = "correct-horse-battery-staple"
GITHUB_TOKEN = "ghp_route_secret_1234567890"


@pytest.fixture(autouse=True)
def _setup(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    crypto.reset_cache()
    registry = UserDataRegistry.with_sane_defaults()
    register_user_table(Landmark, owner="testapp", registry=registry)
    reset_user_data_registry(registry)
    yield
    reset_user_data_registry()
    crypto.reset_cache()


async def _sign_up(client: AsyncClient, email: str) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "username": username_for(email), "password": PASSWORD},
    )
    assert response.status_code == 201
    response = await client.post(
        "/api/v1/connections",
        json={
            "name": "github",
            "credentials": {"type": "github-pat", "token": GITHUB_TOKEN},
        },
    )
    assert response.status_code == 201, response.text


async def _user(db: AsyncSession, email: str) -> User:
    return (await db.execute(select(User).where(User.email == email))).scalar_one()


@pytest.fixture
async def other(app, db_session: AsyncSession) -> User:
    """A second person, signed in on their own client, with an app row."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as theirs:
        await _sign_up(theirs, "sam@example.com")
    user = await _user(db_session, "sam@example.com")
    db_session.add(Landmark(user_id=user.id, name="sam's place"))
    await db_session.commit()
    return user


async def _count(db: AsyncSession, model: type, *where: object) -> int:
    return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def test_both_routes_need_a_signed_in_user(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/auth/me/export")).status_code == 401
    response = await client.post("/api/v1/auth/me/delete", json={"confirm": "x@example.com"})
    assert response.status_code == 401


@pytest.mark.asvs("V15.3.1")
async def test_export_downloads_my_data_without_secrets(
    client: AsyncClient, db_session: AsyncSession, other: User
) -> None:
    await _sign_up(client, "pat@example.com")
    me = await _user(db_session, "pat@example.com")
    db_session.add(Landmark(user_id=me.id, name="pat's place"))
    await db_session.commit()

    response = await client.get("/api/v1/auth/me/export")

    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith('attachment; filename="sane-data-')
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["user_id"] == me.id
    assert data["sources"]["sane.account"]["rows"][0]["email"] == "pat@example.com"
    assert data["sources"]["testapp.landmarks"]["rows"][0]["name"] == "pat's place"
    body = response.text
    connection = (
        await db_session.execute(select(Connection).where(Connection.owner_id == me.id))
    ).scalar_one()
    session = (
        await db_session.execute(select(Session).where(Session.user_id == me.id))
    ).scalar_one()
    for secret in (
        me.hashed_password,
        session.token_hash,
        client.cookies["sane_session"],
        connection.encrypted_credentials,
        GITHUB_TOKEN,
    ):
        assert secret not in body
    for theirs in (other.id, other.email, "sam's place"):
        assert theirs not in body

    event = (
        await db_session.execute(select(AuditEvent).where(AuditEvent.action == "user.data.export"))
    ).scalar_one()
    assert (event.actor_id, event.target_id) == (me.id, me.id)
    assert event.details == {"sources": len(data["sources"])}


async def test_delete_needs_the_email_typed_again(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _sign_up(client, "pat@example.com")

    missing = await client.post("/api/v1/auth/me/delete", json={})
    assert missing.status_code == 422
    wrong = await client.post("/api/v1/auth/me/delete", json={"confirm": "sam@example.com"})
    assert wrong.status_code == 422
    assert wrong.json()["error"] == "confirmation_mismatch"
    assert "trace_id" in wrong.json()
    extra = await client.post(
        "/api/v1/auth/me/delete", json={"confirm": "pat@example.com", "force": True}
    )
    assert extra.status_code == 422

    # Nothing changed.
    me = await _user(db_session, "pat@example.com")
    assert not me.is_deleted
    assert (await client.get("/api/v1/auth/me")).status_code == 200


@pytest.mark.asvs("V7.4.2")
async def test_delete_my_data_erases_everything_and_signs_me_out(
    app, client: AsyncClient, db_session: AsyncSession, other: User
) -> None:
    await _sign_up(client, "pat@example.com")
    me = await _user(db_session, "pat@example.com")
    db_session.add(Landmark(user_id=me.id, name="pat's place"))
    await db_session.commit()
    # A second session of mine, on another device.
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as laptop:
        login = await laptop.post(
            "/api/v1/auth/login", json={"email": "pat@example.com", "password": PASSWORD}
        )
        assert login.status_code == 200

        response = await client.post(
            "/api/v1/auth/me/delete", json={"confirm": "  Pat@Example.com "}
        )

        assert response.status_code == 200
        body = response.json()
        assert body["deleted"] is True
        assert body["erased"]["sane.connections"] == 1
        assert body["erased"]["testapp.landmarks"] == 1
        assert "sane.sessions" in body["kept"]
        assert 'sane_session=""' in response.headers["set-cookie"]
        # Every session of mine has ended.
        assert (await laptop.get("/api/v1/auth/me")).status_code == 401
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    login = await client.post(
        "/api/v1/auth/login", json={"email": "pat@example.com", "password": PASSWORD}
    )
    assert login.status_code == 401

    db_session.expire_all()
    me = await _user(db_session, "pat@example.com")
    assert me.is_deleted and me.hashed_password is None
    assert await _count(db_session, Session, Session.user_id == me.id) == 0
    assert await _count(db_session, Connection, Connection.owner_id == me.id) == 0
    assert (
        await _count(db_session, Landmark, Landmark.user_id == me.id, Landmark.deleted_at.is_(None))
        == 0
    )
    actions = set(
        (
            await db_session.execute(select(AuditEvent.action).where(AuditEvent.target_id == me.id))
        ).scalars()
    )
    assert {"user.delete", "user.data.delete"} <= actions

    # The other person is untouched.
    other = await _user(db_session, "sam@example.com")
    assert not other.is_deleted
    assert await _count(db_session, Session, Session.user_id == other.id) == 1
    assert await _count(db_session, Connection, Connection.owner_id == other.id) == 1
    assert (
        await _count(
            db_session, Landmark, Landmark.user_id == other.id, Landmark.deleted_at.is_(None)
        )
        == 1
    )


async def test_both_routes_are_rate_limited(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RATE_LIMIT_ACCOUNT_EXPORT", "1/minute")
    monkeypatch.setenv("RATE_LIMIT_ACCOUNT_DELETE", "1/minute")
    get_settings.cache_clear()
    await _sign_up(client, "pat@example.com")

    assert (await client.get("/api/v1/auth/me/export")).status_code == 200
    limited = await client.get("/api/v1/auth/me/export")
    assert limited.status_code == 429
    assert limited.json()["error"] == "rate_limited"

    wrong = await client.post("/api/v1/auth/me/delete", json={"confirm": "no@example.com"})
    assert wrong.status_code == 422
    limited = await client.post("/api/v1/auth/me/delete", json={"confirm": "pat@example.com"})
    assert limited.status_code == 429
    assert json.loads(limited.text)["error"] == "rate_limited"
