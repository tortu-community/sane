"""The translations API: public messages and admin-only overrides."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sane_core import main as main_module
from sane_core.audit.models import AuditEvent
from sane_core.auth.models import User
from sane_core.config import get_settings
from sane_core.i18n import catalog
from sane_core.i18n.models import TranslationOverride
from sane_core.i18n.service import load_overrides, run_override_refresh_loop
from sane_core.main import lifespan
from tests.usernames import username_for

PASSWORD = "correct-horse-battery-staple"
API = "/api/v1/i18n"

SignUp = Callable[..., Awaitable[AsyncClient]]


@pytest.fixture
async def sign_up(app, db_session: AsyncSession) -> AsyncGenerator[SignUp, None]:
    """``await sign_up(email, admin=False)`` -> a client signed in as a new user."""
    clients: list[AsyncClient] = []

    async def _sign_up(email: str, *, admin: bool = False) -> AsyncClient:
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        clients.append(client)
        resp = await client.post(
            "/api/v1/auth/register",
            json={"email": email, "username": username_for(email), "password": PASSWORD},
        )
        assert resp.status_code == 201, resp.text
        if admin:
            await db_session.execute(
                update(User).where(User.email == email).values(is_sane_admin=True)
            )
            await db_session.commit()
        return client

    yield _sign_up
    for client in clients:
        await client.aclose()


# -- public messages --------------------------------------------------------------


async def test_messages_give_role_and_permission_names(client: AsyncClient) -> None:
    resp = await client.get(f"{API}/messages", params={"locale": "es-mx"})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["locale"], body["language"]) == ("es-MX", "es")
    assert body["languages"] == ["en", "es", "fr"]
    assert body["machine_translated"] is True
    assert body["messages"]["sane.role.admin"] == "Administrador"
    assert body["messages"]["sane.permission.members.invite"] == "Invitar a personas"


async def test_messages_follow_accept_language_then_english(client: AsyncClient) -> None:
    resp = await client.get(f"{API}/messages", headers={"Accept-Language": "fr-CA"})
    assert (resp.json()["locale"], resp.json()["messages"]["sane.role.viewer"]) == (
        "fr-CA",
        "Lecteur",
    )
    resp = await client.get(f"{API}/messages", params={"locale": "de"})
    assert resp.json()["locale"] == "en"
    assert resp.json()["machine_translated"] is False
    assert resp.json()["messages"]["sane.role.viewer"] == "Viewer"


async def test_an_app_role_with_no_string_shows_its_key(client: AsyncClient) -> None:
    from sane_core.access.registry import (  # noqa: PLC0415
        AccessRegistry,
        reset_access_registry,
    )

    registry = AccessRegistry.with_sane_defaults()
    registry.add_permission("bugout.landmarks.edit", owner="bugout")
    reset_access_registry(registry)
    try:
        resp = await client.get(f"{API}/messages")
    finally:
        reset_access_registry()
    assert resp.json()["messages"]["bugout.permission.bugout.landmarks.edit"] == (
        "bugout.landmarks.edit"
    )


# -- admin overrides ---------------------------------------------------------------


async def test_overrides_need_a_sane_admin(client: AsyncClient, sign_up: SignUp) -> None:
    assert (await client.get(f"{API}/overrides")).status_code == 401
    pat = await sign_up("pat@example.com")
    resp = await pat.put(
        f"{API}/overrides/es/sane.role.admin",
        json={"text": "Jefe"},
        headers={"Accept-Language": "es"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"] == "admin_required"
    assert resp.json()["message"] == "Se necesita acceso de administrador."
    assert (await pat.get(f"{API}/overrides")).status_code == 403
    assert (await pat.delete(f"{API}/overrides/es/sane.role.admin")).status_code == 403


async def test_admin_sets_lists_and_deletes_an_override(
    sign_up: SignUp, client: AsyncClient, db_session: AsyncSession
) -> None:
    root = await sign_up("root@example.com", admin=True)

    resp = await root.put(f"{API}/overrides/ES/sane.role.admin", json={"text": "Jefa"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["language"], body["key"], body["text"]) == ("es", "sane.role.admin", "Jefa")
    assert body["file_text"] == "Administrador"
    assert body["created"] is True
    assert catalog.translate("sane.role.admin", "es") == "Jefa"  # live in this worker

    resp = await root.put(f"{API}/overrides/es/sane.role.admin", json={"text": "Jefe"})
    assert resp.json()["created"] is False
    assert resp.json()["text"] == "Jefe"

    # A key only the screens know: any text, no file_text.
    resp = await root.put(
        f"{API}/overrides/fr/sane.login.title", json={"text": "Bon retour, {name}"}
    )
    assert resp.status_code == 200
    assert resp.json()["file_text"] is None

    # The public messages carry overrides, over the file's role name.
    messages = (await client.get(f"{API}/messages", params={"locale": "es"})).json()["messages"]
    assert messages["sane.role.admin"] == "Jefe"
    assert "sane.login.title" not in messages

    listed = (await root.get(f"{API}/overrides")).json()
    assert listed["total"] == 2
    assert [i["key"] for i in listed["items"]] == ["sane.role.admin", "sane.login.title"]
    only_fr = (await root.get(f"{API}/overrides", params={"language": "fr"})).json()
    assert [i["language"] for i in only_fr["items"]] == ["fr"]
    by_prefix = (await root.get(f"{API}/overrides", params={"prefix": "sane.role"})).json()
    assert [i["key"] for i in by_prefix["items"]] == ["sane.role.admin"]

    resp = await root.delete(f"{API}/overrides/es/sane.role.admin")
    assert resp.status_code == 204
    assert catalog.translate("sane.role.admin", "es") == "Administrador"
    resp = await root.delete(f"{API}/overrides/es/sane.role.admin")
    assert resp.status_code == 404
    assert resp.json()["error"] == "not_found"

    events = (
        await db_session.execute(
            select(AuditEvent.action, AuditEvent.details).order_by(AuditEvent.occurred_at)
        )
    ).all()
    actions = [(a, d) for a, d in events if a.startswith("translation_override")]
    assert actions == [
        (
            "translation_override.set",
            {"language": "es", "string": "sane.role.admin", "created": True},
        ),
        (
            "translation_override.set",
            {"language": "es", "string": "sane.role.admin", "created": False},
        ),
        (
            "translation_override.set",
            {"language": "fr", "string": "sane.login.title", "created": True},
        ),
        ("translation_override.delete", {"language": "es", "string": "sane.role.admin"}),
    ]


@pytest.mark.parametrize(
    ("path", "text", "fragment"),
    [
        ("de/sane.role.admin", "Chef", "doesn't ship strings for 'de'"),
        ("es/NotAKey", "x", "isn't a string key"),
        ("es/sane.error.unknown_role", "Rol {name} desconocido", "{name}"),
        ("es/sane.error.unknown_role", "Rol {0}", "{0}"),
    ],
)
async def test_bad_overrides_are_refused(
    sign_up: SignUp, path: str, text: str, fragment: str
) -> None:
    root = await sign_up("root@example.com", admin=True)
    resp = await root.put(f"{API}/overrides/{path}", json={"text": text})
    assert resp.status_code == 422
    assert resp.json()["error"] == "validation_error"
    assert fragment in resp.json()["message"]


async def test_bad_listing_language_and_empty_text_are_refused(sign_up: SignUp) -> None:
    root = await sign_up("root@example.com", admin=True)
    assert (await root.get(f"{API}/overrides", params={"language": "xx"})).status_code == 422
    resp = await root.put(f"{API}/overrides/es/sane.role.admin", json={"text": ""})
    assert resp.status_code == 422


# -- keeping workers in step ------------------------------------------------------------


async def test_load_overrides_replaces_the_layer(db_session: AsyncSession) -> None:
    catalog.put_override("fr", "sane.role.admin", "Stale")
    row = TranslationOverride(language="es", key="sane.role.member", text="Socio")
    assert repr(row) == "<TranslationOverride es:sane.role.member>"
    db_session.add(row)
    await db_session.commit()
    assert await load_overrides(db_session) == 1
    assert catalog.translate("sane.role.member", "es") == "Socio"
    assert catalog.translate("sane.role.admin", "fr") == "Administrateur"


async def test_refresh_loop_loads_then_waits(db_engine) -> None:
    sessionmaker = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with sessionmaker() as session:
        session.add(TranslationOverride(language="fr", key="sane.role.viewer", text="Lectrice"))
        await session.commit()
    task = asyncio.create_task(run_override_refresh_loop(sessionmaker, interval_seconds=3600))
    for _ in range(100):
        if catalog.translate("sane.role.viewer", "fr") == "Lectrice":
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert catalog.translate("sane.role.viewer", "fr") == "Lectrice"


async def test_refresh_loop_logs_a_failed_load_and_keeps_going(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0

    class _Broken:
        async def __aenter__(self) -> None:
            nonlocal calls
            calls += 1
            raise OperationalError("SELECT", {}, Exception("db down"))

        async def __aexit__(self, *exc: object) -> None:
            return None

    caplog.set_level(logging.WARNING, logger="sane_core.i18n.service")
    task = asyncio.create_task(run_override_refresh_loop(_Broken, interval_seconds=0))  # type: ignore[arg-type]
    for _ in range(100):
        if calls >= 2:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls >= 2
    assert "i18n.overrides.refresh_failed" in caplog.text


async def test_lifespan_runs_the_refresh_loop_when_turned_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("I18N_OVERRIDES_REFRESH_SECONDS", "3600")
    get_settings.cache_clear()
    spawned: list[asyncio.Task] = []
    real_create_task = asyncio.create_task

    def capturing(*args, **kwargs):
        task = real_create_task(*args, **kwargs)
        spawned.append(task)
        return task

    monkeypatch.setattr(main_module.asyncio, "create_task", capturing)
    async with lifespan(None):  # type: ignore[arg-type]
        assert [t.get_name() for t in spawned] == ["i18n-overrides-refresh"]
    assert spawned[0].done()
    get_settings.cache_clear()
