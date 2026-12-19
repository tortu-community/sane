# SPDX-License-Identifier: Apache-2.0
"""Auth business logic — password hashing, session creation, user lookup,
external-identity linking.

Security notes:
- Passwords hashed with Argon2id via pwdlib. Hashes from before the swap
  (bcrypt, cost 12) still verify and are rehashed to Argon2id at the next
  successful login (:func:`verify_and_upgrade_password`).
- Session tokens generated via ``secrets.token_hex(32)`` (64 hex chars, 32 bytes)
- Only SHA-256 of the token lives in the DB; the raw token lives only in the cookie
- Never log passwords, raw tokens, or token_hash values
- ``User.hashed_password IS NULL`` is a valid state for OAuth/magic-link-born
  accounts; :func:`verify_password` treats it as refusal (FR-009 / spec
  Assumptions — no enumeration through the password surface).
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from pwdlib.hashers.argon2 import Argon2Hasher
from pwdlib.hashers.bcrypt import BcryptHasher
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.audit.service import record_audit
from sane_core.auth.models import ExternalIdentity, Session, TotpAuthenticator, User
from sane_core.auth.passwords import check_new_password
from sane_core.auth.signup import check_signup_allowed
from sane_core.auth.username_rules import UsernameTakenError, check_chosen_username
from sane_core.auth.usernames import new_provisional_username, username_taken
from sane_core.config import get_settings
from sane_core.errors import SaneError

# First hasher hashes; the rest only verify. bcrypt verifies hashes written
# by the old passlib context so existing users can still sign in.
_PASSWORD_HASH = PasswordHash((Argon2Hasher(), BcryptHasher(rounds=12)))


class AccountDeletedError(SaneError):
    """The account was deleted, so it can't sign in.

    Raised by :func:`create_session` and
    :func:`get_or_create_user_by_verified_email`, the two steps every sign-in
    method goes through, so no method (password, OAuth, magic link, or one
    added later) can open a session for a deleted user. The password route
    answers its usual neutral 401 instead, so it reveals nothing.
    """

    slug = "account_deleted"
    status = 403

    def __init__(self) -> None:
        super().__init__(key="sane.error.account_deleted")


# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------


def hash_password(plain_password: str) -> str:
    """Return an Argon2id hash of the plain password."""
    return _PASSWORD_HASH.hash(plain_password)


def verify_and_upgrade_password(
    plain_password: str, hashed_password: str | None
) -> tuple[bool, str | None]:
    """Check a password; return ``(ok, new_hash)``.

    ``new_hash`` is set when the stored hash uses an older scheme (bcrypt)
    and should be replaced. A ``hashed_password`` of ``None`` or ``""``
    (OAuth/magic-link-born accounts with no password set), or one in an
    unknown format, returns ``(False, None)``: the route layer raises the
    standard neutral 401, so the password surface stays indistinguishable
    from "wrong password" / "unknown user" (FR-009).
    """
    if not hashed_password:
        return False, None
    try:
        return _PASSWORD_HASH.verify_and_update(plain_password, hashed_password)
    except UnknownHashError:
        return False, None


def verify_password(plain_password: str, hashed_password: str | None) -> bool:
    """Return True if the plain password matches the stored hash."""
    ok, _ = verify_and_upgrade_password(plain_password, hashed_password)
    return ok


# ---------------------------------------------------------------------------
# Changing a password
# ---------------------------------------------------------------------------


class NoPasswordError(SaneError):
    """The account signs in without a password (Google, Microsoft or an email link)."""

    slug = "no_password"
    status = 409

    def __init__(self) -> None:
        super().__init__(key="sane.error.no_password")


class WrongPasswordError(SaneError):
    """The current password given with a password change isn't the account's.

    403, not 401: the caller is signed in, and a 401 would sign them out of
    the screens.
    """

    slug = "wrong_password"
    status = 403

    def __init__(self) -> None:
        super().__init__(key="sane.error.wrong_password")


async def change_password(
    db: AsyncSession,
    user: User,
    *,
    current_password: str,
    new_password: str,
    keep_session: Session,
) -> int:
    """Change *user*'s password; return how many of their other sessions ended.

    Checks *current_password* against the stored hash the way sign-in does
    (Argon2id, or a legacy bcrypt hash), then the new password's rules
    (:func:`sane_core.auth.passwords.check_new_password`), stores an
    Argon2id hash of *new_password*, and ends every session of the user
    except *keep_session* (the one making the change), pending two-step
    sessions included. Records ``user.password.change``.

    Raises :class:`NoPasswordError` for an account with no password,
    :class:`WrongPasswordError` when *current_password* is wrong (nothing
    changes; the caller records ``user.password.change_fail`` with
    :func:`record_failed_password_change`), and
    :class:`~sane_core.auth.passwords.CommonPasswordError` for a common new
    password.
    """
    if not user.hashed_password:
        raise NoPasswordError
    ok, _ = verify_and_upgrade_password(current_password, user.hashed_password)
    if not ok:
        raise WrongPasswordError
    check_new_password(new_password)
    user.hashed_password = hash_password(new_password)
    ended = await db.execute(
        delete(Session).where(Session.user_id == user.id, Session.id != keep_session.id)
    )
    await db.flush()
    await record_audit(
        db,
        action="user.password.change",
        actor=user,
        target_kind="user",
        target_id=user.id,
        details={"other_sessions_ended": ended.rowcount},
    )
    # The bulk delete bypasses the ORM; reload the user's sessions so the
    # identity map matches the database.
    await db.refresh(user, attribute_names=["sessions"])
    return ended.rowcount


async def record_failed_password_change(db: AsyncSession, user: User) -> None:
    """Record a password change refused for a wrong current password."""
    await record_audit(
        db,
        action="user.password.change_fail",
        actor=user,
        target_kind="user",
        target_id=user.id,
    )


# ---------------------------------------------------------------------------
# Session token handling
# ---------------------------------------------------------------------------


def generate_session_token() -> str:
    """Return a fresh 64-hex-character session token."""
    return secrets.token_hex(32)


def hash_session_token(raw_token: str) -> str:
    """Return SHA-256 hex digest of a raw session token (DB-safe form)."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# User lookup + creation
