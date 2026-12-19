"""Delegated-token unit + router tests."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.auth.service import create_user
from sane_core.config import get_settings
from sane_core.connections import crypto, service, tokens
from sane_core.connections.models import Connection
from sane_core.connections.schemas import ConnectionCreate, ConnectionUpdate, GithubPatCredential
from sane_core.registry.models import AppType, RegisteredApp


@pytest.fixture(autouse=True)
def _master_key(monkeypatch: pytest.MonkeyPatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", key)
    get_settings.cache_clear()
    crypto.reset_cache()
    yield
    crypto.reset_cache()


async def _make_connection(
    db_session: AsyncSession, *, scope: str = "*"
) -> tuple[Connection, object]:
    """Create a fresh User + Connection pair. Returns (connection, user)."""
    user = await create_user(db_session, email="owner@example.com", password="password123!")
    await db_session.commit()
    payload = ConnectionCreate(
        name="gh",
        scope=scope,
        credentials=GithubPatCredential(token="ghp_token_abcdef123456"),
    )
    connection = await service.create_connection(db_session, owner=user, payload=payload)
    await db_session.commit()
    return connection, user


# ---------------------------------------------------------------------------
# Token generation + hashing
# ---------------------------------------------------------------------------


def test_generate_token_is_64_hex_chars() -> None:
    token = tokens.generate_token()
    assert len(token) == 64
    assert all(c in "0123456789abcdef" for c in token)


def test_generate_token_is_unique() -> None:
    all_tokens = {tokens.generate_token() for _ in range(100)}
    assert len(all_tokens) == 100


def test_hash_token_matches_sha256() -> None:
    raw = "abc123"
    assert tokens.hash_token(raw) == hashlib.sha256(raw.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Scope enforcement
# ---------------------------------------------------------------------------


def test_scope_wildcard_allows_any_app() -> None:
    assert tokens._scope_allows_app("*", "app-1") is True
    assert tokens._scope_allows_app("*", None) is True


def test_scope_empty_rejects_everything() -> None:
    assert tokens._scope_allows_app("", "app-1") is False
    assert tokens._scope_allows_app("", None) is False


def test_scope_allowlist_matches_app_id() -> None:
    assert tokens._scope_allows_app("app-1,app-2", "app-1") is True
    assert tokens._scope_allows_app("app-1,app-2", "app-2") is True


def test_scope_allowlist_rejects_unlisted_app() -> None:
    assert tokens._scope_allows_app("app-1,app-2", "app-3") is False


def test_scope_allowlist_rejects_local_caller() -> None:
    """Scope that names specific apps should NOT accept a None requesting_app."""
    assert tokens._scope_allows_app("app-1", None) is False


# ---------------------------------------------------------------------------
# create_delegated_token / resolve_token
# ---------------------------------------------------------------------------


async def test_create_token_succeeds_with_matching_scope(
    db_session: AsyncSession,
) -> None:
    connection, _user = await _make_connection(db_session, scope="app-1")
    row, raw = await tokens.create_delegated_token(
        db_session,
        connection=connection,
        requesting_app_id="app-1",
        expire_hours=1,
    )
    await db_session.commit()
    assert len(raw) == 64
    assert row.token_hash == tokens.hash_token(raw)
    assert row.requesting_app_id == "app-1"
    assert row.used_at is None
    # Expiry ≈ now + 1h
    delta = row.expires_at - datetime.now(UTC)
    assert timedelta(minutes=55) < delta < timedelta(minutes=65)


async def test_create_token_rejects_out_of_scope_app(
    db_session: AsyncSession,
) -> None:
    connection, _user = await _make_connection(db_session, scope="app-1")
    with pytest.raises(PermissionError):
        await tokens.create_delegated_token(
            db_session,
            connection=connection,
            requesting_app_id="app-2",
        )


async def test_resolve_valid_token_stamps_used_at(
    db_session: AsyncSession,
) -> None:
    connection, _user = await _make_connection(db_session)
    row, raw = await tokens.create_delegated_token(
        db_session, connection=connection, requesting_app_id=None
    )
    await db_session.commit()

    resolved = await tokens.resolve_token(db_session, raw)
    await db_session.commit()
    assert resolved is not None
    assert resolved.id == row.id
    assert resolved.used_at is not None


async def test_resolve_unknown_token_returns_none(db_session: AsyncSession) -> None:
    assert await tokens.resolve_token(db_session, "does-not-exist") is None


async def test_resolve_expired_token_returns_none(
    db_session: AsyncSession,
) -> None:
    connection, _user = await _make_connection(db_session)
    row, raw = await tokens.create_delegated_token(
        db_session, connection=connection, requesting_app_id=None
    )
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()

    assert await tokens.resolve_token(db_session, raw) is None


async def test_revoke_tokens_for_connection_removes_all(
    db_session: AsyncSession,
) -> None:
    connection, _user = await _make_connection(db_session)
    await tokens.create_delegated_token(db_session, connection=connection, requesting_app_id=None)
    await tokens.create_delegated_token(db_session, connection=connection, requesting_app_id=None)
    await db_session.commit()

    count = await tokens.revoke_tokens_for_connection(db_session, connection_id=connection.id)
    await db_session.commit()
    assert count == 2

    stmt = select(tokens.DelegatedToken).where(tokens.DelegatedToken.connection_id == connection.id)
    result = await db_session.execute(stmt)
    assert result.scalars().all() == []


async def test_revoke_when_none_exist_returns_zero(db_session: AsyncSession) -> None:
    count = await tokens.revoke_tokens_for_connection(
        db_session, connection_id="00000000-0000-0000-0000-000000000000"
    )
    assert count == 0


async def test_rotating_credentials_revokes_existing_tokens(
    db_session: AsyncSession,
) -> None:
    """Updating credentials should invalidate any outstanding delegated tokens."""
    connection, user = await _make_connection(db_session)
    await tokens.create_delegated_token(db_session, connection=connection, requesting_app_id=None)
    await db_session.commit()

    # Rotate the credentials — pass the user from the helper, not via lazy
    # attribute access that triggers a DB query outside a greenlet frame.
    new_payload = ConnectionUpdate(credentials=GithubPatCredential(token="ghp_rotated_12345"))
    await service.update_connection(
        db_session, owner=user, connection=connection, payload=new_payload
    )
    await db_session.commit()

    stmt = select(tokens.DelegatedToken).where(tokens.DelegatedToken.connection_id == connection.id)
    result = await db_session.execute(stmt)
    assert result.scalars().all() == []


async def test_delegated_token_repr_does_not_include_secret(
    db_session: AsyncSession,
) -> None:
    connection, _user = await _make_connection(db_session)
    row, raw = await tokens.create_delegated_token(
        db_session, connection=connection, requesting_app_id=None
    )
    text = repr(row)
    assert raw not in text
    assert row.token_hash not in text


def test_delegated_token_is_expired_handles_tz_naive_expires_at() -> None:
    """A tz-naive expires_at (set in Python, not read back) is read as UTC."""
    token = tokens.DelegatedToken(
        connection_id="x",
        token_hash="x",
        expires_at=datetime(2020, 1, 1),  # tz-naive
    )
    assert token.is_expired() is True


# ---------------------------------------------------------------------------
# Router — POST /api/v1/connections/{id}/delegate
# ---------------------------------------------------------------------------


async def _register(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "user@example.com",
            "username": "user",
            "password": "correct-horse-battery-staple",
        },
    )
    assert response.status_code == 201


async def _create_connection_via_api(client: AsyncClient, scope: str = "*") -> str:
    response = await client.post(
        "/api/v1/connections",
        json={
            "name": "gh",
            "scope": scope,
            "credentials": {"type": "github-pat", "token": "ghp_router_test_12345"},
        },
    )
    assert response.status_code == 201
    return response.json()["id"]


async def test_delegate_returns_token_without_credentials(
    client: AsyncClient,
) -> None:
    await _register(client)
    cid = await _create_connection_via_api(client)
    response = await client.post(
        f"/api/v1/connections/{cid}/delegate",
        json={"requesting_app_id": None},
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["token"]) == 64
    assert body["provider_type"] == "github-pat"
    assert "credentials" not in body
    assert "ghp_router_test_12345" not in response.text
    assert "expires_at" in body


async def test_delegate_respects_scope(client: AsyncClient) -> None:
    await _register(client)
    cid = await _create_connection_via_api(client, scope="app-1")
    response = await client.post(
        f"/api/v1/connections/{cid}/delegate",
        json={"requesting_app_id": "app-2"},
    )
    assert response.status_code == 403


async def test_delegate_unknown_connection_returns_404(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/connections/00000000-0000-0000-0000-000000000000/delegate",
        json={"requesting_app_id": None},
    )
    assert response.status_code == 404


async def test_delegate_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/connections/some-id/delegate",
        json={"requesting_app_id": None},
    )
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# H3 regression: the app id is checked, and removing an app revokes its tokens
# ---------------------------------------------------------------------------


async def test_delegate_refuses_app_id_that_is_not_a_registered_app(
    client: AsyncClient,
) -> None:
    await _register(client)
    cid = await _create_connection_via_api(client, scope="made-up-app")
    response = await client.post(
        f"/api/v1/connections/{cid}/delegate",
        json={"requesting_app_id": "made-up-app"},
    )
    assert response.status_code == 403
    assert "registered apps" in response.json()["detail"]


async def test_delegate_refuses_another_users_app(db_session: AsyncSession) -> None:
    from fastapi import HTTPException  # noqa: PLC0415

    from sane_core.connections.router import delegate  # noqa: PLC0415
    from sane_core.connections.schemas import DelegateRequest  # noqa: PLC0415

    connection, owner = await _make_connection(db_session)
    other = await create_user(db_session, email="b@example.com", password="password123!")
    app = RegisteredApp(
        owner_id=other.id,
        manifest_id="others-app",
        name="Other",
        base_url="https://other.example.com",
        app_type=AppType.SANE_APP,
        manifest={},
    )
    db_session.add(app)
    await db_session.flush()
    connection.scope = app.id

    with pytest.raises(HTTPException) as info:
        await delegate(connection.id, DelegateRequest(requesting_app_id=app.id), owner, db_session)
    assert info.value.status_code == 403


async def test_removing_an_app_revokes_its_tokens(db_session: AsyncSession) -> None:
    from sane_core.registry.service import remove_app  # noqa: PLC0415

    connection, owner = await _make_connection(db_session)
    app = RegisteredApp(
        owner_id=owner.id,
        manifest_id="mine",
        name="Mine",
        base_url="https://mine.example.com",
        app_type=AppType.SANE_APP,
        manifest={},
    )
    db_session.add(app)
    await db_session.flush()
    connection.scope = app.id
    _row, raw = await tokens.create_delegated_token(
        db_session, connection=connection, requesting_app_id=app.id
    )
    assert await tokens.resolve_token(db_session, raw) is not None

    await remove_app(db_session, owner=owner, app=app)
    assert await tokens.resolve_token(db_session, raw) is None
