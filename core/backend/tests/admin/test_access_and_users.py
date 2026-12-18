"""The admin API: who sees which admin pages, and the users list (super admins)."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit.models import AuditEvent

from .conftest import ADMIN, GROUPS, World

SANE_PERMS = [
    "audit.view",
    "group.edit",
    "group.view",
    "members.invite",
    "members.manage",
    "members.view",
    "service_keys.manage",
]


async def _activate(client: AsyncClient, gid: str | None) -> None:
    resp = await client.put(f"{GROUPS}/active", json={"group_id": gid})
    assert resp.status_code == 200, resp.text


# -- /admin/access ---------------------------------------------------------------


async def test_access_needs_sign_in(client: AsyncClient) -> None:
    assert (await client.get(f"{ADMIN}/access")).status_code == 401


async def test_access_no_group(world: World) -> None:
    body = (await world.dee.get(f"{ADMIN}/access")).json()
    assert body == {
        "is_sane_admin": False,
        "active_group": None,
        "group_permissions": [],
        "registered_permissions": [],
        "roles": ["admin", "member", "viewer"],
    }


async def test_access_group_admin_and_member(world: World) -> None:
    await _activate(world.ada, world.home)
    body = (await world.ada.get(f"{ADMIN}/access")).json()
    assert body["active_group"] == {
        "id": world.home,
        "slug": "home",
        "display_name": None,
        "role": "admin",
    }
    assert body["group_permissions"] == SANE_PERMS
    assert body["registered_permissions"] == []

    await _activate(world.bob, world.home)
    body = (await world.bob.get(f"{ADMIN}/access")).json()
    assert body["active_group"]["role"] == "member"
    assert body["group_permissions"] == ["group.view", "members.view"]


async def test_access_super_admin(world: World) -> None:
    body = (await world.root.get(f"{ADMIN}/access")).json()
    assert body["is_sane_admin"] is True
    assert body["active_group"] is None
    assert body["registered_permissions"] == sorted([*SANE_PERMS, "helm.sync"])

    # A super admin may pick a group they aren't in; they hold everything there.
    await _activate(world.root, world.away)
    body = (await world.root.get(f"{ADMIN}/access")).json()
    assert body["active_group"]["role"] is None
    assert body["group_permissions"] == sorted([*SANE_PERMS, "helm.sync"])


async def test_access_after_leaving_the_active_group(world: World) -> None:
    await _activate(world.bob, world.home)
    assert (await world.ada.delete(f"{GROUPS}/{world.home}/members/{world.bob_id}")).status_code
    body = (await world.bob.get(f"{ADMIN}/access")).json()
    assert body["active_group"] is None
    assert body["group_permissions"] == []


# -- /admin/users ----------------------------------------------------------------


@pytest.mark.asvs("V8.2.1")
async def test_users_need_a_super_admin(client: AsyncClient, world: World) -> None:
    assert (await client.get(f"{ADMIN}/users")).status_code == 401
    for who in (world.ada, world.bob, world.dee):
        resp = await who.get(f"{ADMIN}/users")
        assert resp.status_code == 403
        assert resp.json()["error"] == "admin_required"
    assert (await world.ada.get(f"{ADMIN}/users/{world.bob_id}")).status_code == 403
    assert (await world.ada.delete(f"{ADMIN}/users/{world.bob_id}")).status_code == 403


async def test_users_list_search_sort_page(world: World) -> None:
    body = (await world.root.get(f"{ADMIN}/users")).json()
    assert body["total"] == 5
    assert (body["limit"], body["offset"]) == (25, 0)
    first = body["items"][0]
    assert set(first) == {
        "id",
        "email",
        "display_name",
        "username",
        "username_provisional",
        "is_sane_admin",
        "created_at",
        "deleted_at",
        "picture_url",
        "picture_small_url",
    }
    assert first["picture_url"] is None

    resp = await world.root.get(f"{ADMIN}/users", params={"sort": "email", "order": "asc"})
    emails = [u["email"] for u in resp.json()["items"]]
    assert emails == sorted(emails)
    resp = await world.root.get(f"{ADMIN}/users", params={"sort": "email", "order": "desc"})
    assert [u["email"] for u in resp.json()["items"]] == sorted(emails, reverse=True)

    resp = await world.root.get(f"{ADMIN}/users", params={"q": "ADA@"})
    assert [u["email"] for u in resp.json()["items"]] == ["ada@example.com"]
    # LIKE wildcards are matched literally.
    resp = await world.root.get(f"{ADMIN}/users", params={"q": "%"})
    assert resp.json()["total"] == 0

    resp = await world.root.get(
        f"{ADMIN}/users", params={"sort": "email", "order": "asc", "limit": 2, "offset": 2}
    )
    page = resp.json()
    assert page["total"] == 5
    assert [u["email"] for u in page["items"]] == emails[2:4]

    resp = await world.root.get(f"{ADMIN}/users", params={"sort": "is_sane_admin"})
    assert resp.json()["items"][0]["email"] == "root@example.com"


async def test_users_search_by_display_name(world: World) -> None:
    resp = await world.ada.patch("/api/v1/auth/me", json={"display_name": "Ada Lovelace"})
    assert resp.status_code == 200
    resp = await world.root.get(f"{ADMIN}/users", params={"q": "lovelace"})
    assert [u["display_name"] for u in resp.json()["items"]] == ["Ada Lovelace"]
    resp = await world.root.get(f"{ADMIN}/users", params={"sort": "display_name", "order": "asc"})
    # Users with no display name sort after those with one.
    assert resp.json()["items"][0]["display_name"] == "Ada Lovelace"


async def test_users_page_limits(world: World) -> None:
    for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"sort": "password"}):
        assert (await world.root.get(f"{ADMIN}/users", params=params)).status_code == 422


async def test_user_detail_shows_groups(world: World) -> None:
    resp = await world.root.get(f"{ADMIN}/users/{world.bob_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["email"] == "bob@example.com"
    assert [(g["slug"], g["role"], g["status"]) for g in body["groups"]] == [
        ("home", "member", "approved")
    ]
    assert (await world.root.get(f"{ADMIN}/users/nobody")).status_code == 404


async def test_soft_delete_user(world: World, db_session: AsyncSession) -> None:
    resp = await world.root.delete(f"{ADMIN}/users/{world.bob_id}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["deleted_at"] is not None

    # Bob's session ended; his membership row is kept.
    assert (await world.bob.get("/api/v1/auth/me")).status_code == 401
    detail = (await world.root.get(f"{ADMIN}/users/{world.bob_id}")).json()
    assert detail["deleted_at"] is not None
    assert [g["slug"] for g in detail["groups"]] == ["home"]

    # Deleting again changes nothing and isn't audited twice.
    assert (await world.root.delete(f"{ADMIN}/users/{world.bob_id}")).status_code == 200
    rows = (
        await db_session.execute(select(AuditEvent).where(AuditEvent.action == "user.delete"))
    ).scalars()
    events = list(rows)
    assert [(e.actor_id, e.target_id) for e in events] == [(world.root_id, world.bob_id)]

    for status, ids in (("deleted", ["bob@example.com"]), ("active", None)):
        resp = await world.root.get(f"{ADMIN}/users", params={"status": status})
        emails = [u["email"] for u in resp.json()["items"]]
        if ids is None:
            assert "bob@example.com" not in emails
            assert len(emails) == 4
        else:
            assert emails == ids


async def test_cannot_delete_self_or_unknown(world: World) -> None:
    resp = await world.root.delete(f"{ADMIN}/users/{world.root_id}")
    assert resp.status_code == 409
    assert resp.json()["error"] == "cannot_delete_self"
    assert (await world.root.delete(f"{ADMIN}/users/nobody")).status_code == 404
