"""Every account has a username, unique ignoring case.

Covers the rules (typed names, provisional names), the database side (free
or taken, provisional draws, choosing one, a provider's name, races on the
unique index), how each kind of account gets its name (create_user, a bare
``User()``, magic link, Google), choosing one through PATCH /auth/me,
and ``users set-username`` on the command line.
"""

from __future__ import annotations

import argparse
import logging
import re
from collections.abc import AsyncGenerator

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit.models import AuditEvent
from sane_core.auth import usernames
from sane_core.auth.deps import SESSION_COOKIE_NAME
from sane_core.auth.models import ExternalIdentity, User
from sane_core.auth.service import (
    create_session,
    create_user,
    get_or_create_user_by_verified_email,
)
from sane_core.auth.username_rules import (
    CHOSEN_USERNAME_MIN,
    USERNAME_MAX,
    InvalidUsernameError,
    UsernameNotEditableError,
    UsernameTakenError,
    check_chosen_username,
    is_provisional_shape,
    random_provisional_username,
)
from sane_core.auth.usernames import (
    apply_provider_username,
    choose_username,
    new_provisional_username,
    username_taken,
)
from sane_core.cli.__main__ import main
from sane_core.cli.users import _run_set_username
from sane_core.config import get_settings
from sane_core.database import reset_engine

PROVISIONAL = re.compile(r"user-[0-9a-f]{8}")


async def _events(db: AsyncSession, action: str) -> list[AuditEvent]:
    rows = await db.execute(select(AuditEvent).where(AuditEvent.action == action))
    return list(rows.scalars().all())


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("pat", "pat"),
        ("  Pat.K_1-x  ", "Pat.K_1-x"),
        ("a" * USERNAME_MAX, "a" * USERNAME_MAX),
        ("user-12345", "user-12345"),  # not the provisional shape
        ("user-0a1b2c3dz", "user-0a1b2c3dz"),
    ],
)
def test_a_typed_username_is_kept_trimmed(raw: str, kept: str) -> None:
    assert check_chosen_username(raw) == kept


@pytest.mark.parametrize(
    "raw",
    [
        None,
        42,
        "",
        "   ",
        "a" * (CHOSEN_USERNAME_MIN - 1),
        "a" * (USERNAME_MAX + 1),
        "has space",
        "émile",
        "at@sign",
        "zero\u200bwidth",
        "user-0a1b2c3d",  # looks provisional
        "USER-0A1B2C3D",
    ],
)
def test_a_typed_username_breaking_the_rules_is_refused(raw: object) -> None:
    with pytest.raises(InvalidUsernameError) as err:
        check_chosen_username(raw)
    assert (err.value.slug, err.value.status) == ("invalid_username", 422)
    assert "3 to 150" in str(err.value)


def test_a_provisional_name_is_random_and_has_its_shape() -> None:
    drawn = {random_provisional_username() for _ in range(50)}
    assert len(drawn) == 50
    assert all(PROVISIONAL.fullmatch(name) and is_provisional_shape(name) for name in drawn)
    assert not is_provisional_shape("pat")


def test_the_errors_carry_their_statuses() -> None:
    assert (UsernameTakenError().slug, UsernameTakenError().status) == ("username_taken", 409)
    assert (UsernameNotEditableError().slug, UsernameNotEditableError().status) == (
        "username_not_editable",
        409,
    )
    assert "taken" in str(UsernameTakenError())


# ---------------------------------------------------------------------------
# How an account gets its name
# ---------------------------------------------------------------------------


async def test_a_bare_user_gets_a_provisional_name(db_session: AsyncSession) -> None:
    """An app, a test or a script that makes a User without a name still gives it one."""
    user = User(email="bare@example.com", identities=[])
    assert PROVISIONAL.fullmatch(user.username)
    assert user.username_provisional is True
    assert user.username_editable is True
    named = User(email="named@example.com", username="named")
    assert (named.username, named.username_provisional) == ("named", None)
    db_session.add_all([user, named])
    await db_session.flush()
    assert named.username_provisional is False  # the column default


async def test_create_user_without_a_name_gives_a_provisional_one(
    db_session: AsyncSession,
) -> None:
    user = await create_user(db_session, email="Someone.Long@example.com")
    assert PROVISIONAL.fullmatch(user.username)
    assert "someone" not in user.username.lower()  # nothing from the email
    assert (user.username_provisional, user.username_editable) == (True, True)
    assert user.username_owned_by_provider is False


