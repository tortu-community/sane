# SPDX-License-Identifier: Apache-2.0
"""Admins need two-step sign-in before admin-only routes work for them.

With ``TWO_STEP_REQUIRED_FOR_ADMINS`` on (the suite turns the rule off by default),
a Sane super admin or a group admin without two-step gets
``two_step_setup_required`` (403) from admin-only routes, and can still use
everything else, including turning two-step on.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.access import check_permission
from sane_core.auth.models import User
from sane_core.config import Settings, get_settings
from tests.auth.conftest import Clock
from tests.auth.test_two_step import _enable
from tests.usernames import username_for

pytestmark = pytest.mark.usefixtures("two_step_key")

PASSWORD = "correct-horse-battery-staple"
GROUPS = "/api/v1/groups"
SETUP = "two_step_setup_required"

SignUp = Callable[[str], Awaitable[AsyncClient]]


@pytest.fixture(autouse=True)
def _required(admins_need_two_step: None) -> None:
    """The suite turns the rule off; these tests need it on."""


@pytest.fixture
async def sign_up(app) -> AsyncGenerator[SignUp, None]:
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


async def _make_sane_admin(db_session: AsyncSession, email: str) -> None:
    await db_session.execute(update(User).where(User.email == email).values(is_sane_admin=True))
    await db_session.commit()


def _needs_setup(resp) -> None:
    assert resp.status_code == 403, resp.text
    body = resp.json()
    assert body["error"] == SETUP
    assert "two-step" in body["message"]
    assert body["hint"]


# ---------------------------------------------------------------------------
# Sane super admins
# ---------------------------------------------------------------------------


async def test_super_admin_needs_two_step_for_dev_routes(
    sign_up: SignUp, db_session: AsyncSession, clock: Clock
) -> None:
    admin = await sign_up("root@example.com")
    await _make_sane_admin(db_session, "root@example.com")

    _needs_setup(await admin.get("/api/v1/dev/config"))
    _needs_setup(await admin.put("/api/v1/dev/config", json={"developer_tools_enabled": True}))
    _needs_setup(await admin.post("/api/v1/dev/automation-token"))
    # Non-admin routes still work, including turning two-step on.
    assert (await admin.get("/api/v1/auth/me")).status_code == 200
    await _enable(admin, clock)

    assert (await admin.get("/api/v1/dev/config")).status_code == 200


async def test_non_admin_still_gets_404_from_dev_routes(sign_up: SignUp) -> None:
    user = await sign_up("plain@example.com")
    assert (await user.get("/api/v1/dev/config")).status_code == 404
    assert (await user.post("/api/v1/dev/automation-token")).status_code == 404


async def test_super_admin_needs_two_step_to_reach_others_groups(
    sign_up: SignUp, db_session: AsyncSession, clock: Clock
) -> None:
    owner = await sign_up("owner@example.com")
    gid = (await owner.post(GROUPS, json={"slug": "home"})).json()["id"]
    admin = await sign_up("root@example.com")
    await _make_sane_admin(db_session, "root@example.com")

    _needs_setup(await admin.get(f"{GROUPS}/{gid}"))
    _needs_setup(await admin.put(f"{GROUPS}/active", json={"group_id": gid}))

    await _enable(admin, clock)
    assert (await admin.get(f"{GROUPS}/{gid}")).status_code == 200
    assert (await admin.put(f"{GROUPS}/active", json={"group_id": gid})).status_code == 200


async def test_super_admin_without_two_step_keeps_their_own_member_access(
    sign_up: SignUp, db_session: AsyncSession
) -> None:
    """Their own role still counts: viewing a group they belong to isn't admin power."""
    owner = await sign_up("owner@example.com")
    gid = (await owner.post(GROUPS, json={"slug": "home"})).json()["id"]
    resp = await owner.post(
        f"{GROUPS}/{gid}/invites", json={"email": "root@example.com", "role": "member"}
    )
    assert resp.status_code == 403  # the owner is a group admin without two-step
    assert resp.json()["error"] == SETUP

    # Seat the super admin as a plain member directly.
    from sane_core.tenancy.models import Membership, MembershipStatus  # noqa: PLC0415

    await sign_up("root@example.com")
    await _make_sane_admin(db_session, "root@example.com")
    root = (
        await db_session.execute(select(User).where(User.email == "root@example.com"))
    ).scalar_one()
    db_session.add(
        Membership(
            user_id=root.id, tenant_id=gid, role_key="member", status=MembershipStatus.APPROVED
        )
    )
    await db_session.commit()

    assert await check_permission(
        db_session, user_id=root.id, tenant_id=gid, permission="group.view", is_sane_admin=True
    )
    with pytest.raises(Exception, match="two-step") as exc:
        await check_permission(
            db_session,
            user_id=root.id,
            tenant_id=gid,
            permission="members.manage",
            is_sane_admin=True,
        )
    assert exc.value.slug == SETUP  # type: ignore[attr-defined]


