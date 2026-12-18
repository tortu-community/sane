# SPDX-License-Identifier: Apache-2.0
"""What Sane and each app keep about a user: the export and "delete my data".

Sane doesn't know an app's tables, so every module that keeps rows belonging
to a user registers a *source* here: a name, an exporter that returns that
user's rows, and an eraser that removes them when the user deletes their data.
Sane registers its own tables the same way (:func:`sane_sources`).

An app or plugin registers its tables once, at startup:

.. code-block:: python

    from sane_core.users import register_user_table

    # A table keyed on a user id, following the soft-delete rule: exported,
    # and soft-deleted when its user deletes their data.
    register_user_table(Landmark, owner="bugout", user_column="user_id")

    # Anything else: hand over the two functions.
    register_user_data(
        "bugout.alerts", owner="bugout", export=export_alerts, erase=erase_alerts
    )

Rules:

* A source's key is ``<owner>.<name>`` (``sane.account``, ``bugout.landmarks``).
  Registering the same source twice is a no-op; a different source under a
  taken key is refused, naming the owner that has it.
* An exporter returns a list of JSON-able dicts. Fields whose names look like
  secrets (passwords, tokens, hashes, credentials, keys) are dropped from the
  export as a backstop and listed under ``left_out``; a source names the
  fields it leaves out on purpose itself.
* An eraser returns how many rows it removed or soft-deleted. It runs in the
  caller's transaction, so if any eraser fails, nothing is deleted.
* A source without an eraser is exported but kept when its user deletes their
  data; it says why in its ``kept_reason``.
"""

from __future__ import annotations

import enum
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Literal

from sqlalchemy import delete, inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.auth.models import User
from sane_core.auth.usernames import new_provisional_username
from sane_core.database import is_soft_deletable

SANE = "sane"

#: Export format name and version, written at the top of every export.
EXPORT_FORMAT = "sane.user_data_export"
EXPORT_VERSION = 1

#: Said in every export: what is never in it, whatever the sources hold.
NEVER_EXPORTED = (
    "Passwords and password hashes, session and sign-in tokens, the stored "
    "credentials of your connections, and API key hashes are never exported. "
    "Each source lists the fields it left out under left_out."
)

Exporter = Callable[[AsyncSession, User], Awaitable[list[dict[str, Any]]]]
Eraser = Callable[[AsyncSession, User], Awaitable[int]]
EraseMode = Literal["soft_delete", "delete"]

# A field name that looks like a secret. ``tokens`` (a theme's design tokens)
# is not one; ``token``, ``session_token`` and ``token_hash`` are.
_SECRET_FIELD = re.compile(
    r"pass(word)?|secret|credential|cookie|private|authorization"
    r"|(^|_)token(_|$)|(^|_)hash(ed)?(_|$)|(^|_)key$|api_?key",
    re.IGNORECASE,
)


class UserDataRegistrationError(ValueError):
    """A user-data source is misnamed, clashes with another, or can't work."""


@dataclass(frozen=True)
class UserDataSource:
    """One place that keeps rows belonging to a user."""

    key: str
    owner: str
    export: Exporter
    erase: Eraser | None = None
    #: Fields this source never exports, on purpose (shown in the export).
    left_out: tuple[str, ...] = ()
    #: Why the rows are kept when their user deletes their data (no eraser).
    kept_reason: str = ""
    #: What a generated source was built from, so building it again (an app's
    #: startup code running twice) counts as the same source.
    spec: tuple[Any, ...] = ()

    def same_as(self, other: UserDataSource) -> bool:
        return self == other or (bool(self.spec) and self.spec == other.spec)


class UserDataRegistry:
    """The user-data sources of one install."""

    def __init__(self) -> None:
        self._sources: dict[str, UserDataSource] = {}

    @classmethod
    def with_sane_defaults(cls) -> UserDataRegistry:
        registry = cls()
        for source in sane_sources():
            registry.add(source)
        return registry

    def add(self, source: UserDataSource) -> UserDataSource:
        """Register ``source``; the same source again is a no-op."""
        name = source.key.removeprefix(f"{source.owner}.")
        if not source.owner or name == source.key or not name or " " in source.key:
            msg = f"User-data source {source.key!r} must be named '{source.owner}.<name>'."
            raise UserDataRegistrationError(msg)
        existing = self._sources.get(source.key)
        if existing is not None and not existing.same_as(source):
            msg = f"User-data source {source.key!r} is already registered by {existing.owner!r}."
            raise UserDataRegistrationError(msg)
        self._sources[source.key] = source
        return source

    @property
    def sources(self) -> tuple[UserDataSource, ...]:
        return tuple(self._sources.values())