# ---------------------------------------------------------------------------


def _normalize_email(email: str) -> str:
    """Return the canonical lowercased + stripped form used in DB lookups."""
    return email.strip().lower()


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    """Return the user matching ``email`` (case-insensitive) or None."""
    stmt = select(User).where(User.email == _normalize_email(email))
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def create_user(
    db: AsyncSession,
    *,
    email: str,
    password: str | None = None,
    email_verified: bool = False,
    username: str | None = None,
) -> User:
    """Create and persist a new user.

    ``password`` is optional: OAuth- and magic-link-born accounts have no
    password at all, so ``hashed_password`` is stored as NULL. Password-
    based registration still passes a value here and gets Argon2id-hashed
    before persisting.

    Every account has a username. Pass ``username`` when the person typed
    one: it follows :func:`~sane_core.auth.username_rules.check_chosen_username`
    (:class:`~sane_core.auth.username_rules.InvalidUsernameError`) and must be
    free (:class:`~sane_core.auth.username_rules.UsernameTakenError`). Without
    one the account gets a provisional name (``user-`` and 8 random hex
    digits, nothing from the email) and ``username_provisional``, so the
    person is asked to choose; an Authentik sign-in replaces it with the
    name Authentik sends.

    Caller is responsible for checking that no user with this email exists —
    this function will raise an IntegrityError if the email is already taken.

    Pass ``email_verified=True`` only when an identity provider or a magic
    link has proved the caller owns ``email``.
    """
    if username is None:
        name = await new_provisional_username(db)
        provisional = True
    else:
        name = check_chosen_username(username)
        if await username_taken(db, name):
            raise UsernameTakenError
        provisional = False
    user = User(
        email=_normalize_email(email),
        hashed_password=hash_password(password) if password is not None else None,
        email_verified_at=datetime.now(UTC) if email_verified else None,
        username=name,
        username_provisional=provisional,
        # Known empty, so reading it (username_editable) never needs a load.
        identities=[],
    )
    db.add(user)
    await db.flush()
    return user


# ---------------------------------------------------------------------------
# External identity linking (research.md R5)
# ---------------------------------------------------------------------------


async def get_user_by_external_identity(
    db: AsyncSession, *, provider: str, subject: str
) -> User | None:
    """Return the User linked to ``(provider, subject)`` or None."""
    stmt = (
        select(ExternalIdentity)
        .where(ExternalIdentity.provider == provider)
        .where(ExternalIdentity.subject == subject)
    )
    result = await db.execute(stmt)
    identity = result.scalar_one_or_none()
    return identity.user if identity is not None else None


