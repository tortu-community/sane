"""Alembic tracks: Sane's tables in ``sane``, an app's in its own schema.

Covers the move migration (``68c07f783a8b``), an install whose version table
still sits in ``public``, and an app's own track run with
``sane_core.migrations.run_track``. Steps that exercise ``sane_core``'s
track code run Alembic in this process (so they count for coverage); the
setup steps use the subprocess helper the other migration tests share.
"""

from __future__ import annotations

import asyncio
import io
import shutil
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import make_url

from sane_core.config import get_settings
from sane_core.migrations import (
    SANE_SCRIPT_LOCATION,
    SchemaNameError,
    run_track,
    sane_config,
    schema_metadata,
)
from tests.fakes import demo_app
from tests.test_migration_app_type import (
    _alembic,
    _execute,
    _insert_filled,
    _rows,
    _tables,
)

BEFORE, MOVE = "e9f0a1b2c3d4", "68c07f783a8b"
# Sane's newest revision: later migrations chain on after the move.
HEAD = ScriptDirectory.from_config(sane_config()).get_current_head()


def _sane_config(buffer: io.StringIO | None = None) -> Config:
    """Sane's own track, run in this process (no ini file, so logging is left alone)."""
    config = sane_config()
    if buffer:
        config.output_buffer = buffer
    return config


# Where ``upgrade head`` ends: the move or any later migration on Sane's track.
HEAD = ScriptDirectory.from_config(_sane_config()).get_current_head()


@pytest.fixture
def use_database(monkeypatch: pytest.MonkeyPatch):
    """Point Sane's settings (which the tracks read) at a test database."""

    def use(url: str) -> None:
        monkeypatch.setenv("DATABASE_URL", url)
        get_settings.cache_clear()

    return use


async def _in_process(step, *args, **kwargs):
    """Run an Alembic command here, on a worker thread (the tracks call asyncio.run)."""
    return await asyncio.to_thread(step, *args, **kwargs)


async def _version(db: str, schema: str) -> list[tuple]:
    return await _rows(db, f"SELECT version_num FROM {schema}.alembic_version")  # noqa: S608


# ---------------------------------------------------------------------------
# Sane's track
# ---------------------------------------------------------------------------


async def test_move_puts_tables_in_sane_and_back(empty_database_url: str, use_database) -> None:
    db = empty_database_url
    use_database(db)
    await _in_process(command.upgrade, _sane_config(), BEFORE)  # a fresh database: nothing to adopt
    await _insert_filled(db, "users", {"id": "u1", "email": "a@example.com"})
    await _insert_filled(db, "sessions", {"id": "s1", "user_id": "u1"})
    public_before = await _tables(db)

    _alembic(db, "upgrade", MOVE)
    assert await _tables(db) == set()
    assert await _tables(db, "sane") == public_before | {"alembic_version"}
    assert await _rows(db, "SELECT email FROM sane.users") == [("a@example.com",)]
    # Foreign keys followed their tables: deleting the user cascades.
    await _execute(db, "DELETE FROM sane.users")
    assert await _rows(db, "SELECT id FROM sane.sessions") == []
    assert await _version(db, "sane") == [(MOVE,)]

    _alembic(db, "downgrade", BEFORE)
    assert await _tables(db) == public_before
    assert await _tables(db, "sane") == {"alembic_version"}
    assert await _version(db, "sane") == [(BEFORE,)]


async def test_install_with_public_version_table_upgrades(
    empty_database_url: str, use_database
) -> None:
    """An install from before the move kept ``alembic_version`` in ``public``."""
    db = empty_database_url
    _alembic(db, "upgrade", BEFORE)
    await _insert_filled(db, "users", {"id": "u1", "email": "a@example.com"})
    # Make it look exactly like an older install: no sane schema at all.
    await _execute(db, "ALTER TABLE sane.alembic_version SET SCHEMA public")
    await _execute(db, "DROP SCHEMA sane")

    use_database(db)
    await _in_process(command.upgrade, _sane_config(), "head")

    assert "alembic_version" not in await _tables(db)
    assert await _tables(db) == set()
    assert await _version(db, "sane") == [(HEAD,)]
    assert await _rows(db, "SELECT email FROM sane.users") == [("a@example.com",)]


async def test_an_apps_public_version_table_is_left_alone(
    empty_database_url: str, use_database
) -> None:
    """A ``public.alembic_version`` holding other revisions is not Sane's to take."""
    db = empty_database_url
    await _execute(db, "CREATE TABLE public.alembic_version (version_num varchar(32) PRIMARY KEY)")
    await _execute(db, "INSERT INTO public.alembic_version VALUES ('0a99app')")

    use_database(db)
    await _in_process(command.upgrade, _sane_config(), "head")
    # A second run finds the sane version table already there and leaves it.
    await _in_process(command.upgrade, _sane_config(), "head")

    assert await _version(db, "public") == [("0a99app",)]
    assert await _version(db, "sane") == [(HEAD,)]
    assert await _tables(db) == {"alembic_version"}


def test_sane_track_offline_emits_schema_and_version_table() -> None:
    buffer = io.StringIO()
    command.upgrade(_sane_config(buffer), f"{BEFORE}:head", sql=True)
    sql = buffer.getvalue()
    assert 'CREATE SCHEMA IF NOT EXISTS "sane"' in sql
    assert "ALTER TABLE public.users SET SCHEMA sane" in sql
    assert f"UPDATE sane.alembic_version SET version_num='{MOVE}'" in sql  # noqa: S608


# ---------------------------------------------------------------------------
# An app's track
# ---------------------------------------------------------------------------

_APP_ENV = """\
from sane_core.migrations import run_track
from tests.fakes.demo_app import SCHEMA, metadata

run_track(schema=SCHEMA, target_metadata=metadata)
"""


