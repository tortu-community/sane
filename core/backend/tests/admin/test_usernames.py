"""A person's username is shown in place of the email wherever Sane names someone."""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.auth.models import User

from .conftest import ADMIN, GROUPS, World


async def _set_username(db: AsyncSession, user_id: str, username: str) -> None:
    await db.execute(update(User).where(User.id == user_id).values(username=username))
    await db.commit()


async def test_me_answers_the_username(world: World, db_session: AsyncSession) -> None:
    me = (await world.ada.get("/api/v1/auth/me")).json()
    assert (me["username"], me["username_provisional"]) == ("ada", False)  # from sign-up
    await _set_username(db_session, world.ada_id, "ada-k")
    me = (await world.ada.get("/api/v1/auth/me")).json()
    assert (me["username"], me["email"]) == ("ada-k", "ada@example.com")


async def test_admin_users_show_search_and_sort_by_username(
    world: World, db_session: AsyncSession
) -> None:
    await _set_username(db_session, world.bob_id, "bobby")
    await _set_username(db_session, world.ada_id, "ada-k")

    resp = await world.root.get(f"{ADMIN}/users", params={"q": "BOBB"})
    [bob] = resp.json()["items"]
    assert (bob["email"], bob["username"]) == ("bob@example.com", "bobby")

    resp = await world.root.get(f"{ADMIN}/users", params={"sort": "username", "order": "asc"})
    names = [u["username"] for u in resp.json()["items"]]
    assert names == ["ada-k", "bobby", "cy-user", "dee", "root"]
    assert {u["username_provisional"] for u in resp.json()["items"]} == {False}

    detail = (await world.root.get(f"{ADMIN}/users/{world.bob_id}")).json()
    assert detail["username"] == "bobby"


async def test_audit_names_the_actor_by_username(world: World, db_session: AsyncSession) -> None:
    url = f"{ADMIN}/audit"
    approve = (await world.root.get(url)).json()["items"][0]
    # No display name: the label is the username from sign-up, never the email.
    assert (approve["actor_email"], approve["actor_name"]) == ("ada@example.com", "ada")

    await _set_username(db_session, world.ada_id, "ada-k")
    approve = (await world.root.get(url)).json()["items"][0]
    assert (approve["actor_email"], approve["actor_name"]) == ("ada@example.com", "ada-k")

    # A display name still comes first.
    assert (
        await world.ada.patch("/api/v1/auth/me", json={"display_name": "Ada Lovelace"})
    ).status_code == 200
    events = (await world.root.get(url, params={"action": "membership.approve"})).json()
    assert events["items"][0]["actor_name"] == "Ada Lovelace"

    # The actor filter takes a username too, ignoring case.
    resp = await world.root.get(url, params={"actor": "ADA-K", "action": "membership."})
    assert [e["action"] for e in resp.json()["items"]] == ["membership.approve"]

    # A group admin's audit page names the actor the same way.
    group_rows = (await world.ada.get(f"{GROUPS}/{world.home}/audit")).json()["items"]
    assert {e["actor_name"] for e in group_rows if e["actor_id"] == world.ada_id} == {
        "Ada Lovelace"
    }


async def test_members_and_join_requests_carry_the_name(
    world: World, db_session: AsyncSession
) -> None:
    await _set_username(db_session, world.bob_id, "bobby")

    members = (await world.ada.get(f"{GROUPS}/{world.home}/members")).json()
    by_email = {m["email"]: m for m in members}
    assert (by_email["bob@example.com"]["name"], by_email["bob@example.com"]["username"]) == (
        "bobby",
        "bobby",
    )
    assert (by_email["ada@example.com"]["name"], by_email["ada@example.com"]["username"]) == (
        "ada",
        "ada",
    )

    # Changing a role answers the same shape.
    resp = await world.ada.patch(
        f"{GROUPS}/{world.home}/members/{world.bob_id}", json={"role": "viewer"}
    )
    assert resp.status_code == 200, resp.text
    assert (resp.json()["name"], resp.json()["username"]) == ("bobby", "bobby")

    # A join request names the asker, and approving it answers the member.
    asked = await world.dee.post(f"{GROUPS}/join-requests", json={"slug": "home"})
    assert asked.status_code == 201, asked.text
    [pending] = (await world.ada.get(f"{GROUPS}/{world.home}/join-requests")).json()
    assert (pending["email"], pending["name"], pending["username"]) == (
        "dee@example.com",
        "dee",
        "dee",
    )
    approved = await world.ada.post(f"{GROUPS}/{world.home}/join-requests/{world.dee_id}/approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["name"] == "dee"


async def test_dev_config_names_who_turned_dev_tools_on(
    world: World, db_session: AsyncSession
) -> None:
    await _set_username(db_session, world.root_id, "root-admin")
    resp = await world.root.put("/api/v1/dev/config", json={"developer_tools_enabled": True})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["developer_tools_enabled_by_email"] == "root@example.com"
    assert body["developer_tools_enabled_by_name"] == "root-admin"
    body = (await world.root.get("/api/v1/dev/config")).json()
    assert body["developer_tools_enabled_by_name"] == "root-admin"


async def test_dev_config_without_anyone_names_no_one(world: World) -> None:
    body = (await world.root.get("/api/v1/dev/config")).json()
    assert body["developer_tools_enabled_by_email"] is None
    assert body["developer_tools_enabled_by_name"] is None