async def get_or_create_user_by_verified_email(
    db: AsyncSession,
    *,
    email: str,
    provider: str | None = None,
    subject: str | None = None,
    tenant_id: str | None = None,
    email_verified: bool = True,
) -> tuple[User, bool]:
    """Identity-first lookup with automatic linking per research.md R5.

    Lookup order (only the first match returns):

    1. ``(provider, subject)`` external_identities row → return that user
       (also touches ``email_at_link`` / ``tenant_id`` so subsequent logins
       reflect the latest provider data).
    2. ``users.email == normalized(email)`` → link a new ExternalIdentity
       row onto that user (auto-link on matching verified email, spec
       Assumptions). If that user's email was never verified (a password
       signup), anyone could have created it, so its password is wiped and
       its sessions are revoked before the link: the verified owner takes
       the account over, never the other way round.
    3. No match → create a fresh User with ``hashed_password=NULL`` and a
       fresh ExternalIdentity, if the sign-up gate
       (:func:`sane_core.auth.signup.check_signup_allowed`) lets this email
       have an account; otherwise :class:`~sane_core.auth.signup.SignupNotAllowedError`.

    For magic-link callers, pass ``provider=None`` / ``subject=None`` —
    only steps 2 and 3 apply (email-only lookup, no identity row).

    Pass ``email_verified=False`` when the provider's email claim isn't
    proof the caller owns the address (a Microsoft work or school account
    without ``xms_edov``). Only the sign-up gate reads it: such an email
    can't match the sign-up allowlist or an invite.

    Returns:
        (user, created). ``created`` is True iff a new User row was
        inserted in step 3 — useful for audit logging.

    Raises:
        ValueError if ``provider`` is set without ``subject`` (or vice
        versa) — the two are inseparable per the UNIQUE constraint.
    """
    if (provider is None) != (subject is None):
        msg = "provider and subject must both be set or both be None"
        raise ValueError(msg)

    normalized_email = _normalize_email(email)

    # Step 1: identity-first lookup (OAuth only).
    if provider is not None and subject is not None:
        user = await get_user_by_external_identity(db, provider=provider, subject=subject)
        if user is not None:
            if user.deleted_at is not None:
                raise AccountDeletedError
            # Refresh the email-at-link audit field — provider email may have
            # changed since the identity row was created.
            await _touch_identity(
                db,
                provider=provider,
                subject=subject,
                email_at_link=normalized_email,
                tenant_id=tenant_id,
            )
            return user, False

    # Step 2: email match → link identity if applicable.
    user = await get_user_by_email(db, normalized_email)
    if user is not None:
        if user.deleted_at is not None:
            raise AccountDeletedError
        if user.email_verified_at is None:
            await _claim_unverified_account(db, user)
        if provider is not None and subject is not None:
            await _create_identity(
                db,
                user=user,
                provider=provider,
                subject=subject,
                email_at_link=normalized_email,
                tenant_id=tenant_id,
            )
        return user, False

    # Step 3: brand-new account (no password), if the sign-up gate allows it.
    await check_signup_allowed(db, email=normalized_email, email_verified=email_verified)
    user = await create_user(db, email=normalized_email, password=None, email_verified=True)
    if provider is not None and subject is not None:
        await _create_identity(
            db,
            user=user,
            provider=provider,
            subject=subject,
            email_at_link=normalized_email,
            tenant_id=tenant_id,
        )
    return user, True


async def _claim_unverified_account(db: AsyncSession, user: User) -> None:
    """Hand an unverified account to the owner a verified login just proved.

    A password signup never proves the email, so an attacker can register
    a victim's address first and wait (pre-account takeover). When the real
    owner then signs in through a provider or a magic link, drop the
    password and every open session so whoever registered it is locked out.
    """
    user.hashed_password = None
    user.email_verified_at = datetime.now(UTC)
    await db.execute(delete(Session).where(Session.user_id == user.id))
    await db.flush()


async def _create_identity(
    db: AsyncSession,
    *,
    user: User,
    provider: str,
    subject: str,
    email_at_link: str,
    tenant_id: str | None,
) -> ExternalIdentity:
    """Insert and flush a new ExternalIdentity row.

    Linked through the relationship, so ``user.identities`` (and with it
    ``user.username_owned_by_provider``) sees it at once.
    """
    identity = ExternalIdentity(
        user=user,
        provider=provider,
        subject=subject,
        email_at_link=email_at_link,
        tenant_id=tenant_id,
    )
    db.add(identity)
    await db.flush()
    return identity