async def test_create_user_with_a_name(db_session: AsyncSession) -> None:
    user = await create_user(db_session, email="pat@example.com", username=" Pat ")
    assert (user.username, user.username_provisional, user.username_editable) == (
        "Pat",
        False,
        False,
    )
    with pytest.raises(UsernameTakenError):
        await create_user(db_session, email="other@example.com", username="PAT")
    with pytest.raises(InvalidUsernameError):
        await create_user(db_session, email="other@example.com", username="no")


async def test_magic_link_and_google_accounts_get_provisional_names(
    db_session: AsyncSession,
) -> None:
    by_link, created = await get_or_create_user_by_verified_email(
        db_session, email="link@example.com"
    )
    assert created and PROVISIONAL.fullmatch(by_link.username) and by_link.username_editable
    by_google, created = await get_or_create_user_by_verified_email(
        db_session, email="g@example.com", provider="google", subject="g-1"
    )
    assert created and PROVISIONAL.fullmatch(by_google.username)
    # Google doesn't own the name: the person chooses one.
    assert (by_google.username_owned_by_provider, by_google.username_editable) == (False, True)
    by_authentik, _ = await get_or_create_user_by_verified_email(
        db_session, email="a@example.com", provider="authentik", subject="a-1"
    )
    assert (by_authentik.username_owned_by_provider, by_authentik.username_editable) == (
        True,
        False,
    )


async def test_linking_authentik_to_a_loaded_account_makes_it_provider_owned(
    db_session: AsyncSession,
) -> None:
    user = await create_user(db_session, email="pat@example.com", email_verified=True)
    await db_session.commit()
    loaded, created = await get_or_create_user_by_verified_email(
        db_session, email="pat@example.com", provider="authentik", subject="a-1"
    )
    assert not created and loaded.id == user.id
    assert loaded.username_owned_by_provider is True
    assert loaded.username_editable is False


