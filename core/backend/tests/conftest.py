"""Pytest fixtures — a fresh Postgres database per test.

Tests run on Postgres, like every Sane app. The server comes from
``TEST_DATABASE_URL`` (default: ``postgres:postgres@localhost:5432/sane_test``).
Per KICKOFF §Testing: 'Fresh DB per test via fixture — no shared state.'

How it stays fast: once per session the schema is built into a template
database (``<name>_tpl_<pid>``). A test that asks for ``db_engine`` gets its own
database cloned from that template (``CREATE DATABASE ... TEMPLATE ...``) and
``DATABASE_URL`` pointing at it, so Sane's own engine and the test's engine see
the same rows. The clone is dropped after the test. Clone plus drop costs about
0.1-0.15s a test on a local server (a worker thread that cloned ahead was
measured slower, so it isn't used).
Tests that never ask for a database use the plain ``<name>`` database, which
holds no tables.

Every database this harness creates or drops is named after the
``TEST_DATABASE_URL`` database, and ``DATABASE_URL`` is always set to it here,
so a suite run never touches a development or production database.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# CRITICAL: Set test env BEFORE any import from `app.*` fires.
#
# `sane_core.main` runs `app = create_app()` at module import time, which calls
# `get_settings()` and validates that SECRET_KEY is present. If we let that
# happen before these env vars are set, import-time validation fails and
# every test breaks.
#
# setdefault means a caller passing explicit env vars still wins.
# ---------------------------------------------------------------------------
import os

os.environ.setdefault("ENV", "test")
os.environ.setdefault("DEBUG", "false")
os.environ.setdefault("SECRET_KEY", "a" * 64)
os.environ.setdefault(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:5432/sane_test",
)
# Not setdefault: the harness creates and drops databases, so the suite must
# never pick up a DATABASE_URL meant for a real database.
os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
os.environ.setdefault("ALLOWED_ORIGINS", "http://localhost:3000")
# Disable the registry health poller during tests — the lifespan would
# otherwise spawn a background task that hits the real DB.
os.environ.setdefault("REGISTRY_HEALTH_INTERVAL_SECONDS", "0")
# Same for the translation-override reload loop.
os.environ.setdefault("I18N_OVERRIDES_REFRESH_SECONDS", "0")
# Registry tests use made-up *.example.com hosts behind httpx.MockTransport;
# skip the DNS-based private-address check so they never need real DNS. The
# SSRF tests turn it back on explicitly.
os.environ.setdefault("REGISTRY_ALLOW_PRIVATE_URLS", "true")
# AI is opt-in (off in a default install). The suite turns it on so the
# Design Agent loads and its tests run; tests/plugins/test_ai_opt_in.py
# boots without it.
os.environ.setdefault("SANE_MODEL_PROVIDER", "anthropic")

# Auth-providers feature: keep test defaults quiet. Each method-flag tests
# its own behavior by setting AUTH_*_ENABLED + credentials explicitly. The
# baseline here keeps password on (no creds required) and turns OAuth +
# magic-link off so Settings() doesn't emit RuntimeWarnings that pytest
# (filterwarnings = ["error"]) would promote to failures.
os.environ.setdefault("AUTH_PASSWORD_ENABLED", "true")
os.environ.setdefault("AUTH_GOOGLE_ENABLED", "false")
os.environ.setdefault("AUTH_MICROSOFT_ENABLED", "false")
os.environ.setdefault("AUTH_MAGIC_LINK_ENABLED", "false")

import asyncio
import contextlib
import uuid
from collections.abc import AsyncGenerator, Iterator

import asyncpg
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from sane_core.auth import two_step
from sane_core.config import get_settings
from sane_core.database import SANE_SCHEMA, Base, get_db, reset_engine
from sane_core.main import create_app
from sane_core.security import reset_rate_limits

# The asvs marker and the fixtures of the ASVS checks (docs/ASVS_Tests.md).
# Loaded here rather than with -p so coverage measures it like the rest.
pytest_plugins = ["sane_core.testing.asvs"]

# The real rule, kept before the suite-wide override below replaces it.
_ADMINS_MUST_USE_TWO_STEP = two_step.admins_must_use_two_step


@pytest.fixture(autouse=True)
def _admins_without_two_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """Most tests use admins without two-step sign-in, so the rule is off here.

    It is switched off in code rather than with TWO_STEP_REQUIRED_FOR_ADMINS,
    because production Settings refuse that variable and many tests build
    production Settings. Tests of the rule use ``admins_need_two_step``.
    """
    monkeypatch.setattr(two_step, "admins_must_use_two_step", lambda: False)


@pytest.fixture
def admins_need_two_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the real rule back, with TWO_STEP_REQUIRED_FOR_ADMINS on."""
    monkeypatch.setattr(two_step, "admins_must_use_two_step", _ADMINS_MUST_USE_TWO_STEP)
    monkeypatch.setenv("TWO_STEP_REQUIRED_FOR_ADMINS", "true")
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> AsyncGenerator[None, None]:
    """Clear Settings cache around every test so per-test env overrides apply."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _reset_app_rate_limits() -> AsyncGenerator[None, None]:
    """Start every test with empty rate-limit counters (memory storage)."""
    reset_rate_limits()
    yield
    reset_rate_limits()


# -----------------------------------------------------------------------------
# Postgres databases: one template per session, one clone per test
# -----------------------------------------------------------------------------

TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
_BASE_URL: URL = make_url(TEST_DATABASE_URL)
_BASE_NAME: str = _BASE_URL.database or "sane_test"
_TEMPLATE_NAME = f"{_BASE_NAME}_tpl_{os.getpid()}"


def _asyncpg_dsn(database: str) -> str:
    """A plain asyncpg DSN for ``database`` on the test server."""
    url = _BASE_URL.set(drivername="postgresql", database=database)
    return url.render_as_string(hide_password=False)


def database_url(database: str) -> str:
    """The SQLAlchemy URL of ``database`` on the test server."""
    return _BASE_URL.set(database=database).render_as_string(hide_password=False)


async def _admin(sql: str) -> None:
    """Run one statement on the server's ``postgres`` database (autocommit)."""
    conn = await asyncpg.connect(_asyncpg_dsn("postgres"))
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