async def test_creating_groups_in_sane_admin_mode_needs_two_step(
    sign_up: SignUp, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    monkeypatch.setenv("GROUP_CREATION", "sane_admin")
    get_settings.cache_clear()
    admin = await sign_up("root@example.com")
    await _make_sane_admin(db_session, "root@example.com")
    _needs_setup(await admin.post(GROUPS, json={"slug": "home"}))
    await _enable(admin, clock)
    assert (await admin.post(GROUPS, json={"slug": "home"})).status_code == 201


@pytest.mark.asvs("V8.2.1")
async def test_super_admin_needs_two_step_for_the_admin_pages(
    sign_up: SignUp, db_session: AsyncSession, clock: Clock
) -> None:
    """The SaneAdmin dependency (admin pages, translation overrides) applies the rule."""
    admin = await sign_up("root@example.com")
    await _make_sane_admin(db_session, "root@example.com")

    _needs_setup(await admin.get("/api/v1/admin/users"))
    _needs_setup(await admin.get("/api/v1/admin/service-keys"))
    _needs_setup(await admin.get("/api/v1/admin/audit"))
    _needs_setup(await admin.put("/api/v1/i18n/overrides/fr/sane.common.copy", json={"text": "x"}))
    # The access summary still answers, so the screens can show the links.
    access = await admin.get("/api/v1/admin/access")
    assert access.status_code == 200, access.text
    assert access.json()["is_sane_admin"] is True

    await _enable(admin, clock)
    assert (await admin.get("/api/v1/admin/users")).status_code == 200


async def test_non_admin_still_gets_admin_required_from_the_admin_pages(sign_up: SignUp) -> None:
    user = await sign_up("plain@example.com")
    resp = await user.get("/api/v1/admin/users")
    assert resp.status_code == 403
    assert resp.json()["error"] == "admin_required"


# ---------------------------------------------------------------------------
# Group admins
# ---------------------------------------------------------------------------


@pytest.mark.asvs("V8.2.1")
async def test_group_admin_needs_two_step_for_admin_permissions(
    sign_up: SignUp, clock: Clock
) -> None:
    owner = await sign_up("owner@example.com")
    resp = await owner.post(GROUPS, json={"slug": "home"})
    assert resp.status_code == 201  # anyone may create a group (GROUP_CREATION=anyone)
    gid = resp.json()["id"]

    # Non-admin permissions still work.
    assert (await owner.get(f"{GROUPS}/{gid}")).status_code == 200
    assert (await owner.get(f"{GROUPS}/{gid}/members")).status_code == 200
    assert (await owner.get(GROUPS)).status_code == 200

    # Admin-only ones need two-step.
    _needs_setup(await owner.patch(f"{GROUPS}/{gid}", json={"display_name": "Ours"}))
    _needs_setup(await owner.get(f"{GROUPS}/{gid}/invites"))
    _needs_setup(await owner.post(f"{GROUPS}/{gid}/invites", json={"email": "x@example.com"}))
    _needs_setup(await owner.get(f"{GROUPS}/{gid}/join-requests"))

    await _enable(owner, clock)
    assert (await owner.patch(f"{GROUPS}/{gid}", json={"display_name": "Ours"})).status_code == 200
    assert (await owner.get(f"{GROUPS}/{gid}/invites")).status_code == 200


async def test_requirement_off_lets_admins_in_without_two_step(
    sign_up: SignUp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TWO_STEP_REQUIRED_FOR_ADMINS", "false")
    get_settings.cache_clear()
    owner = await sign_up("owner@example.com")
    gid = (await owner.post(GROUPS, json={"slug": "home"})).json()["id"]
    assert (await owner.get(f"{GROUPS}/{gid}/invites")).status_code == 200


async def test_app_permissions_can_be_admin_only() -> None:
    from sane_core.access import AccessRegistry  # noqa: PLC0415

    registry = AccessRegistry.with_sane_defaults()
    registry.add_permission("bugout.zones.edit", owner="bugout", admin=True)
    registry.add_permission("bugout.zones.view", owner="bugout")
    assert registry.is_admin_permission("bugout.zones.edit")
    assert not registry.is_admin_permission("bugout.zones.view")
    assert not registry.is_admin_permission("nope")
    assert registry.is_admin_permission("members.manage")
    assert not registry.is_admin_permission("group.view")


# ---------------------------------------------------------------------------
# Production can't turn it off
# ---------------------------------------------------------------------------


def test_production_refuses_to_turn_the_requirement_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cryptography.fernet import Fernet  # noqa: PLC0415

    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://sane.example")
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("TWO_STEP_REQUIRED_FOR_ADMINS", "false")
    with pytest.raises(ValidationError, match="TWO_STEP_REQUIRED_FOR_ADMINS=false"):
        Settings(_env_file=None)  # type: ignore[call-arg]

    monkeypatch.setenv("TWO_STEP_REQUIRED_FOR_ADMINS", "true")
    assert Settings(_env_file=None).two_step_required_for_admins  # type: ignore[call-arg]


@pytest.mark.parametrize("env", ["development", "test"])
def test_dev_and_test_may_turn_it_off(monkeypatch: pytest.MonkeyPatch, env: str) -> None:
    from cryptography.fernet import Fernet  # noqa: PLC0415

    monkeypatch.setenv("ENV", env)
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("TWO_STEP_REQUIRED_FOR_ADMINS", "false")
    assert not Settings(_env_file=None).two_step_required_for_admins  # type: ignore[call-arg]


def test_required_by_default() -> None:
    assert Settings.model_fields["two_step_required_for_admins"].default is True


async def test_group_admin_needs_two_step_for_the_audit_log_and_keys(
    sign_up: SignUp, clock: Clock
) -> None:
    owner = await sign_up("owner@example.com")
    gid = (await owner.post(GROUPS, json={"slug": "home"})).json()["id"]
    assert (await owner.put(f"{GROUPS}/active", json={"group_id": gid})).status_code == 200

    _needs_setup(await owner.get(f"{GROUPS}/{gid}/audit"))
    _needs_setup(await owner.get(f"{GROUPS}/{gid}/service-keys"))
    # The access summary lists them as held; the pages send the owner to set up.
    access = await owner.get("/api/v1/admin/access")
    assert access.status_code == 200, access.text
    assert {"audit.view", "service_keys.manage"} <= set(access.json()["group_permissions"])

    await _enable(owner, clock)
    assert (await owner.get(f"{GROUPS}/{gid}/audit")).status_code == 200
    assert (await owner.get(f"{GROUPS}/{gid}/service-keys")).status_code == 200