async def _touch_identity(
    db: AsyncSession,
    *,
    provider: str,
    subject: str,
    email_at_link: str,
    tenant_id: str | None,
) -> None:
    """Refresh ``email_at_link`` / ``tenant_id`` on an existing identity row.

    ``updated_at`` is bumped by the SQLAlchemy ``onupdate`` hook automatically.
    Used on re-login so the audit fields stay current.
    """
    stmt = (
        select(ExternalIdentity)
        .where(ExternalIdentity.provider == provider)
        .where(ExternalIdentity.subject == subject)
    )
    result = await db.execute(stmt)
    identity = result.scalar_one_or_none()
    if identity is None:  # pragma: no cover — caller verified existence
        return
    identity.email_at_link = email_at_link
    if tenant_id is not None:
        identity.tenant_id = tenant_id
    await db.flush()


# ---------------------------------------------------------------------------
# Session CRUD
# ---------------------------------------------------------------------------


async def user_has_two_step(db: AsyncSession, user_id: str) -> bool:
    """True when the user has a confirmed two-step authenticator."""
    result = await db.execute(
        select(TotpAuthenticator.id).where(
            TotpAuthenticator.user_id == user_id,
            TotpAuthenticator.confirmed_at.is_not(None),
        )
    )
    return result.first() is not None


async def create_session(
    db: AsyncSession,
    *,
    user: User,
    user_agent: str | None = None,
    ip_address: str | None = None,
    ttl_hours: int | None = None,
    second_step_done: bool = False,
    provider_groups: Iterable[object] | None = None,
    provider_groups_from: str | None = None,
) -> tuple[Session, str]:
    """Create a new session for ``user`` and return (Session, raw_token).

    The caller is responsible for setting the cookie with the raw token.
    The DB stores only the SHA-256 hash.

    Every sign-in method opens its session here, so this is where two-step
    sign-in starts: when the user has two-step on, the session is created
    *pending* (``two_step_pending``), lives only ``TWO_STEP_PENDING_MINUTES``,
    and signs nobody in until ``POST /api/v1/auth/two-step/verify`` completes
    it (:func:`complete_two_step_session`). Callers check
    ``session.two_step_pending`` and send the person to the second step.
    ``second_step_done=True`` skips that; only a caller that already holds a
    full session for the same user (the dev automation token) may pass it.

    Pass ``ttl_hours`` to override the default session lifetime — used for
    short-lived automation tokens. Defaults to ``settings.session_expire_hours``.

    Pass ``provider_groups`` (with ``provider_groups_from``, the provider's
    name) when the sign-in provider sent the person's groups; the session keeps
    them with the time, as :func:`provider_groups_for` reads them.

    Raises :class:`AccountDeletedError` for a soft-deleted user.
    """
    if user.deleted_at is not None:
        raise AccountDeletedError
    settings = get_settings()
    raw_token = generate_session_token()
    token_hash = hash_session_token(raw_token)
    pending = not second_step_done and await user_has_two_step(db, user.id)
    if pending:
        lifetime = timedelta(minutes=settings.two_step_pending_minutes)
    else:
        hours = ttl_hours if ttl_hours is not None else settings.session_expire_hours
        lifetime = timedelta(hours=hours)

    session = Session(
        user_id=user.id,
        token_hash=token_hash,
        expires_at=datetime.now(UTC) + lifetime,
        user_agent=user_agent,
        ip_address=ip_address,
        two_step_pending=pending,
    )
    if provider_groups is not None:
        _set_provider_groups(session, provider_groups, provider_groups_from)
    db.add(session)
    await db.flush()
    return session, raw_token


# --- Provider groups ----------------------------------------------------------

#: Most groups a session keeps from one sign-in; any past this are dropped.
PROVIDER_GROUPS_MAX_COUNT = 500
#: Longest group name kept; a longer one is dropped, never cut short.
PROVIDER_GROUP_MAX_LENGTH = 255


def clean_provider_groups(raw: object) -> list[str]:
    """The provider's groups claim as a list of names, or [] when it isn't a list.

    Keeps only non-empty strings up to :data:`PROVIDER_GROUP_MAX_LENGTH`
    characters, without repeats, in the provider's order, and at most
    :data:`PROVIDER_GROUPS_MAX_COUNT` of them. Dropping a name can only take a
    group away, never add one.
    """
    if not isinstance(raw, (list, tuple)):
        return []
    seen: dict[str, None] = {}
    for item in raw:
        if isinstance(item, str) and 0 < len(item) <= PROVIDER_GROUP_MAX_LENGTH:
            seen.setdefault(item, None)
            if len(seen) >= PROVIDER_GROUPS_MAX_COUNT:
                break
    return list(seen)