class _State:
    registry: UserDataRegistry | None = None


def get_user_data_registry() -> UserDataRegistry:
    """The install's registry; apps add their sources to it at startup."""
    if _State.registry is None:
        _State.registry = UserDataRegistry.with_sane_defaults()
    return _State.registry


def reset_user_data_registry(registry: UserDataRegistry | None = None) -> None:
    """Replace the install's registry (tests, or an app that builds its own)."""
    _State.registry = registry


# ---------------------------------------------------------------------------
# Registering
# ---------------------------------------------------------------------------


def register_user_data(
    key: str,
    *,
    owner: str,
    export: Exporter,
    erase: Eraser | None = None,
    left_out: Iterable[str] = (),
    kept_reason: str = "",
    registry: UserDataRegistry | None = None,
) -> UserDataSource:
    """Register a source from its two functions; see the module docstring."""
    if erase is None and not kept_reason:
        msg = f"User-data source {key!r} has no eraser; say why its rows are kept."
        raise UserDataRegistrationError(msg)
    source = UserDataSource(
        key=key,
        owner=owner,
        export=export,
        erase=erase,
        left_out=tuple(left_out),
        kept_reason=kept_reason,
    )
    return (registry or get_user_data_registry()).add(source)


def _column_names(model: type) -> list[str]:
    return [attr.key for attr in inspect(model).column_attrs]


def table_source(
    model: type,
    *,
    owner: str,
    name: str | None = None,
    user_column: str = "user_id",
    exclude: Iterable[str] = (),
    erase: EraseMode | None = "soft_delete",
    kept_reason: str = "",
) -> UserDataSource:
    """Build a source for a table whose rows carry their user's id.

    The export is every row whose ``user_column`` is the user's id, soft-deleted
    ones included (they are still kept), with every column but ``exclude``.
    ``erase`` is how the rows go when the user deletes their data:
    ``"soft_delete"`` (the default, and the rule for app tables) sets
    ``deleted_at``; ``"delete"`` removes them, for rows nothing points at that
    must stop working (sign-in material, credentials); ``None`` keeps them,
    with a ``kept_reason``.
    """
    table = model.__tablename__  # type: ignore[attr-defined]
    key = f"{owner}.{name or table.removeprefix(f'{owner}_')}"
    columns = _column_names(model)
    if user_column not in columns:
        msg = f"{model.__name__} has no column {user_column!r} for {key!r}."
        raise UserDataRegistrationError(msg)
    if erase == "soft_delete" and not is_soft_deletable(model):
        msg = (
            f"{model.__name__} has no deleted_at, so {key!r} can't be soft-deleted: "
            "add SoftDeleteMixin, or pass erase='delete' or erase=None."
        )
        raise UserDataRegistrationError(msg)
    if erase is None and not kept_reason:
        msg = f"User-data source {key!r} has no eraser; say why its rows are kept."
        raise UserDataRegistrationError(msg)
    dropped = tuple(sorted(set(exclude)))
    unknown = sorted(set(dropped) - set(columns))
    if unknown:
        msg = f"{model.__name__} has no columns {', '.join(unknown)} to leave out of {key!r}."
        raise UserDataRegistrationError(msg)
    kept_columns = [c for c in columns if c not in dropped]
    user_id_column = getattr(model, user_column)

    async def _export(db: AsyncSession, user: User) -> list[dict[str, Any]]:
        rows = await db.execute(select(model).where(user_id_column == user.id))
        return [{c: getattr(row, c) for c in kept_columns} for row in rows.scalars()]

    eraser: Eraser | None = None
    if erase == "soft_delete":

        async def _soft_delete(db: AsyncSession, user: User) -> int:
            result = await db.execute(
                update(model)
                .where(user_id_column == user.id, model.deleted_at.is_(None))  # type: ignore[attr-defined]
                .values(deleted_at=datetime.now(UTC))
                .execution_options(synchronize_session="fetch")
            )
            return int(result.rowcount)  # type: ignore[attr-defined]

        eraser = _soft_delete
    elif erase == "delete":

        async def _delete(db: AsyncSession, user: User) -> int:
            result = await db.execute(
                delete(model)
                .where(user_id_column == user.id)
                .execution_options(synchronize_session="fetch")
            )
            return int(result.rowcount)  # type: ignore[attr-defined]

        eraser = _delete

    return UserDataSource(
        key=key,
        owner=owner,
        export=_export,
        erase=eraser,
        left_out=dropped,
        kept_reason=kept_reason,
        spec=(model, key, user_column, dropped, erase, kept_reason),
    )


