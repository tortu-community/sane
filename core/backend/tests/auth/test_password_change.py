# SPDX-License-Identifier: Apache-2.0
"""POST /auth/me/password: change your password with the current one."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit import AuditEvent
from sane_core.auth.models import Session, User
from sane_core.auth.service import create_session, create_user
from sane_core.config import get_settings
from tests.usernames import username_for

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"
CHANGE = "/api/v1/auth/me/password"
EMAIL = "pat@example.com"
OLD = "correct-horse-battery-staple"
NEW = "a-brand-new-passphrase-42"


async def _sign_up(client: AsyncClient) -> None:
    response = await client.post(
        REGISTER, json={"email": EMAIL, "username": username_for(EMAIL), "password": OLD}
    )
    assert response.status_code == 201, response.text


async def _user(db: AsyncSession) -> User:
    return (await db.execute(select(User).where(User.email == EMAIL))).scalar_one()


async def _audit(db: AsyncSession, action: str) -> list[AuditEvent]:
    rows = await db.execute(select(AuditEvent).where(AuditEvent.action == action))
    return list(rows.scalars())


@pytest.mark.asvs("V6.2.2", "V6.2.3")
async def test_change_password_then_sign_in_with_the_new_one(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _sign_up(client)

    response = await client.post(CHANGE, json={"current_password": OLD, "new_password": NEW})

    assert response.status_code == 200, response.text
    assert response.json() == {"other_sessions_ended": 0}
    # The session that made the change stays signed in.
    assert (await client.get(ME)).status_code == 200
    user = await _user(db_session)
    assert user.hashed_password.startswith("$argon2id$")
    old = await client.post(LOGIN, json={"email": EMAIL, "password": OLD})
    assert old.status_code == 401
    new = await client.post(LOGIN, json={"email": EMAIL, "password": NEW})
    assert new.status_code == 200
    [event] = await _audit(db_session, "user.password.change")
    assert (event.actor_id, event.target_id) == (user.id, user.id)
    assert event.details == {"other_sessions_ended": 0}


@pytest.mark.asvs("V6.2.3")
async def test_wrong_current_password_changes_nothing(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _sign_up(client)
    before = (await _user(db_session)).hashed_password

    response = await client.post(
        CHANGE, json={"current_password": "not-my-password", "new_password": NEW}
    )

    assert response.status_code == 403
    body = response.json()
    assert body["error"] == "wrong_password"
    assert body["message"] == "Your current password isn't right."
    assert "trace_id" in body
    db_session.expire_all()
    assert (await _user(db_session)).hashed_password == before
    # Still signed in: a 403, not a 401 that would sign the screens out.
    assert (await client.get(ME)).status_code == 200
    assert len(await _audit(db_session, "user.password.change_fail")) == 1
    assert await _audit(db_session, "user.password.change") == []


@pytest.mark.asvs("V6.2.3")
async def test_current_password_is_required(client: AsyncClient) -> None:
    await _sign_up(client)
    response = await client.post(CHANGE, json={"new_password": NEW})
    assert response.status_code == 422
    response = await client.post(CHANGE, json={"current_password": "", "new_password": NEW})
    assert response.status_code == 422


@pytest.mark.asvs("V6.2.1", "V6.2.4")
@pytest.mark.parametrize(
    ("new_password", "status", "error"),
    [
        ("short", 422, None),  # under 8 characters: the request model refuses it
        ("x" * 257, 422, None),  # over 256: refused, never cut short
        ("password1", 422, "password_too_common"),
        ("Iloveyou1", 422, "password_too_common"),  # case doesn't matter
    ],
)
async def test_weak_new_passwords_are_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    new_password: str,
    status: int,
    error: str | None,
) -> None:
    await _sign_up(client)
    before = (await _user(db_session)).hashed_password

    response = await client.post(
        CHANGE, json={"current_password": OLD, "new_password": new_password}
    )

    assert response.status_code == status, response.text
    if error is not None:
        assert response.json()["error"] == error
    db_session.expire_all()
    assert (await _user(db_session)).hashed_password == before


@pytest.mark.asvs("V6.2.2")
async def test_signed_out_callers_get_401(client: AsyncClient) -> None:
    response = await client.post(CHANGE, json={"current_password": OLD, "new_password": NEW})
    assert response.status_code == 401


@pytest.mark.asvs("V6.2.2", "V7.4.2")
async def test_other_sessions_end_and_this_one_stays(
    app, client: AsyncClient, db_session: AsyncSession
) -> None:
    await _sign_up(client)
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as laptop,
        AsyncClient(transport=transport, base_url="http://test") as phone,
    ):
        for other in (laptop, phone):
            signed_in = await other.post(LOGIN, json={"email": EMAIL, "password": OLD})
            assert signed_in.status_code == 200
            assert (await other.get(ME)).status_code == 200

        response = await client.post(CHANGE, json={"current_password": OLD, "new_password": NEW})

        assert response.status_code == 200, response.text
        assert response.json() == {"other_sessions_ended": 2}
        assert (await laptop.get(ME)).status_code == 401
        assert (await phone.get(ME)).status_code == 401
    assert (await client.get(ME)).status_code == 200
    user = await _user(db_session)
    count = await db_session.scalar(
        select(func.count()).select_from(Session).where(Session.user_id == user.id)
    )
    assert count == 1


async def test_an_account_without_a_password_gets_a_clear_error(
    app, db_session: AsyncSession
) -> None:
    # An account made by Google, Microsoft or an email link has no password.
    await create_user(db_session, email=EMAIL, password=None, email_verified=True)
    await db_session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        user = await _user(db_session)
        _session, token = await create_session(db_session, user=user)
        await db_session.commit()
        client.cookies.set("sane_session", token)

        response = await client.post(
            CHANGE, json={"current_password": "anything-at-all", "new_password": NEW}
        )

    assert response.status_code == 409
    assert response.json()["error"] == "no_password"
    db_session.expire_all()
    assert (await _user(db_session)).hashed_password is None


async def test_the_route_is_gone_when_password_sign_in_is_off(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    await _sign_up(client)
    monkeypatch.setenv("AUTH_PASSWORD_ENABLED", "false")
    monkeypatch.setenv("AUTH_MAGIC_LINK_ENABLED", "true")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_not_a_key")
    monkeypatch.setenv("EMAIL_FROM", "sane@example.com")
    get_settings.cache_clear()
    response = await client.post(CHANGE, json={"current_password": OLD, "new_password": NEW})
    assert response.status_code == 404


@pytest.mark.asvs("V6.3.1")
async def test_wrong_guesses_are_rate_limited(
    monkeypatch: pytest.MonkeyPatch, client: AsyncClient
) -> None:
    await _sign_up(client)
    monkeypatch.setenv("RATE_LIMIT_PASSWORD_CHANGE", "2/minute")
    get_settings.cache_clear()
    wrong = {"current_password": "guess-number-one", "new_password": NEW}
    first = await client.post(CHANGE, json=wrong)
    second = await client.post(CHANGE, json=wrong)
    third = await client.post(CHANGE, json=wrong)
    assert first.status_code == second.status_code == 403
    assert third.status_code == 429
    assert third.json()["error"] == "rate_limited"
    assert "retry-after" in third.headers


async def test_the_change_is_answered_in_the_users_language(
    client: AsyncClient,
) -> None:
    await _sign_up(client)
    assert (await client.patch(ME, json={"preferred_language": "es"})).status_code == 200
    response = await client.post(
        CHANGE, json={"current_password": OLD, "new_password": "password1"}
    )
    assert response.status_code == 422
    assert response.json()["message"] == (
        "Esa contraseña es una de las más comunes, así que es fácil de adivinar. Elige otra."
    )