async def create_database(template: str | None = None) -> str:
    """Create a uniquely named test database, empty or cloned from ``template``."""
    name = f"{_BASE_NAME}_{uuid.uuid4().hex[:12]}"
    clause = f' TEMPLATE "{template}"' if template else ""
    await _admin(f'CREATE DATABASE "{name}"{clause}')
    return name


async def drop_database(name: str) -> None:
    """Drop a test database, closing anything still connected to it."""
    await _admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


async def _build_template() -> None:
    # The plain database is DATABASE_URL for tests that ask for no database.
    with contextlib.suppress(asyncpg.DuplicateDatabaseError):
        await _admin(f'CREATE DATABASE "{_BASE_NAME}"')
    await drop_database(_TEMPLATE_NAME)
    await _admin(f'CREATE DATABASE "{_TEMPLATE_NAME}"')
    engine = create_async_engine(database_url(_TEMPLATE_NAME), poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{SANE_SCHEMA}"'))
            await conn.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def _template_database() -> Iterator[str]:
    """Build the schema once into a template database; drop it at the end.

    Every model is registered by now: test modules (and their models, such as
    the tenancy suite's ``ScopedThing``) are imported during collection.
    """
    asyncio.run(_build_template())
    yield _TEMPLATE_NAME
    asyncio.run(drop_database(_TEMPLATE_NAME))


@pytest.fixture
async def db_engine(_template_database: str, monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator:
    """Return an async engine on a fresh database cloned from the template.

    ``DATABASE_URL`` points at the same database for the test's duration, so
    code that uses Sane's own engine (the tenancy firewall, CLI helpers) sees
    the rows the test writes.
    """
    name = await create_database(template=_template_database)
    url = database_url(name)
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    await reset_engine()
    engine = create_async_engine(url)
    try:
        yield engine
    finally:
        await engine.dispose()
        await reset_engine()
        await drop_database(name)


@pytest.fixture
async def empty_database_url() -> AsyncGenerator[str, None]:
    """The URL of a fresh, empty database (for migration tests), dropped after."""
    name = await create_database()
    try:
        yield database_url(name)
    finally:
        await drop_database(name)


@pytest.fixture
async def db_session(db_engine) -> AsyncGenerator[AsyncSession, None]:
    """Return an async session bound to the per-test engine."""
    sessionmaker = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with sessionmaker() as session:
        yield session


@pytest.fixture
async def app(db_engine):
    """FastAPI app with DB dependency overridden to the per-test engine."""
    sessionmaker = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)

    async def _get_test_db() -> AsyncGenerator[AsyncSession, None]:
        async with sessionmaker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    fastapi_app = create_app()
    fastapi_app.dependency_overrides[get_db] = _get_test_db
    yield fastapi_app
    fastapi_app.dependency_overrides.clear()
    await reset_engine()


@pytest.fixture
async def client(app) -> AsyncGenerator[AsyncClient, None]:
    """Async HTTP client bound to the test app."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
def asvs_app(app):
    """The ASVS checks (``tests/test_asvs.py``) run against the suite's app."""
    return app


@pytest.fixture
def fake_blog_plugins(tmp_path):
    """Boot the plugin host with the test-only publish/aggregate fulfillers.

    The real ``sane-plugin-publish`` / ``sane-plugin-aggregate`` packages
    were never built; ``tests.fakes.blog`` stands in for them, loaded
    through the real loader (pin gate, registry, socket host). Host state
    is restored afterwards. Yields the loader's status rows.
    """
    from tests.fakes.blog import (  # noqa: PLC0415 — keep the fakes out of unrelated tests
        load_with_fake_blog_plugins,
        preserved_host_state,
    )

    with preserved_host_state():
        yield load_with_fake_blog_plugins(tmp_path)
