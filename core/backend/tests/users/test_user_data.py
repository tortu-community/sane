"""The user-data registry: registering sources, the export and the erasers."""

from __future__ import annotations

import enum
import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit import AuditEvent
from sane_core.auth.models import Session, User
from sane_core.auth.service import create_session, create_user
from sane_core.config import get_settings
from sane_core.connections import crypto
from sane_core.connections.models import Connection
from sane_core.connections.schemas import ConnectionCreate, GithubPatCredential
from sane_core.connections.service import create_connection
from sane_core.users import (
    UserDataRegistrationError,
    UserDataRegistry,
    UserDataSource,
    delete_my_data,
    erase_user_data,
    export_user_data,
    get_user_data_registry,
    register_user_data,
    register_user_table,
    reset_user_data_registry,
    table_source,
)
from sane_core.users.data import NEVER_EXPORTED, _jsonable
from tests.users.app_tables import Landmark, Ping

PASSWORD = "correct-horse-battery-staple"
GITHUB_TOKEN = "ghp_secret_value_1234567890"


@pytest.fixture(autouse=True)
def _setup(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    crypto.reset_cache()
    reset_user_data_registry()
    yield
    reset_user_data_registry()
    crypto.reset_cache()


async def _noop_export(db: AsyncSession, user: User) -> list[dict]:
    return []


async def _noop_erase(db: AsyncSession, user: User) -> int:
    return 0


# ---------------------------------------------------------------------------
# Registering
# ---------------------------------------------------------------------------


def test_sane_registers_its_own_tables() -> None:
    keys = [source.key for source in get_user_data_registry().sources]
    assert keys[0] == "sane.account"
    assert {"sane.sessions", "sane.connections", "sane.group_memberships"} <= set(keys)
    assert all(key.startswith("sane.") for key in keys)
    assert get_user_data_registry() is get_user_data_registry()


def test_a_source_is_named_owner_dot_name() -> None:
    registry = UserDataRegistry()
    for key, owner in [("landmarks", "bugout"), ("stax.jobs", "bugout"), ("bugout.", "bugout")]:
        with pytest.raises(UserDataRegistrationError, match="must be named"):
            registry.add(UserDataSource(key=key, owner=owner, export=_noop_export))
    with pytest.raises(UserDataRegistrationError, match="must be named"):
        registry.add(UserDataSource(key="bugout.my things", owner="bugout", export=_noop_export))


def test_registering_twice_is_a_no_op_and_a_clash_is_refused() -> None:
    registry = UserDataRegistry()
    register_user_data(
        "bugout.alerts",
        owner="bugout",
        export=_noop_export,
        erase=_noop_erase,
        registry=registry,
    )
    register_user_data(
        "bugout.alerts",
        owner="bugout",
        export=_noop_export,
        erase=_noop_erase,
        registry=registry,
    )
    assert len(registry.sources) == 1
    with pytest.raises(UserDataRegistrationError, match="already registered by 'bugout'"):
        register_user_data(
            "bugout.alerts",
            owner="bugout",
            export=_noop_export,
            kept_reason="different",
            registry=registry,
        )

    # A table source built again (an app's startup running twice) is the same.
    register_user_table(Landmark, owner="testapp", registry=registry)
    register_user_table(Landmark, owner="testapp", registry=registry)
    assert [s.key for s in registry.sources] == ["bugout.alerts", "testapp.landmarks"]
    with pytest.raises(UserDataRegistrationError, match="already registered"):
        register_user_table(Landmark, owner="testapp", exclude=("name",), registry=registry)


def test_registering_goes_to_the_install_registry_by_default() -> None:
    reset_user_data_registry(UserDataRegistry())
    register_user_table(Landmark, owner="testapp")
    register_user_data("testapp.extra", owner="testapp", export=_noop_export, erase=_noop_erase)
    assert [s.key for s in get_user_data_registry().sources] == [
        "testapp.landmarks",
        "testapp.extra",
    ]


def test_a_table_source_must_be_able_to_work() -> None:
    with pytest.raises(UserDataRegistrationError, match="no column 'owner_id'"):
        table_source(Landmark, owner="testapp", user_column="owner_id")
    with pytest.raises(UserDataRegistrationError, match="no deleted_at"):
        table_source(Ping, owner="testapp")  # soft_delete is the default
    with pytest.raises(UserDataRegistrationError, match="say why"):
        table_source(Ping, owner="testapp", erase=None)
    with pytest.raises(UserDataRegistrationError, match="no columns nope"):
        table_source(Landmark, owner="testapp", exclude=("nope",))
    with pytest.raises(UserDataRegistrationError, match="say why"):
        register_user_data("testapp.x", owner="testapp", export=_noop_export)
    # The app's table prefix is dropped from the key; a name overrides it.
    assert table_source(Landmark, owner="testapp").key == "testapp.landmarks"
    assert table_source(Ping, owner="testapp", name="p", erase="delete").key == "testapp.p"


def test_jsonable_handles_values_and_drops_secret_looking_fields() -> None:
    class Colour(enum.StrEnum):
        RED = "red"

    dropped: list[str] = []
    value = _jsonable(
        {
            "naive": datetime(2026, 1, 2, 3, 4, 5),
            "aware": datetime(2026, 1, 2, tzinfo=UTC),
            "day": date(2026, 1, 2),
            "colour": Colour.RED,
            "amount": Decimal("1.50"),
            "flags": (True, None, 3, 1.5),
            "tokens": {"color": "#fff", "api_key": "k"},
            "token_hash": "h",
            "hashed_password": "p",
            "nested": [{"secret": "s", "kept": "ok"}],
        },
        "",
        dropped,
    )
    assert value == {
        "naive": "2026-01-02T03:04:05+00:00",
        "aware": "2026-01-02T00:00:00+00:00",
        "day": "2026-01-02",
        "colour": "red",
        "amount": "1.50",
        "flags": [True, None, 3, 1.5],
        "tokens": {"color": "#fff"},  # design tokens are not a secret
        "nested": [{"kept": "ok"}],
    }
    assert sorted(dropped) == ["hashed_password", "nested.secret", "token_hash", "tokens.api_key"]


# ---------------------------------------------------------------------------
# Export and erase
# ---------------------------------------------------------------------------


async def _person(db: AsyncSession, email: str) -> tuple[User, str]:
    user = await create_user(db, email=email, password=PASSWORD)
    _session, raw = await create_session(db, user=user, user_agent="pytest")
    await create_connection(
        db,
        owner=user,
        payload=ConnectionCreate(
            name="github", credentials=GithubPatCredential(token=GITHUB_TOKEN)
        ),
    )
    db.add_all(
        [
            Landmark(user_id=user.id, name=f"home of {email}", share_token="s3cr3t-share"),
            Landmark(user_id=user.id, name="old", deleted_at=datetime.now(UTC)),
            Ping(user_id=user.id, note=f"ping from {email}"),
        ]
    )
    await db.flush()
    return user, raw


def _app_registry() -> UserDataRegistry:
    registry = UserDataRegistry.with_sane_defaults()
    register_user_table(Landmark, owner="testapp", registry=registry)
    register_user_table(Ping, owner="testapp", erase="delete", registry=registry)
    return registry


async def test_export_covers_every_source_without_secrets(db_session: AsyncSession) -> None:
    user, raw = await _person(db_session, "pat@example.com")
    other, other_raw = await _person(db_session, "sam@example.com")

    data = await export_user_data(db_session, user, registry=_app_registry())

    assert data["format"] == "sane.user_data_export"
    assert data["user_id"] == user.id
    assert data["never_exported"] == NEVER_EXPORTED
    sources = data["sources"]
    account = sources["sane.account"]
    assert account["rows"][0]["email"] == "pat@example.com"
    assert "username" in account["rows"][0]
    assert account["left_out"] == ["hashed_password"]
    assert sources["sane.sessions"]["rows"][0]["user_agent"] == "pytest"
    assert sources["sane.sessions"]["left_out"] == ["token_hash"]
    assert "kept_on_delete" in sources["sane.sessions"]
    connection = sources["sane.connections"]["rows"][0]
    assert connection["name"] == "github" and connection["provider_type"] == "github-pat"
    assert sources["sane.connections"]["left_out"] == ["encrypted_credentials", "key_version"]
    # The app's rows, soft-deleted ones included; the backstop drops share_token.
    landmarks = sources["testapp.landmarks"]
    assert sorted(row["name"] for row in landmarks["rows"]) == ["home of pat@example.com", "old"]
    assert landmarks["left_out"] == ["share_token"]
    assert "kept_on_delete" not in landmarks
    assert sources["testapp.pings"]["rows"][0]["note"] == "ping from pat@example.com"

    dumped = json.dumps(data)
    connection_row = (
        await db_session.execute(select(Connection).where(Connection.owner_id == user.id))
    ).scalar_one()
    for secret in (
        user.hashed_password,
        raw,
        user.sessions[0].token_hash,
        connection_row.encrypted_credentials,
        GITHUB_TOKEN,
        "s3cr3t-share",
    ):
        assert secret not in dumped
    # Nothing of the other person's.
    for theirs in (other.id, other.email, other_raw, "ping from sam@example.com"):
        assert theirs not in dumped


async def _count(db: AsyncSession, model: type, *where: object) -> int:
    return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def test_delete_my_data_erases_every_source_and_the_account(
    db_session: AsyncSession,
) -> None:
    user, _raw = await _person(db_session, "pat@example.com")
    other, _other_raw = await _person(db_session, "sam@example.com")
    await update_names(db_session, user)

    result = await delete_my_data(db_session, user, registry=_app_registry())

    assert result.erased == {
        "sane.account": 1,
        "sane.profile_picture": 0,  # no picture to remove
        "sane.connections": 1,
        "testapp.landmarks": 1,  # the other one was already deleted
        "testapp.pings": 1,
    }
    assert "sane.sessions" in result.kept and "sane.posts" in result.kept
    # The account: soft-deleted, no sessions, profile and password cleared.
    assert user.is_deleted
    assert (user.display_name, user.preferred_language, user.hashed_password) == (None, None, None)
    # The username gives way to a fresh provisional one; the old name is free again.
    assert user.username != "pat-k"
    assert re.fullmatch(r"user-[0-9a-f]{8}", user.username)
    assert user.username_provisional is True
    assert user.email == "pat@example.com"  # stays taken
    assert await _count(db_session, Session, Session.user_id == user.id) == 0
    assert await _count(db_session, Connection, Connection.owner_id == user.id) == 0
    assert (
        await _count(
            db_session, Landmark, Landmark.user_id == user.id, Landmark.deleted_at.is_(None)
        )
        == 0
    )
    assert await _count(db_session, Landmark, Landmark.user_id == user.id) == 2  # kept, deleted
    assert await _count(db_session, Ping, Ping.user_id == user.id) == 0

    # The other person is untouched.
    await db_session.refresh(other)
    assert not other.is_deleted and other.hashed_password is not None
    assert await _count(db_session, Session, Session.user_id == other.id) == 1
    assert await _count(db_session, Connection, Connection.owner_id == other.id) == 1
    assert await _count(db_session, Landmark, Landmark.user_id == other.id) == 2
    assert await _count(db_session, Ping, Ping.user_id == other.id) == 1

    events = {
        event.action: event
        for event in (await db_session.execute(select(AuditEvent))).scalars()
        if event.target_id == user.id or event.action == "connection.delete"
    }
    erase_event = events["user.data.delete"]
    assert (erase_event.actor_kind, erase_event.actor_id) == ("user", user.id)
    assert erase_event.details["erased"]["sane.connections"] == 1
    assert "sane.sessions" in erase_event.details["kept"]
    assert events["user.delete"].details["sessions_ended"] == 1
    assert events["connection.delete"].actor_id == user.id


async def update_names(db: AsyncSession, user: User) -> None:
    user.display_name = "Pat"
    user.username = "pat-k"
    user.username_provisional = False
    user.preferred_language = "fr"
    await db.flush()


async def test_a_failing_eraser_deletes_nothing(db_session: AsyncSession) -> None:
    user, _raw = await _person(db_session, "pat@example.com")
    await db_session.commit()

    async def _broken(db: AsyncSession, user: User) -> int:
        raise RuntimeError("app eraser failed")

    registry = _app_registry()
    register_user_data(
        "testapp.broken", owner="testapp", export=_noop_export, erase=_broken, registry=registry
    )
    with pytest.raises(RuntimeError, match="app eraser failed"):
        await delete_my_data(db_session, user, registry=registry)
    await db_session.rollback()

    await db_session.refresh(user)
    assert not user.is_deleted and user.hashed_password is not None
    assert await _count(db_session, Connection, Connection.owner_id == user.id) == 1
    assert await _count(db_session, Ping, Ping.user_id == user.id) == 1


async def test_erase_only_touches_sources_with_an_eraser(db_session: AsyncSession) -> None:
    user, _raw = await _person(db_session, "pat@example.com")
    registry = UserDataRegistry()
    register_user_table(Landmark, owner="testapp", registry=registry)
    register_user_data(
        "testapp.notes", owner="testapp", export=_noop_export, kept_reason="r", registry=registry
    )
    result = await erase_user_data(db_session, user, registry=registry)
    assert result.erased == {"testapp.landmarks": 1}
    assert result.kept == ("testapp.notes",)
    assert not user.is_deleted  # erasing alone doesn't delete the account