def register_user_table(
    model: type,
    *,
    owner: str,
    name: str | None = None,
    user_column: str = "user_id",
    exclude: Iterable[str] = (),
    erase: EraseMode | None = "soft_delete",
    kept_reason: str = "",
    registry: UserDataRegistry | None = None,
) -> UserDataSource:
    """Register a table keyed on a user id; see :func:`table_source`."""
    source = table_source(
        model,
        owner=owner,
        name=name,
        user_column=user_column,
        exclude=exclude,
        erase=erase,
        kept_reason=kept_reason,
    )
    return (registry or get_user_data_registry()).add(source)


# ---------------------------------------------------------------------------
# Export and erase
# ---------------------------------------------------------------------------


def _scalar(value: Any) -> Any:
    if isinstance(value, datetime):
        # SQLite hands back naive datetimes; every stored time is UTC.
        value = (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()
    elif isinstance(value, date):
        value = value.isoformat()
    elif isinstance(value, enum.Enum):
        value = value.value
    elif not (value is None or isinstance(value, bool | int | float | str)):
        value = str(value)  # Decimal, UUID and anything else JSON can't hold
    return value


def _jsonable(value: Any, path: str, dropped: list[str]) -> Any:
    """``value`` as JSON-able data, without secret-looking fields (named in ``dropped``)."""
    if isinstance(value, dict):
        kept = {}
        for name, item in value.items():
            field = f"{path}.{name}" if path else str(name)
            if _SECRET_FIELD.search(str(name)):
                dropped.append(field)
                continue
            kept[str(name)] = _jsonable(item, field, dropped)
        return kept
    if isinstance(value, list | tuple | set | frozenset):
        return [_jsonable(item, path, dropped) for item in value]
    return _scalar(value)


async def export_user_data(
    db: AsyncSession, user: User, *, registry: UserDataRegistry | None = None
) -> dict[str, Any]:
    """Return everything the registered sources keep about ``user``, as JSON-able data."""
    sources: dict[str, Any] = {}
    for source in (registry or get_user_data_registry()).sources:
        dropped: list[str] = []
        rows = [_jsonable(row, "", dropped) for row in await source.export(db, user)]
        sources[source.key] = {
            "rows": rows,
            "left_out": sorted(set(source.left_out) | set(dropped)),
        }
        if source.erase is None:
            sources[source.key]["kept_on_delete"] = source.kept_reason
    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "user_id": user.id,
        "never_exported": NEVER_EXPORTED,
        "sources": sources,
    }


@dataclass(frozen=True)
class EraseResult:
    """What :func:`erase_user_data` did: rows per source, and the sources kept."""

    erased: dict[str, int]
    kept: tuple[str, ...]


async def erase_user_data(
    db: AsyncSession, user: User, *, registry: UserDataRegistry | None = None
) -> EraseResult:
    """Run every registered eraser for ``user``, in the caller's transaction."""
    erased: dict[str, int] = {}
    kept: list[str] = []
    for source in (registry or get_user_data_registry()).sources:
        if source.erase is None:
            kept.append(source.key)
            continue
        erased[source.key] = await source.erase(db, user)
    await db.flush()
    return EraseResult(erased=erased, kept=tuple(kept))


# ---------------------------------------------------------------------------
# Sane's own sources
# ---------------------------------------------------------------------------

_ACCOUNT_FIELDS = (
    "id",
    "email",
    "display_name",
    "username",
    "username_provisional",
    "preferred_language",
    "email_verified_at",
    "is_sane_admin",
    "deleted_at",
    "created_at",
    "updated_at",
)

