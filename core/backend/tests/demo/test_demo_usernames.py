"""The demo users sign in with chosen usernames, so the one-click sign-in skips the username step."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.auth.models import User
from sane_core.demo.service import seed_demo


async def test_the_demo_users_have_chosen_names(db_session: AsyncSession, demo_on: None) -> None:
    await seed_demo(db_session)
    rows = await db_session.execute(
        select(User.username, User.username_provisional).order_by(User.username)
    )
    assert rows.all() == [("demo", False), ("demo2", False), ("demo3", False)]
