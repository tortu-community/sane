"""FastAPI dependencies for the auth module.

The primary dependency, :func:`get_current_user`, reads the session cookie,
validates the token, and returns the authenticated User. Used on every
protected route (including `/me`).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Cookie, Depends, HTTPException, Response, status

from sane_core.auth.models import Session, User
from sane_core.auth.service import (
    ProviderGroups,
    get_session_by_token,
    get_user_by_email,
    provider_groups_for,
)
from sane_core.config import get_settings
from sane_core.deps import DbSession
from sane_core.i18n.locale import set_current_locale

SESSION_COOKIE_NAME = "sane_session"


def set_session_cookie(response: Response, raw_token: str) -> None:
    """Apply the server-side session cookie to the response."""
    settings = get_settings()
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=settings.session_expire_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        path="/",
    )


async def get_current_user(
    db: DbSession,
    session_cookie: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
) -> User:
    """Resolve the current authenticated user or raise 401.

    Reads the session cookie, looks up the session by token hash, verifies
    non-expiry, and loads the User. Any failure returns 401 with a generic
    message — no information leakage about whether the cookie was missing,
    the session expired, or the user was deleted. A user with a preferred
    language switches the request's locale (:mod:`sane_core.i18n`) to it.
    """
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
    )
    if not session_cookie:
        raise credentials_error

    session = await get_session_by_token(db, session_cookie)
    if session is None:
        raise credentials_error

    # Use email lookup (loaded attr on session.user) to avoid a second query
    # while keeping the logic tied to the user record being current.
    user = await get_user_by_email(db, session.user.email)
    if user is None:
        raise credentials_error

    # Answer the rest of this request in the user's language, if they chose one.
    set_current_locale(user.preferred_language)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
"""Type alias for routes: ``async def route(user: CurrentUser): ...``"""


async def get_current_session(
    db: DbSession,
    session_cookie: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
) -> Session:
    """Resolve the caller's sign-in session row (for per-session state) or raise 401."""
    if not session_cookie:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    session = await get_session_by_token(db, session_cookie)
    if session is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    return session


CurrentSession = Annotated[Session, Depends(get_current_session)]
"""Type alias for routes that change the sign-in session itself (e.g. its active group)."""


async def get_provider_groups(session: CurrentSession) -> ProviderGroups:
    """The groups the sign-in provider said the caller is in (401 when signed out).

    ``ProviderGroups.has(name)`` is true only while the groups are fresh, so a
    route that gates on a provider group stops admitting someone within
    ``PROVIDER_GROUPS_MAX_AGE_MINUTES`` of their removal at the provider.
    """
    return provider_groups_for(session)


CurrentProviderGroups = Annotated[ProviderGroups, Depends(get_provider_groups)]
"""Type alias: ``async def route(groups: CurrentProviderGroups): ...``"""
