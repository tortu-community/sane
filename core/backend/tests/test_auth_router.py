"""End-to-end tests for /api/v1/auth routes.

Covers the happy path plus every documented failure mode of /register,
/login, /logout, /me — including cookie attribute assertions and session
expiry behavior.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import bcrypt
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.auth.deps import SESSION_COOKIE_NAME
from sane_core.auth.models import Session, User
from sane_core.auth.service import hash_session_token
from tests.usernames import username_for

VALID_EMAIL = "operator@example.com"
VALID_PASSWORD = "correct-horse-battery-staple"


# ---------------------------------------------------------------------------
# /register
# ---------------------------------------------------------------------------


@pytest.mark.asvs("V15.3.1")
async def test_register_success_returns_user_and_sets_cookie(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["email"] == VALID_EMAIL
    assert "id" in body
    assert "created_at" in body
    assert "hashed_password" not in body

    set_cookie = response.headers.get("set-cookie", "")
    assert SESSION_COOKIE_NAME in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie
    # Secure flag only set in production env; we're in test.
    assert "Secure" not in set_cookie


async def test_register_duplicate_email_returns_409(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": "someone-else",
            "password": "a-different-password",
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "Email already registered"


async def test_register_duplicate_email_case_insensitive(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={"email": "mixed@example.com", "username": "mixed", "password": VALID_PASSWORD},
    )
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": "MIXED@example.com", "username": "mixed-2", "password": VALID_PASSWORD},
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "Email already registered"


@pytest.mark.asvs("V6.2.1")
async def test_register_rejects_short_password(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": VALID_EMAIL, "username": username_for(VALID_EMAIL), "password": "short"},
    )
    assert response.status_code == 422


@pytest.mark.asvs("V2.2.1")
async def test_register_rejects_invalid_email(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": "not-an-email", "username": "not-an-email", "password": VALID_PASSWORD},
    )
    assert response.status_code == 422


async def test_register_stores_user_with_lowercase_email(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": "Upper.Case@Example.Com",
            "username": "Upper.Case",
            "password": VALID_PASSWORD,
        },
    )
    stmt = select(User).where(User.email == "upper.case@example.com")
    result = await db_session.execute(stmt)
    user = result.scalar_one()
    assert user.email == "upper.case@example.com"


async def test_register_does_not_store_plaintext_password(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    stmt = select(User).where(User.email == VALID_EMAIL)
    result = await db_session.execute(stmt)
    user = result.scalar_one()
    assert user.hashed_password != VALID_PASSWORD
    assert user.hashed_password.startswith("$argon2id$")


async def test_register_creates_session_record(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    set_cookie = response.headers.get("set-cookie", "")
    # Extract cookie value
    raw_token = _extract_cookie_value(set_cookie, SESSION_COOKIE_NAME)
    token_hash = hash_session_token(raw_token)
    stmt = select(Session).where(Session.token_hash == token_hash)
    result = await db_session.execute(stmt)
    session = result.scalar_one()
    assert session.token_hash == token_hash
    assert session.token_hash != raw_token  # raw token never stored


# ---------------------------------------------------------------------------
# /login
# ---------------------------------------------------------------------------


async def test_login_success_returns_user_and_sets_cookie(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    response = await client.post(
        "/api/v1/auth/login",
        json={"email": VALID_EMAIL, "password": VALID_PASSWORD},
    )
    assert response.status_code == 200
    assert response.json()["email"] == VALID_EMAIL
    assert SESSION_COOKIE_NAME in response.headers.get("set-cookie", "")


@pytest.mark.asvs("V6.2.8")
async def test_login_upgrades_a_legacy_bcrypt_hash(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Users hashed by the old passlib/bcrypt context still sign in, and
    their hash is replaced with Argon2id at that sign-in."""
    legacy = bcrypt.hashpw(VALID_PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()
    db_session.add(User(email=VALID_EMAIL, hashed_password=legacy))
    await db_session.commit()

    response = await client.post(
        "/api/v1/auth/login",
        json={"email": VALID_EMAIL, "password": VALID_PASSWORD},
    )
    assert response.status_code == 200

    db_session.expire_all()
    user = (await db_session.execute(select(User).where(User.email == VALID_EMAIL))).scalar_one()
    assert user.hashed_password.startswith("$argon2id$")

    again = await client.post(
        "/api/v1/auth/login",
        json={"email": VALID_EMAIL, "password": VALID_PASSWORD},
    )
    assert again.status_code == 200


async def test_login_wrong_password_returns_401(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    response = await client.post(
        "/api/v1/auth/login",
        json={"email": VALID_EMAIL, "password": "wrong-password"},
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid credentials"


async def test_login_nonexistent_user_returns_401(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        json={"email": "does-not-exist@example.com", "password": VALID_PASSWORD},
    )
    assert response.status_code == 401
    # Same message as wrong-password — no user enumeration
    assert response.json()["detail"] == "Invalid credentials"


async def test_login_case_insensitive_email(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={"email": "Case@Example.Com", "username": "Case", "password": VALID_PASSWORD},
    )
    response = await client.post(
        "/api/v1/auth/login",
        json={"email": "case@example.com", "password": VALID_PASSWORD},
    )
    assert response.status_code == 200


@pytest.mark.asvs("V7.2.2")
async def test_login_creates_new_session_each_time(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    login1 = await client.post(
        "/api/v1/auth/login",
        json={"email": VALID_EMAIL, "password": VALID_PASSWORD},
    )
    login2 = await client.post(
        "/api/v1/auth/login",
        json={"email": VALID_EMAIL, "password": VALID_PASSWORD},
    )
    token1 = _extract_cookie_value(login1.headers["set-cookie"], SESSION_COOKIE_NAME)
    token2 = _extract_cookie_value(login2.headers["set-cookie"], SESSION_COOKIE_NAME)
    assert token1 != token2

    result = await db_session.execute(select(Session))
    sessions = result.scalars().all()
    # 1 from register, 2 from logins = 3
    assert len(sessions) >= 3


# ---------------------------------------------------------------------------
# /me
# ---------------------------------------------------------------------------


async def test_me_returns_current_user(client: AsyncClient) -> None:
    register_resp = await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    user_id = register_resp.json()["id"]

    me_resp = await client.get("/api/v1/auth/me")
    assert me_resp.status_code == 200
    body = me_resp.json()
    assert body["id"] == user_id
    assert body["email"] == VALID_EMAIL


async def test_me_without_cookie_returns_401(client: AsyncClient) -> None:
    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert response.json()["detail"] == "Not authenticated"


@pytest.mark.asvs("V7.2.1")
async def test_me_with_invalid_cookie_returns_401(client: AsyncClient) -> None:
    client.cookies.set(SESSION_COOKIE_NAME, "deadbeef" * 8)
    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 401


@pytest.mark.asvs("V7.4.1")
async def test_me_with_expired_session_returns_401(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    # Force expiry by manually updating the session row.
    result = await db_session.execute(select(Session))
    session = result.scalars().first()
    assert session is not None
    session.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()

    me_resp = await client.get("/api/v1/auth/me")
    assert me_resp.status_code == 401


# ---------------------------------------------------------------------------
# /logout
# ---------------------------------------------------------------------------


@pytest.mark.asvs("V7.4.1")
async def test_logout_invalidates_session(client: AsyncClient, db_session: AsyncSession) -> None:
    register_resp = await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )
    raw_token = _extract_cookie_value(register_resp.headers["set-cookie"], SESSION_COOKIE_NAME)

    logout_resp = await client.post("/api/v1/auth/logout")
    assert logout_resp.status_code == 204

    # Session should be gone from DB
    token_hash = hash_session_token(raw_token)
    stmt = select(Session).where(Session.token_hash == token_hash)
    result = await db_session.execute(stmt)
    assert result.scalar_one_or_none() is None

    # /me should now return 401 (cookie cleared + session deleted)
    client.cookies.clear()
    me_resp = await client.get("/api/v1/auth/me")
    assert me_resp.status_code == 401


async def test_logout_idempotent_without_cookie(client: AsyncClient) -> None:
    response = await client.post("/api/v1/auth/logout")
    assert response.status_code == 204


async def test_logout_idempotent_with_invalid_cookie(client: AsyncClient) -> None:
    client.cookies.set(SESSION_COOKIE_NAME, "deadbeef" * 8)
    response = await client.post("/api/v1/auth/logout")
    assert response.status_code == 204


# ---------------------------------------------------------------------------
# Defensive edge cases
# ---------------------------------------------------------------------------


async def test_me_returns_401_when_user_deleted_after_session_created(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the user record is gone but the session cookie is live, return 401.

    FK cascade would normally delete the session when the user is deleted,
    so this path is defensive. We simulate it by patching the user lookup
    to return None even though the session exists.
    """
    await client.post(
        "/api/v1/auth/register",
        json={
            "email": VALID_EMAIL,
            "username": username_for(VALID_EMAIL),
            "password": VALID_PASSWORD,
        },
    )

    # Patch the module-level symbol used by get_current_user.
    async def _return_none(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr("sane_core.auth.deps.get_user_by_email", _return_none)

    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert response.json()["detail"] == "Not authenticated"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_cookie_value(set_cookie_header: str, name: str) -> str:
    """Pull the raw value for ``name`` out of a Set-Cookie header string."""
    # Simple split — Set-Cookie headers don't contain commas inside values
    # without quoting in our usage.
    for raw_part in set_cookie_header.split(";"):
        part = raw_part.strip()
        if part.startswith(f"{name}="):
            return part[len(name) + 1 :]
    msg = f"Cookie {name!r} not found in header: {set_cookie_header!r}"
    raise AssertionError(msg)


# ---------------------------------------------------------------------------
# Sign-up needs a username
# ---------------------------------------------------------------------------


async def test_register_keeps_the_chosen_username(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": VALID_EMAIL, "username": "  Pat.K_1-x ", "password": VALID_PASSWORD},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["username"], body["username_provisional"], body["username_editable"]) == (
        "Pat.K_1-x",
        False,
        False,
    )
    assert body["username_owned_by_provider"] is False


async def test_register_without_a_username_is_refused(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register", json={"email": VALID_EMAIL, "password": VALID_PASSWORD}
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "username"]


@pytest.mark.parametrize(
    "username",
    ["", "ab", "has space", "émile", "semi;colon", "x" * 151, "user-0a1b2c3d", "USER-ABCDEF12"],
)
async def test_register_refuses_a_bad_username(
    client: AsyncClient, db_session: AsyncSession, username: str
) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": VALID_EMAIL, "username": username, "password": VALID_PASSWORD},
    )
    assert response.status_code == 422
    if response.json().get("error"):  # past the body's own length checks
        assert response.json()["error"] == "invalid_username"
    assert (await db_session.execute(select(User))).first() is None


async def test_register_refuses_a_taken_username_ignoring_case(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    first = await client.post(
        "/api/v1/auth/register",
        json={"email": VALID_EMAIL, "username": "Pat", "password": VALID_PASSWORD},
    )
    assert first.status_code == 201
    client.cookies.clear()
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": "other@example.com", "username": "pAT", "password": VALID_PASSWORD},
    )
    assert response.status_code == 409
    assert response.json()["error"] == "username_taken"
    emails = (await db_session.execute(select(User.email))).scalars().all()
    assert emails == [VALID_EMAIL]


async def test_a_taken_username_says_nothing_about_the_email(client: AsyncClient) -> None:
    """The same email with a taken name answers username_taken, not "email registered"."""
    await client.post(
        "/api/v1/auth/register",
        json={"email": VALID_EMAIL, "username": "pat", "password": VALID_PASSWORD},
    )
    client.cookies.clear()
    for email in (VALID_EMAIL, "nobody@example.com"):
        response = await client.post(
            "/api/v1/auth/register",
            json={"email": email, "username": "pat", "password": VALID_PASSWORD},
        )
        assert response.status_code == 409
        assert response.json()["error"] == "username_taken"
        assert "email" not in response.json()["message"].lower()
