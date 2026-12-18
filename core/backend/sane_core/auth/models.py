# SPDX-License-Identifier: Apache-2.0
"""User + Session + ExternalIdentity + MagicLinkToken + two-step ORM models.

All primary keys are UUIDs (per KICKOFF §Database). All timestamps are
timezone-aware UTC. Session tokens are stored as SHA-256 hashes — the raw
token lives only in the cookie. Magic-link tokens are also stored as
SHA-256 hashes — the raw token lives only in the emailed URL. A two-step
authenticator's TOTP secret is encrypted with the connections keys
(:mod:`sane_core.connections.crypto`); recovery codes are SHA-256 hashes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from sane_core.auth.username_rules import PROVIDERS_WITH_USERNAME, random_provisional_username
from sane_core.database import (
    Base,
    JSONDocument,
    SoftDeleteMixin,
    new_uuid,
    timestamp_column,
)

if TYPE_CHECKING:
    pass


class User(Base, SoftDeleteMixin):
    """An authenticated operator of this Sane instance.

    ``hashed_password`` is nullable because OAuth- and magic-link-born
    accounts have no password at all. A user with ``hashed_password IS
    NULL`` is refused on password login with the standard neutral 401 —
    no enumeration through the password surface.
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # When an identity provider or a magic link last proved this user owns
    # ``email``. NULL for a password-only signup, which never proves it. A
    # verified login that lands on an unverified row wipes its password and
    # sessions first (see ``get_or_create_user_by_verified_email``).
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Sane admin role — gates the Developer Tools capability (ADR-0008). False
    # for every user by default; set via `python -m sane_core.cli admin grant`.
    # NOTE: post-Sane-rename, this will rename to `is_sane_admin` per ADR_S0010
    # (Accepted 2026-06-17). Tracked as a separate cleanup PR.
    is_sane_admin: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    # The name shown for this user in the UI. NULL means "use the username"
    # (see :func:`sane_core.users.names.user_label`).
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Every account has a username, unique ignoring case (the
    # ``uq_users_username_lower`` index on ``lower(username)``): it names the
    # person in labels and in other apps' records. Authentik sends it
    # (``preferred_username``) and owns it; a person types it at a password
    # sign-up; otherwise Sane gives a provisional one (``user-`` and 8 random
    # hex digits) and ``username_provisional`` asks the person to choose.
    # Rules: :mod:`sane_core.auth.username_rules`; changes:
    # :mod:`sane_core.auth.usernames`.
    username: Mapped[str] = mapped_column(String(150), nullable=False)
    # True while ``username`` is a provisional name Sane made up: the console
    # asks the person to choose one (unless Authentik owns it).
    username_provisional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    # A BCP-47 tag (``en``, ``es-MX``) whose language Sane ships; NULL means
    # "no preference" (the browser's language wins). Validated in
    # :mod:`sane_core.users.languages`.
    preferred_language: Mapped[str | None] = mapped_column(String(35), nullable=True)
    # The optional profile picture: media-store ids of its two cleaned WebP
    # files (512 and 128 px square). NULL means no picture; the screens show
    # initials. The bytes live in the media store, never here; see
    # :mod:`sane_core.users.picture`.
    picture_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    picture_small_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Soft delete (``deleted_at`` and ``is_deleted`` come from SoftDeleteMixin).
    # A deleted user can't sign in by any method or be invited, and has no
    # sessions; the row and everything pointing at it are kept. Set through
    # :func:`sane_core.users.service.soft_delete_user`, never directly.

    created_at: Mapped[datetime] = timestamp_column()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    sessions: Mapped[list[Session]] = relationship(
        "Session",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    identities: Mapped[list[ExternalIdentity]] = relationship(
        "ExternalIdentity",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    def __init__(self, **kwargs: Any) -> None:
        # An account made without a username (by an app, a test, a script)
        # still gets one: a provisional name, flagged so the person chooses.
        # Sane's own sign-ups go through create_user, which also makes sure
        # the name is free.
        if kwargs.get("username") is None:
            kwargs["username"] = random_provisional_username()
            kwargs["username_provisional"] = True
        super().__init__(**kwargs)

    @property
    def username_owned_by_provider(self) -> bool:
        """Whether a sign-in provider (Authentik) owns this user's username."""
        return any(i.provider in PROVIDERS_WITH_USERNAME for i in self.identities)

    @property
    def username_editable(self) -> bool:
        """Whether the person may choose their username in Sane now.

        Only a provisional name can be replaced, and never one a provider
        owns: Authentik replaces it at the next sign-in there.
        """
        return self.username_provisional and not self.username_owned_by_provider

    def __repr__(self) -> str:
        return f"<User id={self.id!r} email={self.email!r}>"


# Usernames are unique ignoring case: "Pat" and "pat" are one name.
Index("uq_users_username_lower", sa.func.lower(User.username), unique=True)


class Session(Base):
    """Server-side session record.

    The ``token_hash`` column stores SHA-256 of the raw session token. The raw
    token lives only in the httpOnly cookie; even a database leak does not
    hand session cookies to an attacker.
    """

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    # Minimal audit trail for security review — intentionally lightweight.
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)  # IPv6 fits in 45

    # The group this session is working in (apps with groups). NULL until the
    # user picks one; the firewall still checks membership on every request.
    active_tenant_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("tenants.id", ondelete="SET NULL"), nullable=True
    )

    # True while the user still owes the second step of a two-step sign-in.
    # A pending session is not signed in: :func:`get_session_by_token` skips
    # it, so only the second-step route (which reads it on purpose) sees it.
    # It lives for ``TWO_STEP_PENDING_MINUTES``; the second step clears this,
    # gives the session its full lifetime and a new token.
    two_step_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )

    # The groups the sign-in provider said this person is in, and when it said
    # so. Set only by a provider that sends a groups claim (Authentik), and
    # refreshed each time the person signs in there again. NULL for a session
    # opened any other way. Read them through
    # :func:`sane_core.auth.service.provider_groups_for`, which treats a list
    # older than ``PROVIDER_GROUPS_MAX_AGE_MINUTES`` as stale, so someone
    # removed from a group at the provider loses it here within that time.
    provider_groups: Mapped[list[str] | None] = mapped_column(JSONDocument, nullable=True)
    provider_groups_from: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider_groups_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = timestamp_column()

    user: Mapped[User] = relationship("User", back_populates="sessions", lazy="selectin")

    def is_expired(self, *, now: datetime | None = None) -> bool:
        """Return True if this session has passed its expiry."""
        reference = now or datetime.now(UTC)
        # Postgres hands back aware datetimes; a naive one (set in Python) is UTC.
        expires = self.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return reference >= expires

    def __repr__(self) -> str:
        return f"<Session id={self.id!r} user_id={self.user_id!r} expired={self.is_expired()}>"