async def test_provisional_draws_skip_taken_names(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = await create_user(db_session, email="first@example.com")
    draws = iter([taken.username.upper(), "user-0000beef"])
    monkeypatch.setattr(usernames, "random_provisional_username", lambda: next(draws))
    assert await new_provisional_username(db_session) == "user-0000beef"


async def test_username_taken_ignores_case_and_can_skip_one_account(
    db_session: AsyncSession,
) -> None:
    pat = await create_user(db_session, email="pat@example.com", username="Pat")
    assert await username_taken(db_session, "pAT")
    assert not await username_taken(db_session, "pat", except_user_id=pat.id)
    assert not await username_taken(db_session, "sam")


async def test_the_index_refuses_a_name_another_account_has_ignoring_case(
    db_session: AsyncSession,
) -> None:
    db_session.add(User(email="a@example.com", username="Same"))
    await db_session.flush()
    db_session.add(User(email="b@example.com", username="sAME"))
    with pytest.raises(IntegrityError):
        await db_session.flush()


# ---------------------------------------------------------------------------
# Choosing a name
# ---------------------------------------------------------------------------


async def test_choose_replaces_a_provisional_name_once(db_session: AsyncSession) -> None:
    user = await create_user(db_session, email="pat@example.com")
    await choose_username(db_session, user, "pat-k", actor=user)
    assert (user.username, user.username_provisional, user.username_editable) == (
        "pat-k",
        False,
        False,
    )
    [event] = await _events(db_session, "user.username.update")
    assert (event.actor_id, event.target_id, event.details) == (
        user.id,
        user.id,
        {"source": "self"},
    )

    with pytest.raises(UsernameNotEditableError):
        await choose_username(db_session, user, "another")
    assert user.username == "pat-k"


async def test_choose_refuses_bad_and_taken_names_and_changes_nothing(
    db_session: AsyncSession,
) -> None:
    await create_user(db_session, email="sam@example.com", username="sam")
    user = await create_user(db_session, email="pat@example.com")
    before = user.username
    with pytest.raises(InvalidUsernameError):
        await choose_username(db_session, user, "x")
    with pytest.raises(UsernameTakenError):
        await choose_username(db_session, user, "SAM")
    assert (user.username, user.username_provisional) == (before, True)
    assert await _events(db_session, "user.username.update") == []


async def test_force_replaces_a_chosen_name_and_keeps_the_same_one_quietly(
    db_session: AsyncSession,
) -> None:
    user = await create_user(db_session, email="pat@example.com", username="pat")
    await choose_username(db_session, user, "pat", source="cli", force=True)  # same name
    assert await _events(db_session, "user.username.update") == []
    await choose_username(db_session, user, "Pat", source="cli", force=True)  # its own, new case
    assert user.username == "Pat"
    [event] = await _events(db_session, "user.username.update")
    assert (event.actor_id, event.details) == (None, {"source": "cli"})


async def test_losing_a_race_to_the_index_is_a_taken_name(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two people choose one name at once: the lookup passes, the index refuses."""
    await create_user(db_session, email="sam@example.com", username="sam")
    user = await create_user(db_session, email="pat@example.com")
    before = user.username

    async def never_taken(*_args: object, **_kwargs: object) -> bool:
        return False

    monkeypatch.setattr(usernames, "username_taken", never_taken)
    with pytest.raises(UsernameTakenError):
        await choose_username(db_session, user, "sam")
    # Only the savepoint is undone: the account and the session carry on.
    assert (user.username, user.username_provisional) == (before, True)
    await choose_username(db_session, user, "pat")
    assert user.username == "pat"


# ---------------------------------------------------------------------------
# A provider's name
# ---------------------------------------------------------------------------


async def test_a_provider_that_owns_no_names_changes_nothing(db_session: AsyncSession) -> None:
    user = await create_user(db_session, email="pat@example.com")
    before = user.username
    await apply_provider_username(db_session, user, provider="microsoft", claim="pat")
    await apply_provider_username(db_session, user, provider="google", claim="pat")
    assert (user.username, user.username_provisional) == (before, True)


async def test_a_provider_name_equal_to_the_provisional_one_ends_the_flag(
    db_session: AsyncSession,
) -> None:
    user = await create_user(db_session, email="pat@example.com")
    await apply_provider_username(db_session, user, provider="authentik", claim=user.username)
    assert user.username_provisional is False


async def test_a_provider_name_that_loses_the_race_is_a_conflict(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await create_user(db_session, email="sam@example.com", username="sam")
    user = await create_user(db_session, email="pat@example.com")
    before = user.username

    async def never_taken(*_args: object, **_kwargs: object) -> bool:
        return False

    monkeypatch.setattr(usernames, "username_taken", never_taken)
    with caplog.at_level(logging.WARNING, logger="sane_core.auth.usernames"):
        await apply_provider_username(db_session, user, provider="authentik", claim="sam")
    assert (user.username, user.username_provisional) == (before, True)
    [event] = await _events(db_session, "user.username.conflict")
    assert event.details == {"source": "authentik"}
    assert "sam" not in caplog.text


# ---------------------------------------------------------------------------
# PATCH /auth/me
# ---------------------------------------------------------------------------


@pytest.fixture
async def provisional_client(
    client: AsyncClient, db_session: AsyncSession
) -> AsyncGenerator[AsyncClient, None]:
    """A client signed in as a magic-link account (provisional name)."""
    user, _ = await get_or_create_user_by_verified_email(db_session, email="pat@example.com")
    _session, raw = await create_session(db_session, user=user)
    await db_session.commit()
    client.cookies.set(SESSION_COOKIE_NAME, raw)
    yield client


async def test_me_says_the_name_is_provisional_and_editable(
    provisional_client: AsyncClient,
) -> None:
    me = (await provisional_client.get("/api/v1/auth/me")).json()
    assert PROVISIONAL.fullmatch(me["username"])
    assert (me["username_provisional"], me["username_editable"]) == (True, True)
    assert me["username_owned_by_provider"] is False


async def test_patch_me_chooses_a_username_once(
    provisional_client: AsyncClient, db_session: AsyncSession
) -> None:
    resp = await provisional_client.patch(
        "/api/v1/auth/me", json={"username": "pat-k", "display_name": "Pat"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["username"], body["username_provisional"], body["username_editable"]) == (
        "pat-k",
        False,
        False,
    )
    assert body["display_name"] == "Pat"

    again = await provisional_client.patch("/api/v1/auth/me", json={"username": "pat-2"})
    assert again.status_code == 409
    assert again.json()["error"] == "username_not_editable"
    assert (await provisional_client.get("/api/v1/auth/me")).json()["username"] == "pat-k"


@pytest.mark.parametrize(
    ("body", "status", "error"),
    [
        ({"username": None}, 422, "invalid_username"),
        ({"username": "no"}, 422, "invalid_username"),
        ({"username": "user-0a1b2c3d"}, 422, "invalid_username"),
        ({"username": "SAM"}, 409, "username_taken"),
    ],
)
async def test_patch_me_refuses_a_bad_or_taken_username(
    provisional_client: AsyncClient,
    db_session: AsyncSession,
    body: dict,
    status: int,
    error: str,
) -> None:
    await create_user(db_session, email="sam@example.com", username="sam")
    await db_session.commit()
    resp = await provisional_client.patch("/api/v1/auth/me", json=body)
    assert resp.status_code == status, resp.text
    assert resp.json()["error"] == error
    me = (await provisional_client.get("/api/v1/auth/me")).json()
    assert me["username_provisional"] is True


async def test_patch_me_refuses_a_name_for_a_chosen_one(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": "pat@example.com", "username": "pat", "password": "correct-horse-battery"},
    )
    assert resp.status_code == 201
    resp = await client.patch("/api/v1/auth/me", json={"username": "pat-2"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "username_not_editable"


async def test_patch_me_without_a_username_leaves_it(provisional_client: AsyncClient) -> None:
    before = (await provisional_client.get("/api/v1/auth/me")).json()["username"]
    resp = await provisional_client.patch("/api/v1/auth/me", json={"display_name": "Pat"})
    assert resp.status_code == 200
    assert resp.json()["username"] == before


# ---------------------------------------------------------------------------
# The CLI: users set-username
# ---------------------------------------------------------------------------


@pytest.fixture
async def cli_db(db_engine) -> AsyncGenerator[None, None]:
    """DATABASE_URL at the test database (db_engine set it)."""
    get_settings.cache_clear()
    yield
    await reset_engine()


def _args(email: str, username: str) -> argparse.Namespace:
    return argparse.Namespace(email=email, username=username)


async def test_cli_sets_a_username(cli_db: None, db_session: AsyncSession, capsys) -> None:
    user = await create_user(db_session, email="pat@example.com")
    await db_session.commit()

    assert await _run_set_username(_args("PAT@example.com", "pat-k")) == 0
    out = capsys.readouterr().out
    assert "pat@example.com now has the username pat-k." in out
    assert "Authentik" not in out
    await db_session.refresh(user)
    assert (user.username, user.username_provisional) == ("pat-k", False)
    [event] = await _events(db_session, "user.username.update")
    assert (event.actor_id, event.details) == (None, {"source": "cli"})

    # The operator may replace a chosen name too.
    assert await _run_set_username(_args("pat@example.com", "pat-2")) == 0
    await db_session.refresh(user)
    assert user.username == "pat-2"


async def test_cli_warns_that_authentik_owns_the_name(
    cli_db: None, db_session: AsyncSession, capsys
) -> None:
    user = await create_user(db_session, email="pat@example.com", email_verified=True)
    db_session.add(
        ExternalIdentity(
            user_id=user.id, provider="authentik", subject="a-1", email_at_link=user.email
        )
    )
    await db_session.commit()

    assert await _run_set_username(_args("pat@example.com", "pat-k")) == 0
    assert "Authentik, which owns its username" in capsys.readouterr().out


@pytest.mark.parametrize(
    "case",
    [
        ("nobody@example.com", "pat-k", "No user with email"),
        ("pat@example.com", "no", "3 to 150"),
        ("pat@example.com", "SAM", "taken"),
    ],
)
async def test_cli_refuses(
    cli_db: None, db_session: AsyncSession, capsys, case: tuple[str, str, str]
) -> None:
    email, username, message = case
    await create_user(db_session, email="pat@example.com")
    await create_user(db_session, email="sam@example.com", username="sam")
    await db_session.commit()

    assert await _run_set_username(_args(email, username)) == 1
    assert message in capsys.readouterr().err


def test_cli_parses_set_username(monkeypatch: pytest.MonkeyPatch) -> None:
    from sane_core.cli import users as cli_users  # noqa: PLC0415

    seen: list[tuple[str, str]] = []

    async def fake(args: argparse.Namespace) -> int:
        seen.append((args.email, args.username))
        return 0

    monkeypatch.setattr(cli_users, "_run_set_username", fake)
    assert main(["users", "set-username", "pat@example.com", "pat-k"]) == 0
    assert seen == [("pat@example.com", "pat-k")]
    with pytest.raises(SystemExit):
        main(["users"])  # a subcommand is required