_CONNECTION_FIELDS = (
    "id",
    "provider_type",
    "name",
    "scope",
    "health_status",
    "last_used_at",
    "created_at",
    "updated_at",
)


async def _export_account(db: AsyncSession, user: User) -> list[dict[str, Any]]:
    return [{field: getattr(user, field) for field in _ACCOUNT_FIELDS}]


async def _erase_account(db: AsyncSession, user: User) -> int:
    """Clear the profile and the password; the email stays, so it stays taken.

    The username can be personal, so it gives way to a fresh provisional
    one (every account has a username); the old name is free again.
    """
    user.display_name = None
    user.username = await new_provisional_username(db)
    user.username_provisional = True
    user.preferred_language = None
    user.hashed_password = None
    return 1


async def _user_connections(db: AsyncSession, user: User) -> list[Any]:
    from sane_core.connections.models import Connection, OwnerKind  # noqa: PLC0415

    rows = await db.execute(
        select(Connection).where(
            Connection.owner_kind == OwnerKind.USER.value, Connection.owner_id == user.id
        )
    )
    return list(rows.scalars())


async def _export_connections(db: AsyncSession, user: User) -> list[dict[str, Any]]:
    return [
        {field: getattr(connection, field) for field in _CONNECTION_FIELDS}
        for connection in await _user_connections(db, user)
    ]


async def _erase_connections(db: AsyncSession, user: User) -> int:
    """Delete the user's connections: credentials no one can use any more."""
    from sane_core.connections.service import delete_connection  # noqa: PLC0415

    connections = await _user_connections(db, user)
    for connection in connections:
        await delete_connection(db, owner=user, connection=connection, actor=user)
    return len(connections)


def sane_sources() -> list[UserDataSource]:
    """Sane's own tables that keep rows belonging to a user."""
    # Imported here: these modules import the users table, which this module
    # sits beside.
    from sane_core.auth.models import ExternalIdentity, Session  # noqa: PLC0415
    from sane_core.content.models import Media, Post, Tag  # noqa: PLC0415
    from sane_core.registry.models import RegisteredApp  # noqa: PLC0415
    from sane_core.tenancy.models import Membership  # noqa: PLC0415
    from sane_core.themes.models import Theme  # noqa: PLC0415
    from sane_core.users.picture import erase_picture, export_picture  # noqa: PLC0415

    content_kept = "Kept for now: this table has no soft delete yet, so an admin removes it."
    return [
        UserDataSource(
            key="sane.account",
            owner=SANE,
            export=_export_account,
            erase=_erase_account,
            left_out=("hashed_password",),
        ),
        UserDataSource(
            key="sane.profile_picture",
            owner=SANE,
            export=export_picture,
            erase=erase_picture,
        ),
        table_source(
            Session,
            owner=SANE,
            name="sessions",
            exclude=("token_hash",),
            erase=None,
            kept_reason="Deleting the account ends every session.",
        ),
        table_source(
            ExternalIdentity,
            owner=SANE,
            name="sign_in_identities",
            erase=None,
            kept_reason="Kept so a deleted account can't be signed in to again.",
        ),
        table_source(
            Membership,
            owner=SANE,
            name="group_memberships",
            erase=None,
            kept_reason="Groups keep their member history; a deleted account can't sign in.",
        ),
        UserDataSource(
            key="sane.connections",
            owner=SANE,
            export=_export_connections,
            erase=_erase_connections,
            left_out=("encrypted_credentials", "key_version"),
        ),
        table_source(
            Post,
            owner=SANE,
            name="posts",
            user_column="owner_id",
            erase=None,
            kept_reason=content_kept,
        ),
        table_source(
            Tag,
            owner=SANE,
            name="tags",
            user_column="owner_id",
            erase=None,
            kept_reason=content_kept,
        ),
        table_source(
            Media,
            owner=SANE,
            name="media",
            user_column="owner_id",
            erase=None,
            kept_reason=content_kept,
        ),
        table_source(
            Theme,
            owner=SANE,
            name="themes",
            user_column="owner_id",
            erase=None,
            kept_reason=content_kept,
        ),
        table_source(
            RegisteredApp,
            owner=SANE,
            name="registered_apps",
            user_column="owner_id",
            erase=None,
            kept_reason="Other apps rely on their registration; an admin removes it.",
        ),
    ]