class ExternalIdentity(Base):
    """A link between a User and an outside identity provider (Google or Microsoft).

    Keyed by ``(provider, subject)`` — provider ``sub`` is the only stable
    identifier across email changes at the provider. Email is the cross-
    method join handled at the User level; here we only record the email
    seen at link time for audit/debug, never for lookup.

    State: created once at first provider sign-in; never mutated except
    ``updated_at`` / ``email_at_link`` refresh on subsequent logins.

    Microsoft-only: ``tenant_id`` stores the ID-token ``tid`` claim so we
    can enforce :setting:`AUTH_MICROSOFT_ACCOUNT_TYPES` deterministically
    on every callback. Nullable because Google identities don't carry it.
    """

    __tablename__ = "external_identities"
    __table_args__ = (
        UniqueConstraint("provider", "subject", name="uq_external_identities_provider_subject"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    email_at_link: Mapped[str] = mapped_column(String(255), nullable=False)
    # Microsoft-only: ID-token `tid` claim (verified consumer vs work/school).
    # Nullable so Google rows (and any future identity-only providers) leave it empty.
    tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = timestamp_column()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    user: Mapped[User] = relationship("User", back_populates="identities", lazy="selectin")

    def __repr__(self) -> str:
        return (
            f"<ExternalIdentity id={self.id!r} provider={self.provider!r} user_id={self.user_id!r}>"
        )


class MagicLinkToken(Base):
    """A short-lived, single-use sign-in credential tied to an email address.

    ``token_hash`` stores SHA-256 of the raw token (Constitution III: never
    JWT for local auth; tokens at rest are hashes, not raw values).
    ``used_at`` is set exactly once on consumption via an atomic UPDATE
    (see :mod:`sane_core.plugins.builtin.oauth_connect.magic_link`). Issuing a new link invalidates all
    prior unexpired links for the same email (newest wins — Slack/Notion
    pattern, FR-006).

    Not a foreign key to users: the account may not exist yet at issue
    time. The user is created on consumption if needed.
    """

    __tablename__ = "magic_link_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = timestamp_column()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    def __repr__(self) -> str:
        return (
            f"<MagicLinkToken id={self.id!r} email={self.email!r} used={self.used_at is not None}>"
        )


class TotpAuthenticator(Base):
    """A user's authenticator app for two-step sign-in (one per user).

    ``encrypted_secret`` is the base32 TOTP secret, Fernet-encrypted with the
    connections keys; ``key_version`` records which key (so key rotation
    works as it does for connections). Enrollment writes the row with
    ``confirmed_at`` NULL; two-step is on only once a code confirms it.
    ``last_used_step`` is the TOTP time step of the last accepted code: a
    code for that step or an earlier one is refused, so a code works once.
    """

    __tablename__ = "totp_authenticators"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    encrypted_secret: Mapped[str] = mapped_column(Text, nullable=False)
    key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    created_at: Mapped[datetime] = timestamp_column()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    @property
    def is_confirmed(self) -> bool:
        return self.confirmed_at is not None

    def __repr__(self) -> str:
        return f"<TotpAuthenticator user_id={self.user_id!r} confirmed={self.is_confirmed}>"


class TwoStepRecoveryCode(Base):
    """One single-use recovery code for two-step sign-in.

    Only the SHA-256 of the normalized code is stored (a code carries 80
    random bits, so a fast hash is enough, as for service keys). ``used_at``
    is set when the code is spent; regenerating replaces every row.
    """

    __tablename__ = "two_step_recovery_codes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = timestamp_column()

    def __repr__(self) -> str:
        return f"<TwoStepRecoveryCode user_id={self.user_id!r} used={self.used_at is not None}>"
