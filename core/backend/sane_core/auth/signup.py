# SPDX-License-Identifier: Apache-2.0
"""The sign-up gate: who may get an account at all.

``SIGNUP_MODE`` picks the rule:

* ``open`` (the default): anyone may sign up.
* ``allowlist``: an address in ``SIGNUP_ALLOWED_EMAILS``, or one at a domain in
  ``SIGNUP_ALLOWED_DOMAINS`` (exact match), may sign up; so may someone
  holding an invite.
* ``invite_only``: only someone holding an invite may sign up.

:func:`check_signup_allowed` runs wherever an account is *created*: password
register (:mod:`sane_core.auth.router`) and the verified-email path every
other method goes through (:func:`sane_core.auth.service.get_or_create_user_by_verified_email`,
used by magic link, Google, Microsoft and Authentik). Signing in to an account that
already exists is never gated.

What counts as proof:

* The list only admits an email that was **proved** (a magic link, Google's
  or Authentik's ``email_verified``, a Microsoft personal account or a token with
  ``xms_edov``). A password sign-up proves nothing about its email, so on its
  own it can't match the list.
* An invite is proof of its email. With a proved email, any open invite to
  that address counts. A password sign-up must carry the invite's token
  (``invite_token``), which only the inbox the invite was sent to has.

Every refusal is the same :class:`SignupNotAllowedError` (``signup_not_allowed``,
403), so the answer says nothing about who is on the list or who has an invite.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sane_core.config import Settings, get_settings
from sane_core.errors import SaneError

logger = logging.getLogger(__name__)


class SignupNotAllowedError(SaneError):
    """This app doesn't let that person create an account."""

    slug = "signup_not_allowed"
    status = 403

    def __init__(self) -> None:
        super().__init__(
            key="sane.error.signup_not_allowed",
            hint="Ask someone who runs this app for an invite.",
        )


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def email_on_allowlist(email: str, settings: Settings | None = None) -> bool:
    """Whether *email* is listed, or is at a listed domain (exact match)."""
    cfg = settings if settings is not None else get_settings()
    normalized = _normalize_email(email)
    if normalized in cfg.signup_allowed_email_set:
        return True
    _local, sep, domain = normalized.rpartition("@")
    return bool(sep) and domain in cfg.signup_allowed_domain_set


async def _invite_admits(db: AsyncSession, *, email: str, invite_token: str | None) -> bool:
    """An open invite to *email*; with *invite_token*, that very invite."""
    # Imported here: sane_core.tenancy imports sane_core.auth.service at load.
    from sane_core.tenancy.groups import hash_invite_token  # noqa: PLC0415
    from sane_core.tenancy.models import Invite  # noqa: PLC0415

    stmt = select(Invite.id).where(
        Invite.email == email,
        Invite.accepted_at.is_(None),
        Invite.revoked_at.is_(None),
        Invite.expires_at > datetime.now(UTC),
    )
    if invite_token is not None:
        stmt = stmt.where(Invite.token_hash == hash_invite_token(invite_token))
    result = await db.execute(stmt.limit(1))
    return result.scalar_one_or_none() is not None


async def check_signup_allowed(
    db: AsyncSession,
    *,
    email: str,
    email_verified: bool,
    invite_token: str | None = None,
    settings: Settings | None = None,
) -> None:
    """Raise :class:`SignupNotAllowedError` unless *email* may get an account.

    ``email_verified`` says whether the caller proved they own *email*;
    ``invite_token`` is a raw invite token the caller presented (password
    sign-up).
    """
    cfg = settings if settings is not None else get_settings()
    if cfg.signup_mode == "open":
        return
    normalized = _normalize_email(email)
    if email_verified:
        if cfg.signup_mode == "allowlist" and email_on_allowlist(normalized, cfg):
            return
        if await _invite_admits(db, email=normalized, invite_token=None):
            return
    elif invite_token and await _invite_admits(db, email=normalized, invite_token=invite_token):
        return
    logger.info("auth.signup.refused mode=%s verified=%s", cfg.signup_mode, email_verified)
    raise SignupNotAllowedError


__all__ = ["SignupNotAllowedError", "check_signup_allowed", "email_on_allowlist"]
