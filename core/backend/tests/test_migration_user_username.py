"""The username migration gives every existing user a provisional name, unique ignoring case."""

from __future__ import annotations

import importlib.util
import re

import asyncpg
import pytest

from tests.test_migration_app_type import BACKEND, _alembic, _columns, _execute, _rows

BEFORE = "4d2a8f6c1e39"
AFTER = "8589dd14ab21"
PROVISIONAL = re.compile(r"user-[0-9a-f]{8}")


def _migration():
    path = next((BACKEND / "sane_core/alembic/versions").glob(f"*_{AFTER}_*.py"))
    spec = importlib.util.spec_from_file_location("username_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _add_user(db: str, user_id: str, email: str) -> None:
    await _execute(
        db,
        "INSERT INTO sane.users (id, email, is_sane_admin, created_at, updated_at) "
        "VALUES ($1, $2, false, now(), now())",
        user_id,
        email,
    )


async def test_existing_users_get_provisional_usernames(empty_database_url: str) -> None:
    db = empty_database_url
    _alembic(db, "upgrade", BEFORE)
    for n in range(25):
        await _add_user(db, f"u{n:02d}", f"person{n}@example.com")

    _alembic(db, "upgrade", AFTER)
    assert {"username", "username_provisional"} <= await _columns(db, "users", "sane")
    rows = await _rows(db, "SELECT email, username, username_provisional FROM sane.users")
    assert len(rows) == 25
    for email, username, provisional in rows:
        assert PROVISIONAL.fullmatch(username), username
        assert email.split("@")[0] not in username  # nothing from the email
        assert provisional is True
    assert len({username for _e, username, _p in rows}) == 25

    # From now on a username is required, and unique ignoring case.
    with pytest.raises(asyncpg.NotNullViolationError):
        await _add_user(db, "nameless", "nameless@example.com")
    await _execute(
        db,
        "INSERT INTO sane.users (id, email, username, is_sane_admin, created_at, updated_at) "
        "VALUES ('pat', 'pat@example.com', 'Pat', false, now(), now())",
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(
            db,
            "INSERT INTO sane.users (id, email, username, is_sane_admin, created_at, updated_at) "
            "VALUES ('pat2', 'pat2@example.com', 'pAT', false, now(), now())",
        )
    # A new row that names no flag is not provisional.
    assert await _rows(db, "SELECT username_provisional FROM sane.users WHERE id = 'pat'") == [
        (False,)
    ]

    _alembic(db, "downgrade", BEFORE)
    assert not {"username", "username_provisional"} & await _columns(db, "users", "sane")
    assert len(await _rows(db, "SELECT email FROM sane.users")) == 26


async def test_upgrade_with_no_users(empty_database_url: str) -> None:
    db = empty_database_url
    _alembic(db, "upgrade", BEFORE)
    _alembic(db, "upgrade", AFTER)
    assert await _rows(db, "SELECT count(*) FROM sane.users") == [(0,)]


async def test_names_two_rows_share_are_drawn_again(empty_database_url: str) -> None:
    """The backfill's second pass: no two rows keep a name, whatever the draw gave."""
    db = empty_database_url
    _alembic(db, "upgrade", AFTER)
    await _execute(db, "DROP INDEX sane.uq_users_username_lower")
    for n, name in enumerate(["same", "SAME", "Same", "other"]):
        await _execute(
            db,
            "INSERT INTO sane.users (id, email, username, is_sane_admin, created_at, updated_at) "
            "VALUES ($1, $2, $3, false, now(), now())",
            f"u{n}",
            f"u{n}@example.com",
            name,
        )

    await _execute(db, _migration().REDRAW_SHARED_NAMES)

    rows = dict(await _rows(db, "SELECT id, username FROM sane.users"))
    assert rows["u0"] == "same"  # the first of a shared name keeps it
    assert rows["u3"] == "other"
    assert PROVISIONAL.fullmatch(rows["u1"]) and PROVISIONAL.fullmatch(rows["u2"])
    assert len({name.lower() for name in rows.values()}) == 4
