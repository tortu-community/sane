"""The groups API at /api/v1/groups: groups, invites, members, roles."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from urllib.parse import parse_qs, urlparse

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sane_core.auth.models import User
from sane_core.config import Settings, get_settings
from sane_core.database import get_db
from sane_core.main import create_app
from sane_core.tenancy import router as groups_router
from tests.usernames import username_for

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


async def _make_admin(db_session: AsyncSession, email: str) -> None:
    await db_session.execute(update(User).where(User.email == email).values(is_sane_admin=True))
    await db_session.commit()


async def _group(client: AsyncClient, slug: str = "home") -> str:
    resp = await client.post(API, json={"slug": slug, "display_name": "Our home"})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _token(accept_url: str) -> str:
    return parse_qs(urlparse(accept_url).query)["token"][0]


async def _join(admin: AsyncClient, member: AsyncClient, gid: str, email: str, role: str) -> None:
    resp = await admin.post(f"{API}/{gid}/invites", json={"email": email, "role": role})
    assert resp.status_code == 201, resp.text
    token = _token(resp.json()["accept_url"])
    resp = await member.post(f"{API}/accept-invite", json={"token": token})
    assert resp.status_code == 200, resp.text


# -- groups ----------------------------------------------------------------------


async def test_needs_sign_in(client: AsyncClient) -> None:
    assert (await client.get(API)).status_code == 401
    assert (await client.post(API, json={"slug": "x"})).status_code == 401


async def test_create_group_and_list_mine(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    resp = await ada.post(API, json={"slug": "Home", "display_name": "Our home"})
    assert resp.status_code == 201
    body = resp.json()
    assert body["slug"] == "home"
    assert body["role"] == "admin"

    mine = (await ada.get(API)).json()
    assert mine["active_group_id"] is None
    assert [g["id"] for g in mine["groups"]] == [body["id"]]


@pytest.mark.parametrize("slug", ["-home", "home-", "two words", "émile", "a_b"])
async def test_create_group_rejects_bad_slugs(sign_up: SignUp, slug: str) -> None:
    ada = await sign_up("ada@example.com")
    resp = await ada.post(API, json={"slug": slug})
    assert resp.status_code == 422
    assert resp.json()["error"] == "invalid_slug"


async def test_create_group_slug_taken(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    await _group(ada)
    resp = await ada.post(API, json={"slug": "home"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "group_slug_taken"
    assert "trace_id" in resp.json()


async def test_group_creation_can_be_limited_to_sane_admins(
    sign_up: SignUp, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROUP_CREATION", "sane_admin")
    get_settings.cache_clear()
    ada = await sign_up("ada@example.com")
    resp = await ada.post(API, json={"slug": "home"})
    assert resp.status_code == 403
    assert resp.json()["error"] == "not_allowed"

    await _make_admin(db_session, "ada@example.com")
    assert (await ada.post(API, json={"slug": "home"})).status_code == 201


@pytest.mark.isolation
async def test_strangers_see_no_group(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    eve = await sign_up("eve@example.com")
    gid = await _group(ada)
    for path in ("", "/members", "/invites"):
        resp = await eve.get(f"{API}/{gid}{path}")
        assert resp.status_code == 404
        assert resp.json()["error"] == "group_not_found"
    assert (await eve.get(f"{API}/no-such-group")).status_code == 404


async def test_rename_group(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    bob = await sign_up("bob@example.com")
    gid = await _group(ada)
    await _join(ada, bob, gid, "bob@example.com", "member")

    resp = await ada.patch(f"{API}/{gid}", json={"display_name": "The house"})
    assert resp.status_code == 200
    assert resp.json()["display_name"] == "The house"
    assert (await bob.get(f"{API}/{gid}")).json()["display_name"] == "The house"

    resp = await bob.patch(f"{API}/{gid}", json={"display_name": "Bob's"})
    assert resp.status_code == 403
    assert resp.json()["error"] == "not_allowed"


async def test_super_admin_can_look_in_without_joining(
    sign_up: SignUp, db_session: AsyncSession
) -> None:
    ada = await sign_up("ada@example.com")
    root = await sign_up("root@example.com")
    await _make_admin(db_session, "root@example.com")
    gid = await _group(ada)

    resp = await root.get(f"{API}/{gid}")
    assert resp.status_code == 200
    assert resp.json()["role"] is None
    assert len((await root.get(f"{API}/{gid}/members")).json()) == 1
    assert (await root.get(f"{API}/no-such-group")).json()["error"] == "group_not_found"

    # A super admin may make any group active, and is told when one doesn't exist.
    resp = await root.put(f"{API}/active", json={"group_id": gid})
    assert resp.json()["active_group_id"] == gid
    resp = await root.put(f"{API}/active", json={"group_id": "no-such-group"})
    assert resp.json()["error"] == "group_not_found"


# -- active group ------------------------------------------------------------------


@pytest.mark.isolation
async def test_set_and_clear_the_active_group(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    eve = await sign_up("eve@example.com")
    gid = await _group(ada)
    other = await _group(eve, "elsewhere")

    resp = await ada.put(f"{API}/active", json={"group_id": gid})
    assert resp.status_code == 200
    assert resp.json()["active_group_id"] == gid

    resp = await ada.put(f"{API}/active", json={"group_id": other})
    assert resp.status_code == 404
    assert resp.json()["error"] == "not_a_member"

    # An unknown id gets the same answer as someone else's group.
    resp = await ada.put(f"{API}/active", json={"group_id": "no-such-group"})
    assert resp.status_code == 404
    assert resp.json()["error"] == "not_a_member"

    resp = await ada.put(f"{API}/active", json={"group_id": None})
    assert resp.json()["active_group_id"] is None


# -- invites ---------------------------------------------------------------------


async def test_invite_and_accept(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    bob = await sign_up("Bob@Example.com")
    gid = await _group(ada)

    resp = await ada.post(f"{API}/{gid}/invites", json={"email": "BOB@example.com"})
    assert resp.status_code == 201
    created = resp.json()
    assert created["email"] == "bob@example.com"
    assert created["role"] == "member"
    assert created["email_sent"] is False  # no sender configured in tests
    assert created["accept_url"].startswith("http://localhost:3000/groups/accept?token=")

    open_invites = (await ada.get(f"{API}/{gid}/invites")).json()
    assert [i["id"] for i in open_invites] == [created["id"]]
    assert "accept_url" not in open_invites[0]

    resp = await bob.post(f"{API}/accept-invite", json={"token": _token(created["accept_url"])})
    assert resp.status_code == 200
    assert resp.json() == {"id": gid, "slug": "home", "display_name": "Our home", "role": "member"}

    members = (await ada.get(f"{API}/{gid}/members")).json()
    assert {(m["email"], m["role"]) for m in members} == {
        ("ada@example.com", "admin"),
        ("bob@example.com", "member"),
    }
    assert (await ada.get(f"{API}/{gid}/invites")).json() == []
    assert [g["id"] for g in (await bob.get(API)).json()["groups"]] == [gid]


async def test_accept_needs_the_invited_email(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    eve = await sign_up("eve@example.com")
    gid = await _group(ada)
    created = (await ada.post(f"{API}/{gid}/invites", json={"email": "bob@example.com"})).json()

    resp = await eve.post(f"{API}/accept-invite", json={"token": _token(created["accept_url"])})
    assert resp.status_code == 403
    assert resp.json()["error"] == "invite_email_mismatch"

    resp = await eve.post(f"{API}/accept-invite", json={"token": "not-a-real-token"})
    assert resp.status_code == 410
    assert resp.json()["error"] == "invite_invalid"


async def test_invite_errors(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    gid = await _group(ada)
    cases = [
        ({"email": "not-an-email"}, 422, "invalid_email"),
        ({"email": "ada@example.com"}, 409, "already_member"),
        ({"email": "bob@example.com", "role": "owner"}, 422, "unknown_role"),
    ]
    for body, code, error in cases:
        resp = await ada.post(f"{API}/{gid}/invites", json=body)
        assert resp.status_code == code, body
        assert resp.json()["error"] == error


async def test_revoke_invite(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    bob = await sign_up("bob@example.com")
    gid = await _group(ada)
    created = (await ada.post(f"{API}/{gid}/invites", json={"email": "bob@example.com"})).json()

    assert (await ada.delete(f"{API}/{gid}/invites/{created['id']}")).status_code == 204
    assert (await ada.get(f"{API}/{gid}/invites")).json() == []
    resp = await bob.post(f"{API}/accept-invite", json={"token": _token(created["accept_url"])})
    assert resp.json()["error"] == "invite_invalid"

    resp = await ada.delete(f"{API}/{gid}/invites/no-such-invite")
    assert resp.status_code == 404
    assert resp.json()["error"] == "invite_not_found"


async def test_sending_invites_is_rate_limited(
    sign_up: SignUp, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await sign_up("ada@example.com")
    gid = await _group(ada)
    monkeypatch.setenv("RATE_LIMIT_GROUPS_INVITE", "1/minute")
    get_settings.cache_clear()
    first = await ada.post(f"{API}/{gid}/invites", json={"email": "bob@example.com"})
    assert first.status_code == 201
    second = await ada.post(f"{API}/{gid}/invites", json={"email": "cy@example.com"})
    assert second.status_code == 429
    assert second.json()["error"] == "rate_limited"


async def test_members_cannot_invite_and_viewers_cannot_list_members(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    bob = await sign_up("bob@example.com")
    cam = await sign_up("cam@example.com")
    gid = await _group(ada)
    await _join(ada, bob, gid, "bob@example.com", "member")
    await _join(ada, cam, gid, "cam@example.com", "viewer")

    resp = await bob.post(f"{API}/{gid}/invites", json={"email": "dee@example.com"})
    assert resp.status_code == 403
    assert resp.json()["error"] == "not_allowed"
    assert (await bob.get(f"{API}/{gid}/members")).status_code == 200

    assert (await cam.get(f"{API}/{gid}")).status_code == 200
    assert (await cam.get(f"{API}/{gid}/members")).status_code == 403


async def test_invite_is_emailed_when_a_sender_is_set(
    sign_up: SignUp, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("MAGIC_LINK_PROVIDER", "console")
    monkeypatch.setenv("EMAIL_FROM", "hello@example.com")
    get_settings.cache_clear()
    ada = await sign_up("ada@example.com")
    gid = await _group(ada)

    with caplog.at_level(logging.INFO, logger="sane_core.auth.email.console"):
        resp = await ada.post(f"{API}/{gid}/invites", json={"email": "bob@example.com"})
    assert resp.json()["email_sent"] is True
    sent = caplog.text
    assert "to=bob@example.com" in sent
    assert "Our home" in sent
    assert _token(resp.json()["accept_url"]) in sent
    # No display name: the inviter is named by their username, not their email.
    assert "ada invited you" in sent
    assert "ada@example.com" not in sent


async def test_invite_email_names_the_inviter_by_username(
    sign_up: SignUp,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("MAGIC_LINK_PROVIDER", "console")
    monkeypatch.setenv("EMAIL_FROM", "hello@example.com")
    get_settings.cache_clear()
    ada = await sign_up("ada@example.com")
    gid = await _group(ada)
    await db_session.execute(
        update(User).where(User.email == "ada@example.com").values(username="ada-k")
    )
    await db_session.commit()

    with caplog.at_level(logging.INFO, logger="sane_core.auth.email.console"):
        resp = await ada.post(f"{API}/{gid}/invites", json={"email": "bob@example.com"})
    assert resp.json()["email_sent"] is True
    assert "ada-k invited you" in caplog.text
    assert "ada@example.com" not in caplog.text


async def test_invite_email_failure_is_reported_not_raised(
    sign_up: SignUp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MAGIC_LINK_PROVIDER", "console")
    monkeypatch.setenv("EMAIL_FROM", "hello@example.com")
    get_settings.cache_clear()

    class _Broken:
        async def send_message(self, *_args: object, **_kwargs: object) -> None:
            raise OSError("mail server down")

    monkeypatch.setattr(groups_router, "get_magic_link_provider", lambda _settings: _Broken())
    ada = await sign_up("ada@example.com")
    gid = await _group(ada)
    resp = await ada.post(f"{API}/{gid}/invites", json={"email": "bob@example.com"})
    assert resp.status_code == 201
    assert resp.json()["email_sent"] is False


def test_invite_email_escapes_the_group_name() -> None:
    from sane_core.tenancy.models import Tenant  # noqa: PLC0415

    group = Tenant(slug="home", display_name="<b>Home</b>\r\nBcc: x@evil.test")
    label = groups_router._group_label(group)
    assert "\r" not in label
    assert "\n" not in label


def test_email_configured() -> None:
    def make(**kw: object) -> Settings:
        return Settings.model_construct(**kw)

    assert not make(
        env="test", magic_link_provider="resend", email_from="a@x.test"
    ).email_configured
    assert make(
        env="test", magic_link_provider="resend", email_from="a@x.test", resend_api_key="re_1"
    ).email_configured
    assert make(env="test", magic_link_provider="console", email_from="a@x.test").email_configured
    assert not make(
        env="production", magic_link_provider="console", email_from="a@x.test"
    ).email_configured


# -- members and roles -------------------------------------------------------------


async def test_change_role(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    bob = await sign_up("bob@example.com")
    gid = await _group(ada)
    await _join(ada, bob, gid, "bob@example.com", "member")
    bob_id = (await bob.get("/api/v1/auth/me")).json()["id"]
    ada_id = (await ada.get("/api/v1/auth/me")).json()["id"]

    resp = await bob.patch(f"{API}/{gid}/members/{ada_id}", json={"role": "viewer"})
    assert resp.status_code == 403

    resp = await ada.patch(f"{API}/{gid}/members/{ada_id}", json={"role": "member"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "last_admin"

    resp = await ada.patch(f"{API}/{gid}/members/{bob_id}", json={"role": "admin"})
    assert resp.status_code == 200
    assert resp.json()["role"] == "admin"
    assert resp.json()["email"] == "bob@example.com"

    resp = await ada.patch(f"{API}/{gid}/members/no-such-user", json={"role": "member"})
    assert resp.json()["error"] == "not_a_member"


async def test_leave_and_remove(sign_up: SignUp) -> None:
    ada = await sign_up("ada@example.com")
    bob = await sign_up("bob@example.com")
    cam = await sign_up("cam@example.com")
    gid = await _group(ada)
    await _join(ada, bob, gid, "bob@example.com", "member")
    await _join(ada, cam, gid, "cam@example.com", "member")
    ids = {}
    for name, c in (("ada", ada), ("bob", bob), ("cam", cam)):
        ids[name] = (await c.get("/api/v1/auth/me")).json()["id"]

    resp = await bob.delete(f"{API}/{gid}/members/{ids['cam']}")
    assert resp.status_code == 403

    assert (await bob.delete(f"{API}/{gid}/members/{ids['bob']}")).status_code == 204
    assert (await bob.get(f"{API}/{gid}")).status_code == 404

    assert (await ada.delete(f"{API}/{gid}/members/{ids['cam']}")).status_code == 204

    resp = await ada.delete(f"{API}/{gid}/members/{ids['ada']}")
    assert resp.status_code == 409
    assert resp.json()["error"] == "last_admin"

    members = (await ada.get(f"{API}/{gid}/members")).json()
    assert [m["email"] for m in members] == ["ada@example.com"]


# -- with the tenancy firewall on ----------------------------------------------------


async def test_works_behind_the_tenancy_firewall(
    db_engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With tenancy on and /api/v1/groups exempt, someone with no group can start one."""
    monkeypatch.setenv("TENANCY_EXEMPT_PREFIXES", "/api/v1/auth,/api/v1/groups")
    get_settings.cache_clear()
    maker = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)

    async def _get_test_db() -> AsyncGenerator[AsyncSession, None]:
        async with maker() as session:
            yield session
            await session.commit()

    app = create_app(enable_tenancy=True)
    app.dependency_overrides[get_db] = _get_test_db
    monkeypatch.setattr("sane_core.tenancy.middleware.get_sessionmaker", lambda: maker)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.post(
            "/api/v1/auth/register",
            json={"email": "ada@example.com", "username": "ada", "password": PASSWORD},
        )
        assert resp.status_code == 201
        resp = await c.post(API, json={"slug": "home"})
        assert resp.status_code == 201, resp.text
        assert len((await c.get(API)).json()["groups"]) == 1


async def test_current_session_needs_a_live_cookie(db_session: AsyncSession) -> None:
    from fastapi import HTTPException  # noqa: PLC0415

    from sane_core.auth.deps import get_current_session  # noqa: PLC0415

    for cookie in (None, "", "not-a-session"):
        with pytest.raises(HTTPException) as err:
            await get_current_session(db_session, cookie)
        assert err.value.status_code == 401