def _app_config(tmp_path: Path, buffer: io.StringIO | None = None) -> Config:
    """A scaffolded app's Alembic folder whose env.py is three lines."""
    folder = tmp_path / "alembic"
    if not folder.exists():
        (folder / "versions").mkdir(parents=True)
        (folder / "env.py").write_text(_APP_ENV)
        shutil.copy(SANE_SCRIPT_LOCATION / "script.py.mako", folder / "script.py.mako")
    config = Config(output_buffer=buffer) if buffer else Config()
    config.set_main_option("script_location", str(folder))
    return config


async def test_app_track_runs_in_its_own_schema(
    empty_database_url: str, use_database, tmp_path: Path
) -> None:
    db = empty_database_url
    _alembic(db, "upgrade", "head")  # Sane's track first: the app's keys point into it
    sane_tables = await _tables(db, "sane")
    use_database(db)
    config = _app_config(tmp_path)

    # Autogenerate sees only the app's table: nothing of Sane's to drop or add.
    script = await _in_process(
        command.revision, config, message="notes", autogenerate=True, rev_id="d0001"
    )
    source = await asyncio.to_thread(Path(script.path).read_text)
    assert "schema='demo'" in source
    assert "'sane.users.id'" in source
    assert "'sane.tenants.id'" in source
    upgrade = source.split("def downgrade")[0]
    assert upgrade.count("op.create_table(") == 1
    assert "op.create_table('notes'" in upgrade
    assert "drop_" not in upgrade
    assert "alter_" not in upgrade

    await _in_process(command.upgrade, config, "head")
    assert await _tables(db, "demo") == {"notes", "alembic_version"}
    assert await _version(db, "demo") == [("d0001",)]
    assert await _version(db, "sane") == [(HEAD,)]
    assert await _tables(db, "sane") == sane_tables
    await _in_process(command.check, config)  # the app's models and migrations agree

    # The keys are real: a note needs an existing user and group.
    await _execute(
        db,
        "INSERT INTO sane.users (id, email, username, is_sane_admin, created_at, updated_at) "
        "VALUES ('u1', 'a@example.com', 'ada', false, now(), now())",
    )
    await _execute(
        db,
        "INSERT INTO sane.tenants (id, slug, created_at, updated_at) "
        "VALUES ('t1', 'acme', now(), now())",
    )
    await _execute(
        db,
        "INSERT INTO demo.notes (id, tenant_id, persona_id, owner_id, body) "
        "VALUES ('n1', 't1', 'p', 'u1', 'hi')",
    )
    await _execute(db, "DELETE FROM sane.users WHERE id = 'u1'")
    assert await _rows(db, "SELECT id FROM demo.notes") == []

    await _in_process(command.downgrade, config, "base")
    assert await _tables(db, "demo") == {"alembic_version"}
    assert await _tables(db, "sane") == sane_tables


async def test_app_track_compares_its_schema_when_it_is_the_default(
    empty_database_url: str, use_database, tmp_path: Path
) -> None:
    """A schema named like the database user is Postgres's default ("$user").

    Alembic compares the default schema as "no schema", so a track whose
    schema was the default would see its own tables as missing. Tracks
    connect with ``search_path = public`` so that never happens.
    """
    db = empty_database_url
    _alembic(db, "upgrade", "head")
    use_database(db)
    config = _app_config(tmp_path)
    await _in_process(command.revision, config, message="notes", autogenerate=True, rev_id="d0001")
    await _in_process(command.upgrade, config, "head")

    # As if the database user were named "demo": "$user" puts demo first.
    name = make_url(db).database
    await _execute(db, f'ALTER DATABASE "{name}" SET search_path TO demo, public')
    assert await _rows(db, "SELECT current_schema()") == [("demo",)]

    await _in_process(command.check, config)  # no tables seen as missing
    await _in_process(command.upgrade, config, "head")  # and nothing to do


def test_app_track_offline_emits_its_schema(tmp_path: Path) -> None:
    buffer = io.StringIO()
    config = _app_config(tmp_path, buffer)
    (tmp_path / "alembic" / "versions" / "d0001_start.py").write_text(
        'revision = "d0001"\ndown_revision = None\n\n'
        "def upgrade():\n    pass\n\n\ndef downgrade():\n    pass\n"
    )
    command.upgrade(config, "head", sql=True)
    sql = buffer.getvalue()
    assert 'CREATE SCHEMA IF NOT EXISTS "demo"' in sql
    assert "CREATE TABLE demo.alembic_version" in sql


async def test_app_metadata_creates_tables_beside_sanes(db_engine) -> None:
    """``create_all`` on an app's metadata (as its tests do) keys into ``sane``."""
    async with db_engine.begin() as conn:
        await conn.execute(text('CREATE SCHEMA "demo"'))
        await conn.run_sync(demo_app.metadata.create_all)
        rows = await conn.execute(
            text(
                "SELECT ccu.table_schema, ccu.table_name FROM information_schema"
                ".table_constraints tc JOIN information_schema.constraint_column_usage ccu "
                "USING (constraint_name, constraint_schema) "
                "WHERE tc.table_schema = 'demo' AND tc.constraint_type = 'FOREIGN KEY'"
            )
        )
        assert set(rows.all()) == {("sane", "users"), ("sane", "tenants")}


@pytest.mark.parametrize("name", ["sane", "public", "information_schema", "pg_temp", "Bad", "1x"])
def test_reserved_or_bad_schema_names_are_refused(name: str) -> None:
    with pytest.raises(SchemaNameError):
        schema_metadata(name)
    with pytest.raises(SchemaNameError):
        run_track(schema=name, target_metadata=None)
