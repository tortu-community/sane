# SPDX-License-Identifier: Apache-2.0
"""OWASP ASVS 5.0 Level 1 checks over HTTP, as a pytest plugin.

Sane's own test run uses this plugin, and an app built on Sane can run the
same checks against itself. ``core/docs/ASVS_Tests.md`` has the how-to.

This module imports pytest and pytest-asyncio, which are test dependencies
only: load it from a test run (``pytest_plugins = ["sane_core.testing.asvs"]``
in the top ``conftest.py``, or ``-p sane_core.testing.asvs``), never from app
code. Sane imports nothing from here at run time.

What the plugin gives a test run:

* the ``asvs`` marker, ``@pytest.mark.asvs("V7.4.1", ...)``, which names the
  ASVS requirements a test checks (select them with ``-m asvs``);
* the fixtures below, which the checks in :mod:`sane_core.testing.asvs.checks`
  use. ``asvs_app`` is the one an app overrides with its own app.

The checks themselves are collected only where a test module imports them::

    # tests/test_asvs.py
    from sane_core.testing.asvs.checks import *  # noqa: F403

They need an app on a migrated database with password sign-up on and open;
checks that need sign-up skip, with the reason, when it is off or closed.
"""

from __future__ import annotations

import re
import secrets
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

__all__ = [
    "ASVS_BASE_URL",
    "REGISTER",
    "Account",
    "asvs_allowed_origin",
    "asvs_app",
    "asvs_client",
    "asvs_session_cookie",
    "asvs_sign_up",
]

ASVS_BASE_URL = "http://test"
REGISTER = "/api/v1/auth/register"

# ASVS 5.0 requirement ids: chapter.section.requirement, as in "V6.2.1".
_ASVS_ID = re.compile(r"V\d{1,2}\.\d{1,2}\.\d{1,2}")


def pytest_configure(config: pytest.Config) -> None:
    """Register the ``asvs`` marker (the suite runs with ``--strict-markers``)."""
    config.addinivalue_line(
        "markers",
        "asvs(*ids): the OWASP ASVS 5.0 requirements this test checks, e.g. asvs('V7.4.1').",
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Refuse an ``asvs`` marker without ids or with an id that isn't one."""
    for item in items:
        for mark in item.iter_markers(name="asvs"):
            bad = [a for a in mark.args if not (isinstance(a, str) and _ASVS_ID.fullmatch(a))]
            if not mark.args or bad or mark.kwargs:
                msg = f"{item.nodeid}: asvs marker needs ids like 'V6.2.1', got {mark.args!r}"
                raise pytest.UsageError(msg)


class _NoCookies(DefaultCookiePolicy):
    """A cookie policy that keeps nothing: each check sends its cookie itself."""

    def set_ok(self, cookie: Any, request: Any) -> bool:
        return False


@pytest_asyncio.fixture
async def asvs_app() -> AsyncIterator[Any]:
    """The ASGI app under test. Override this fixture in your own conftest.py.

    The default is Sane's own app from ``create_sane_app()``, on the database
    ``DATABASE_URL`` names, which must be migrated
    (``python -m sane_core.cli db upgrade``). Its database engine is closed
    after each check, since each check runs in its own event loop. Sane's
    own suite overrides this with an app on a fresh test database.
    """
    # Imported here: sane_core.main reads the settings when it is imported.
    from sane_core.database import reset_engine  # noqa: PLC0415
    from sane_core.main import create_sane_app  # noqa: PLC0415

    await reset_engine()
    yield create_sane_app()
    await reset_engine()


@pytest_asyncio.fixture
async def asvs_client(asvs_app: Any) -> AsyncIterator[AsyncClient]:
    """An HTTP client on ``asvs_app`` that keeps no cookies.

    Rate-limit counters are cleared before and after, so one check's
    sign-ups and failed sign-ins don't count against the next.
    """
    from sane_core.security import reset_rate_limits  # noqa: PLC0415

    reset_rate_limits()
    transport = ASGITransport(app=asvs_app)
    jar = CookieJar(policy=_NoCookies())
    async with AsyncClient(transport=transport, base_url=ASVS_BASE_URL, cookies=jar) as client:
        yield client
    reset_rate_limits()


@pytest.fixture
def asvs_session_cookie() -> str:
    """The name of the session cookie (``sane_session``)."""
    from sane_core.auth.deps import SESSION_COOKIE_NAME  # noqa: PLC0415

    return SESSION_COOKIE_NAME


@pytest.fixture
def asvs_allowed_origin() -> str:
    """The first of ``ALLOWED_ORIGINS``: an origin the app trusts."""
    from sane_core.config import get_settings  # noqa: PLC0415

    origins = get_settings().cors_origins
    if not origins:
        pytest.skip("ALLOWED_ORIGINS is empty, so no origin is trusted")
    return origins[0]


@dataclass(frozen=True)
class Account:
    """A person the checks signed up: their email, password and session token."""

    email: str
    password: str
    session: str


@pytest.fixture
def asvs_sign_up(
    asvs_client: AsyncClient, asvs_session_cookie: str
) -> Callable[..., Awaitable[Account]]:
    """Return ``sign_up(password=None)``: a new account by password sign-up.

    Skips the check when password sign-up is off (404) or sign-ups are
    closed (403, ``SIGNUP_MODE``); override this fixture to make accounts
    another way.
    """

    async def sign_up(password: str | None = None) -> Account:
        local = f"asvs-{uuid.uuid4().hex[:12]}"
        email = f"{local}@example.com"
        password = password if password is not None else secrets.token_urlsafe(18)
        resp = await asvs_client.post(
            REGISTER, json={"email": email, "username": local, "password": password}
        )
        if resp.status_code == 404:
            pytest.skip("password sign-up is off (AUTH_PASSWORD_ENABLED=false)")
        if resp.status_code == 403:
            pytest.skip(f"sign-ups are closed ({resp.json().get('error')})")
        assert resp.status_code == 201, resp.text
        token = resp.cookies.get(asvs_session_cookie)
        assert token, "sign-up set no session cookie"
        return Account(email=email, password=password, session=token)

    return sign_up
