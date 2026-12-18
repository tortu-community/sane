# SPDX-License-Identifier: Apache-2.0
"""Usernames in the database: is one free, make a provisional one, change one.

The rules themselves (what a name may contain, what a provisional one looks
like, who owns it) are in :mod:`sane_core.auth.username_rules`. Every change
here is audited as ``user.username.update`` with its source only, never the
names: a username can be personal.

Uniqueness ignores case and is guarded twice: a lookup first, for a clear
error, and the ``uq_users_username_lower`` index underneath, for two
requests that race. A write that loses the race is undone in its own
savepoint and answers the same :class:`UsernameTakenError`.
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit.service import record_audit
from sane_core.auth.models import User
from sane_core.auth.username_rules import (
    PROVIDERS_WITH_USERNAME,
    UsernameNotEditableError,
    UsernameTakenError,
    check_chosen_username,
    clean_username,
    random_provisional_username,
)

logger = logging.getLogger(__name__)

#: Tries at a free provisional name before giving up. 8 hex digits give about
#: four billion names, so a second try is already rare.
_PROVISIONAL_TRIES = 10


async def username_taken(db: AsyncSession, name: str, *, except_user_id: str | None = None) -> bool:
    """Whether an account other than *except_user_id* has *name* (ignoring case).

    Deleted accounts count: their names stay theirs.
    """
    stmt = select(User.id).where(func.lower(User.username) == name.lower())
    if except_user_id is not None:
        stmt = stmt.where(User.id != except_user_id)
    return (await db.execute(stmt.limit(1))).first() is not None


async def new_provisional_username(db: AsyncSession) -> str:
    """A provisional username no account has (``user-`` and 8 random hex digits)."""
    for _ in range(_PROVISIONAL_TRIES):
        name = random_provisional_username()
        if not await username_taken(db, name):
            return name
    msg = "couldn't find a free provisional username"  # pragma: no cover — 1 in 4e9 ten times
    raise RuntimeError(msg)  # pragma: no cover


async def _write_username(
    db: AsyncSession,
    user: User,
    name: str,
    *,
    source: str,
    actor: User | None,
) -> None:
    """Set *name* on *user* (no longer provisional) and audit it.

    The flush runs in a savepoint, so losing a race to the unique index undoes
    only this change and answers :class:`UsernameTakenError`.
    """
    try:
        async with db.begin_nested():
            user.username = name
            user.username_provisional = False
            await db.flush()
    except IntegrityError as exc:
        # The savepoint's rollback expired the row; load it again while we
        # can still await, so the caller sees its old name, not a lazy load.
        await db.refresh(user)
        raise UsernameTakenError from exc
    await record_audit(
        db,
        action="user.username.update",
        actor=actor,
        target_kind="user",
        target_id=user.id,
        details={"source": source},
    )


async def choose_username(
    db: AsyncSession,
    user: User,
    raw: object,
    *,
    source: str = "self",
    actor: User | None = None,
    force: bool = False,
) -> User:
    """Set the username a person (or an operator) typed.

    The name follows :func:`~sane_core.auth.username_rules.check_chosen_username`
    and must be free (:class:`UsernameTakenError`). Without *force*, only a
    provisional name a provider doesn't own can be replaced
    (:class:`UsernameNotEditableError`); the CLI passes ``force=True``.
    *source* is recorded on the audit event (``self``, ``cli``) with *actor*
    (``None``: Sane itself, as for the CLI).
    """
    if not force and not user.username_editable:
        raise UsernameNotEditableError
    name = check_chosen_username(raw)
    if await username_taken(db, name, except_user_id=user.id):
        raise UsernameTakenError
    if name == user.username and not user.username_provisional:
        return user
    await _write_username(db, user, name, source=source, actor=actor)
    return user


async def apply_provider_username(
    db: AsyncSession, user: User, *, provider: str, claim: object
) -> None:
    """Keep a provider's ``preferred_username`` on *user* after a sign-in there.

    Only for providers that own the name (:data:`PROVIDERS_WITH_USERNAME`).
    A missing or unusable claim (:func:`~sane_core.auth.username_rules.clean_username`)
    leaves the stored name as it is: a token without the claim says nothing
    about the name. A name another account already has doesn't fail the
    sign-in either: the account keeps its current name (a new account keeps
    its provisional one), ``user.username.conflict`` is audited and a warning
    logged, both without the names, so an admin can sort it out at the
    provider.
    """
    if provider not in PROVIDERS_WITH_USERNAME:
        return
    name = clean_username(claim)
    if name is None:
        return
    if name == user.username and not user.username_provisional:
        return
    try:
        if await username_taken(db, name, except_user_id=user.id):
            raise UsernameTakenError
        await _write_username(db, user, name, source=provider, actor=user)
    except UsernameTakenError:
        logger.warning(
            "username.conflict provider=%s user_id=%s: the provider's username is "
            "another account's, so this account keeps its current one",
            provider,
            user.id,
        )
        await record_audit(
            db,
            action="user.username.conflict",
            actor=user,
            target_kind="user",
            target_id=user.id,
            details={"source": provider},
        )
