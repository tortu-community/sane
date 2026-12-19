# SPDX-License-Identifier: Apache-2.0
"""Authentication routes — /providers, /register, /login, /logout, /me.

``PATCH /me`` changes the caller's own profile (display name, language, and
a username in place of a provisional one), and
``POST /me/password`` their password (the current one is needed too).
Two-step sign-in lives under ``/two-step`` (:mod:`sane_core.auth.two_step_router`).

Cookie flow:
- Login / register set ``sane_session`` as httpOnly, SameSite=Lax, Secure in prod
- Logout deletes the cookie and invalidates the server-side session
- /me reads the cookie and returns the authenticated user

``GET /providers`` is the login-page discovery endpoint added in feature
001-auth-providers; the frontend renders methods from this response so
adding/removing a method is config-only (SC-006). With ``DEMO`` on it also
carries the demo banner's facts; the one-click demo sign-in itself lives in
``sane_core.auth.demo`` and is mounted only then.

Password sign-in lives here. Google, Microsoft and magic-link sign-in live
in the oauth-connect plugin (``sane_core.plugins.builtin.oauth_connect``),
which mounts its routes under this same ``/auth`` prefix and reports its
methods to ``/providers``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy.exc import IntegrityError

from sane_core.auth.deps import SESSION_COOKIE_NAME, CurrentSession, CurrentUser
from sane_core.auth.deps import set_session_cookie as _set_session_cookie
from sane_core.auth.methods import available_sign_in_methods
from sane_core.auth.models import Session, User
from sane_core.auth.passwords import check_new_password
from sane_core.auth.schemas import (
    LoginRequest,
    PasswordChanged,
    PasswordChangeRequest,
    ProfileUpdate,
    ProvidersResponse,
    RegisterRequest,
    SignInResult,
    TwoStepChallenge,
    UserPublic,
)
from sane_core.auth.service import (
    WrongPasswordError,
    change_password,
    create_session,
    create_user,
    delete_session_by_token,
    get_user_by_email,
    record_failed_password_change,
    verify_and_upgrade_password,
)
from sane_core.auth.signup import check_signup_allowed
from sane_core.auth.two_step_router import router as two_step_router
from sane_core.auth.username_rules import UsernameTakenError, check_chosen_username
from sane_core.auth.usernames import choose_username, username_taken
from sane_core.config import get_settings
from sane_core.database import commit_before_raise
from sane_core.demo.banner import demo_info
from sane_core.deps import DbSession
from sane_core.security.ratelimit import client_ip, hit_rate_limit, rate_limit
from sane_core.users.service import update_profile

router = APIRouter()
router.include_router(two_step_router, prefix="/two-step", tags=["auth"])


@router.get(
    "/providers",
    response_model=ProvidersResponse,
    summary="List effectively-enabled login methods",
)
async def providers() -> ProvidersResponse:
    """Return the methods the login page should render.

    A method appears iff its enable flag is True AND any credentials it
    requires are configured (research.md R7). Disabled providers are
    absent from ``oauth`` — not present with ``false`` — so the frontend
    treats ``"google" in resp.oauth`` as the single source of truth.
    """
    # OAuth and magic link come from the oauth-connect plugin. Turned off
    # (SANE_PLUGINS_DISABLED) or failed to load, its methods aren't offered.
    settings = get_settings()
    methods = available_sign_in_methods(settings)
    return ProvidersResponse(
        password=methods.password,
        magic_link=methods.magic_link,
        oauth=list(methods.oauth),
        demo=demo_info(settings),
    )


def _require_password_method() -> None:
    """404 the password endpoints when ``AUTH_PASSWORD_ENABLED`` is false.

    Matches how a disabled OAuth provider's routes behave: an operator who
    turns passwords off (to force SSO or magic links) gets no password signup
    and no password login to brute-force.
    """
    if not get_settings().password_effectively_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


def sign_in_response(
    response: Response, *, user: User, session: Session, raw_token: str
) -> UserPublic | TwoStepChallenge:
    """Set the session cookie and answer a sign-in.

    The answer is the user, or a :class:`TwoStepChallenge` when the session
    still waits for its second step (the account has two-step on). Every
    sign-in route that answers JSON (password login, magic-link verify) ends
    here; the OAuth callback redirects instead (see the oauth-connect plugin).
    """
    _set_session_cookie(response, raw_token)
    if session.two_step_pending:
        return TwoStepChallenge()
    return UserPublic.model_validate(user)


def _delete_session_cookie(response: Response) -> None:
    """Clear the server-side session cookie on the response."""
    settings = get_settings()
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
    )


@router.post(
    "/register",
    response_model=UserPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user and log them in",
    dependencies=[Depends(rate_limit("register"))],
)
async def register(
    payload: RegisterRequest,
    response: Response,
    request: Request,
    db: DbSession,
    user_agent: Annotated[str | None, Header()] = None,
) -> UserPublic:
    """Create a new user, open a session, return the user shape.

    Sets the session cookie as a side effect. The username is required: a bad
    one is a 422 ``invalid_username``, and one another account has (ignoring
    case) a 409 ``username_taken``, checked before the email so that answer
    says nothing about which emails have accounts. Duplicate emails return
    409; a common password (:mod:`sane_core.auth.passwords`) is a 422
    ``password_too_common``. When sign-ups are closed, a password sign-up proves nothing about its
    email, so it needs the token of an open invite to that email
    (``invite_token``); anything else is ``signup_not_allowed`` (403). The
    gate runs before the duplicate check, so a closed app doesn't reveal
    which emails have accounts.
    """
    _require_password_method()
    await check_signup_allowed(
        db, email=payload.email, email_verified=False, invite_token=payload.invite_token
    )
    check_new_password(payload.password)
    username = check_chosen_username(payload.username)
    if await username_taken(db, username):
        raise UsernameTakenError
    existing = await get_user_by_email(db, payload.email)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    try:
        user = await create_user(
            db, email=payload.email, password=payload.password, username=username
        )
    except IntegrityError as exc:  # pragma: no cover — defense against race
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        ) from exc

    # A brand-new account has no two-step, so this session is never pending.
    _session, raw_token = await create_session(
        db,
        user=user,
        user_agent=user_agent,
        ip_address=client_ip(request),
    )
    _set_session_cookie(response, raw_token)
    return UserPublic.model_validate(user)


@router.post(
    "/login",
    response_model=SignInResult,
    summary="Log in with email + password",
    dependencies=[Depends(rate_limit("login"))],
)
async def login(
    payload: LoginRequest,
    response: Response,
    request: Request,
    db: DbSession,
    user_agent: Annotated[str | None, Header()] = None,
) -> UserPublic | TwoStepChallenge:
    """Authenticate and open a session.

    Returns 401 on any credentials failure without distinguishing between
    "no such user" and "wrong password" — prevents user enumeration. With
    two-step on, the right password answers ``{"two_step_required": true}``
    and a pending session: the second step is ``POST /two-step/verify``.
    """
    _require_password_method()
    invalid = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid credentials",
    )
    user = await get_user_by_email(db, payload.email)
    if user is None or user.deleted_at is not None:
        raise invalid
    ok, new_hash = verify_and_upgrade_password(payload.password, user.hashed_password)
    if not ok:
        raise invalid
    if new_hash is not None:
        user.hashed_password = new_hash  # bcrypt -> Argon2id, committed with the session

    session, raw_token = await create_session(
        db,
        user=user,
        user_agent=user_agent,
        ip_address=client_ip(request),
    )
    return sign_in_response(response, user=user, session=session, raw_token=raw_token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Log out and invalidate the session",
)
async def logout(
    response: Response,
    db: DbSession,
    session_cookie: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
) -> Response:
    """Delete the server-side session and clear the cookie.

    Idempotent: returns 204 whether or not a session was active. It also
    ends a sign-in that is waiting for its second step.
    """
    if session_cookie:
        await delete_session_by_token(db, session_cookie)
    _delete_session_cookie(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get(
    "/me",
    response_model=UserPublic,
    summary="Return the authenticated user",
)
async def me(user: CurrentUser) -> UserPublic:
    """Return the current user. 401 if the session is missing or invalid."""
    return UserPublic.model_validate(user)


@router.patch(
    "/me",
    response_model=UserPublic,
    summary="Update the authenticated user's own profile",
)
async def update_me(payload: ProfileUpdate, user: CurrentUser, db: DbSession) -> UserPublic:
    """Change the caller's display name, preferred language and/or username.

    Only the fields sent change; ``null`` clears one. An unknown field or a
    language Sane doesn't ship is a 422. ``username`` sets a chosen name in
    place of a provisional one: refused with 409 ``username_not_editable``
    once one is chosen or when Authentik owns it, 422 ``invalid_username``
    for a bad (or null) one, 409 ``username_taken`` for another account's.
    """
    changes = payload.model_dump(include=payload.model_fields_set)
    if "username" in changes:
        await choose_username(db, user, changes.pop("username"), source="self", actor=user)
    await update_profile(db, user, **changes)
    return UserPublic.model_validate(user)


@router.post(
    "/me/password",
    response_model=PasswordChanged,
    summary="Change your password",
    dependencies=[Depends(rate_limit("password_change"))],
)
async def change_my_password(
    payload: PasswordChangeRequest, user: CurrentUser, session: CurrentSession, db: DbSession
) -> PasswordChanged:
    """Change the caller's password; the current one must come with the new one.

    The new password follows the sign-up rules: 8 to 256 characters and not
    a common password (422 ``password_too_common``). A wrong current
    password is a 403 ``wrong_password`` (not 401, which would sign the
    screens out) and is recorded as ``user.password.change_fail``. An
    account with no password (it signs in with Google, Microsoft or an email
    link) gets a 409 ``no_password``. On success every other session of the
    user ends; this one stays signed in.

    Limited like login, per client IP and per user (``RATE_LIMIT_PASSWORD_CHANGE``).
    404 when password sign-in is off.
    """
    _require_password_method()
    hit_rate_limit("password_change", f"user:{user.id}")
    try:
        ended = await change_password(
            db,
            user,
            current_password=payload.current_password,
            new_password=payload.new_password,
            keep_session=session,
        )
    except WrongPasswordError as exc:
        await record_failed_password_change(db, user)
        await commit_before_raise(db, exc)
    return PasswordChanged(other_sessions_ended=ended)