def _set_provider_groups(session: Session, groups: Iterable[object], source: str | None) -> None:
    session.provider_groups = clean_provider_groups(list(groups))
    session.provider_groups_from = (source or "")[:32] or None
    session.provider_groups_at = datetime.now(UTC)


async def refresh_session_provider_groups(
    db: AsyncSession, session: Session, *, groups: Iterable[object], source: str
) -> str:
    """Store fresh provider groups on a signed-in session; return its new raw token.

    For a person who signs in at the provider again while already signed in
    here as the same user: the session keeps its row, lifetime and finished
    second step, takes the groups just sent, and gets a new token (the old one
    stops working), since what the session may do can have changed.
    """
    raw_token = generate_session_token()
    session.token_hash = hash_session_token(raw_token)
    _set_provider_groups(session, groups, source)
    await db.flush()
    return raw_token


@dataclass(frozen=True)
class ProviderGroups:
    """The groups a sign-in provider said the person is in, as a session keeps them.

    ``fresh`` is False when the session has no provider groups or they are
    older than ``PROVIDER_GROUPS_MAX_AGE_MINUTES``; then :meth:`has` is False
    for every group, and the app can send the person back through the
    provider's sign-in to refresh them.
    """

    groups: frozenset[str]
    source: str | None
    checked_at: datetime | None
    fresh: bool

    def has(self, group: str) -> bool:
        """True only when the groups are fresh and include ``group``."""
        return self.fresh and group in self.groups


def provider_groups_for(session: Session, *, now: datetime | None = None) -> ProviderGroups:
    """Read a session's provider groups, marking them stale past the max age."""
    checked_at = session.provider_groups_at
    if session.provider_groups is None or checked_at is None:
        return ProviderGroups(groups=frozenset(), source=None, checked_at=None, fresh=False)
    if checked_at.tzinfo is None:
        checked_at = checked_at.replace(tzinfo=UTC)
    max_age = timedelta(minutes=get_settings().provider_groups_max_age_minutes)
    current = now or datetime.now(UTC)
    fresh = timedelta(0) <= current - checked_at <= max_age
    return ProviderGroups(
        groups=frozenset(clean_provider_groups(session.provider_groups)),
        source=session.provider_groups_from,
        checked_at=checked_at,
        fresh=fresh,
    )


async def _session_for_token(db: AsyncSession, raw_token: str) -> Session | None:
    """The unexpired session for the token, of a user who isn't deleted, or None."""
    token_hash = hash_session_token(raw_token)
    stmt = select(Session).where(Session.token_hash == token_hash)
    result = await db.execute(stmt)
    session = result.scalar_one_or_none()
    if session is None or session.is_expired() or session.user.deleted_at is not None:
        return None
    return session


async def get_session_by_token(db: AsyncSession, raw_token: str) -> Session | None:
    """Return the (unexpired) signed-in Session matching the raw token, or None.

    Expired sessions return None and are NOT auto-deleted here — a separate
    sweep can prune them in Phase 2+. A session of a soft-deleted user also
    returns None (deleting a user removes its sessions; this is the backstop).
    A session still waiting for its second step returns None too: it is not
    signed in, so no route, dependency or firewall that reads sessions
    through here treats it as one. Only :func:`get_pending_session_by_token`
    returns it.
    """
    session = await _session_for_token(db, raw_token)
    if session is None or session.two_step_pending:
        return None
    return session


async def get_pending_session_by_token(db: AsyncSession, raw_token: str) -> Session | None:
    """Return the unexpired session waiting for its second step, or None."""
    session = await _session_for_token(db, raw_token)
    if session is None or not session.two_step_pending:
        return None
    return session


async def complete_two_step_session(db: AsyncSession, session: Session) -> str:
    """Finish a pending session after its second step; return its new raw token.

    The session gets its full lifetime and a fresh token (the pending token
    stops working), so nothing learned before the second step carries over.
    """
    raw_token = generate_session_token()
    session.token_hash = hash_session_token(raw_token)
    session.two_step_pending = False
    session.expires_at = datetime.now(UTC) + timedelta(hours=get_settings().session_expire_hours)
    await db.flush()
    return raw_token


async def delete_session_by_token(db: AsyncSession, raw_token: str) -> bool:
    """Delete the session matching the raw token. Return True if one was deleted.

    Idempotent — returns False if no matching session exists. Logout can call
    this without checking first.
    """
    token_hash = hash_session_token(raw_token)
    stmt = select(Session).where(Session.token_hash == token_hash)
    result = await db.execute(stmt)
    session = result.scalar_one_or_none()
    if session is None:
        return False
    await db.delete(session)
    await db.flush()
    return True
