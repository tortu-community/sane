# SPDX-License-Identifier: Apache-2.0
"""OAuth/OIDC sign-in flows (Google, Microsoft, Authentik) for the oauth-connect plugin.

Moved out of ``sane_core.auth`` (where it was hand-written on httpx) into
the oauth-connect plugin. The shared OAuth pieces (state, PKCE, the
authorization URL and the code exchange) now come from Authlib through
``flows``; this module keeps the provider rules and account linking.

Implements the authorize / callback round trip per:
- contracts/auth-api.md (the API surface)
- research.md R1 (Authlib as the OAuth client library — ADR_S0009)
- research.md R2 (Google specifics: scopes, JWKS, ``email_verified`` gate)
- research.md R3 (Microsoft account-type config + tid-claim defense in
  depth: ``AUTH_MICROSOFT_ACCOUNT_TYPES`` picks the Entra authority and
  the tid-acceptance rule per-request, FR-005)
- Authentik (self-hosted): endpoints and the per-provider issuer built from
  ``AUTH_AUTHENTIK_URL`` + ``AUTH_AUTHENTIK_SLUG``; ``email_verified`` must be
  true (Authentik 2025.10+ sends false unless a scope mapping says otherwise),
  and ``AUTH_AUTHENTIK_REQUIRED_GROUP`` optionally gates on the groups claim
- research.md R6 (Fernet-sealed ``oauth_state`` cookie holds state + PKCE
  verifier + provider + ``next``)

The ``next`` post-login redirect target is read **only** from the sealed
cookie (where the authorize endpoint placed it). Any ``next`` value on the
callback query string is ignored, and the cookie-sourced value is
re-validated as an app-relative path at use time (FR-014). Rejection
routes to ``/login?notice=oauth_invalid`` with no session created.

Sign-in events log as ``auth.login method=<provider> outcome=ok|refused
user_id=<id|null>`` per FR-011; raw codes, state, verifiers, and tokens
are never logged.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import replace as _replace
from typing import Annotated, Any
from urllib.parse import urlencode

import httpx
from authlib.oidc.core import CodeIDToken
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from joserfc import jwt as joserfc_jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

from sane_core.auth.deps import SESSION_COOKIE_NAME
from sane_core.auth.models import Session, User
from sane_core.auth.router import _set_session_cookie
from sane_core.auth.service import (
    AccountDeletedError,
    create_session,
    get_or_create_user_by_verified_email,
    get_session_by_token,
    get_user_by_email,
    get_user_by_external_identity,
    refresh_session_provider_groups,
)
from sane_core.auth.signup import SignupNotAllowedError
from sane_core.auth.usernames import apply_provider_username
from sane_core.config import Settings, get_settings
from sane_core.deps import DbSession
from sane_core.plugins.builtin.oauth_connect import flows
from sane_core.security.ratelimit import client_ip, rate_limit

logger = logging.getLogger(__name__)

router = APIRouter()

OAUTH_STATE_COOKIE = "oauth_state"
# The screen that asks for the second step of a two-step sign-in.
TWO_STEP_PATH = "/login/two-step"
OAUTH_STATE_TTL_SECONDS = flows.STATE_TTL_SECONDS
# Where providers send the browser back. Absolute path on the configured
# origin (``APP_BASE_URL``); the plugin mounts its router at ``/auth``.
CALLBACK_PATH = "/api/v1/auth/oauth/{provider}/callback"
# Microsoft's fixed tenant ID for personal (consumer) Microsoft accounts.
# Used both as the chosen tid for ``account_types=personal`` and as the
# refusal sentinel for ``account_types=work_school`` (research.md R3).
MICROSOFT_CONSUMER_TID = "9188040d-6c67-4c5b-b112-36a304b66dad"

# Issuer template Microsoft publishes for v2.0 tokens; ``{tenantid}`` is the
# token's own ``tid`` claim.
MICROSOFT_ISSUER_TEMPLATE = "https://login.microsoftonline.com/{tenantid}/v2.0"
_TENANT_ID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


# ---------------------------------------------------------------------------
# Provider registry — research.md R1/R2/R3
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OAuthProvider:
    """Static OIDC config for one provider.

    Microsoft authority selection (consumers/organizations/common) is
    derived at lookup time from ``AUTH_MICROSOFT_ACCOUNT_TYPES`` — Phase 5
    builds the registry entry dynamically in :func:`_microsoft_provider`.
    Google's entry is fully static.

    ``client_id`` / ``client_secret`` ride along the dataclass so the
    callback handler can stay provider-agnostic — Phase 3 hard-wired the
    Google credentials at the call site; Phase 5 generalizes that to
    "whichever provider's row we resolved."

    ``tid_predicate`` is a Microsoft-only defense-in-depth check on the
    ID-token ``tid`` claim; ``None`` means "no tid enforcement" (Google).
    """

    name: str
    authorize_url: str
    token_url: str
    jwks_url: str
    issuer: str | tuple[str, ...]
    client_id: str
    client_secret: str
    scope: str = "openid email profile"
    tid_predicate: Callable[[str | None], bool] | None = None


GOOGLE_BASE = OAuthProvider(
    name="google",
    authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
    token_url="https://oauth2.googleapis.com/token",  # noqa: S106 — OIDC endpoint URL, not a secret
    jwks_url="https://www.googleapis.com/oauth2/v3/certs",
    # Google has historically used both forms in the ``iss`` claim.
    issuer=("https://accounts.google.com", "accounts.google.com"),
    client_id="",
    client_secret="",
)


def _microsoft_authority_segment(account_types: str) -> str:
    """Return the Entra authority path segment for ``account_types``.

    Maps the operator-facing ``AUTH_MICROSOFT_ACCOUNT_TYPES`` value onto
    Microsoft's three v2.0 authority roots per research.md R3:

    - ``personal``    → ``consumers``     (Microsoft accounts only)
    - ``work_school`` → ``organizations`` (Entra ID tenants only)
    - ``both``        → ``common``        (either of the above)
    """
    if account_types == "personal":
        return "consumers"
    if account_types == "work_school":
        return "organizations"
    return "common"  # "both" — and any value falls back to common as defense


def _microsoft_tid_predicate(account_types: str) -> Callable[[str | None], bool]:
    """Build the tid-claim acceptance predicate for ``account_types``.

    Defense in depth on top of authority selection: even if a misconfigured
    app pointed at ``common`` and we received a token whose tid says "this
    is a work/school tenant," the operator's ``personal`` configuration
    still refuses the sign-in. Returns a callable that takes the tid claim
    value (or None when absent) and returns True iff the tid matches the
    configured policy.

    - ``personal``    → tid MUST equal the fixed consumer tenant ID
    - ``work_school`` → tid MUST exist and MUST NOT equal the consumer ID
    - ``both``        → tid MUST be present (any value)
    """
    consumer = MICROSOFT_CONSUMER_TID

    if account_types == "personal":
        return lambda tid: tid == consumer
    if account_types == "work_school":
        return lambda tid: isinstance(tid, str) and tid not in ("", consumer)
    # "both" accepts either tenant flavour; tid just has to be a non-empty string.
    return lambda tid: isinstance(tid, str) and tid != ""


def _microsoft_provider(settings: Settings) -> OAuthProvider:
    """Build the Microsoft provider entry for the current settings.

    Authority selection is data-driven from
    ``AUTH_MICROSOFT_ACCOUNT_TYPES``; the rest of the OIDC URLs are
    derived from the authority root per Microsoft's v2.0 endpoint
    conventions. The ``iss`` claim on Microsoft tokens varies by tenant
    when ``common`` is used, so we accept the broader pattern matched by
    the JWKS rather than pinning a single string (research.md R3).
    """
    account_types = settings.auth_microsoft_account_types
    segment = _microsoft_authority_segment(account_types)
    # Microsoft v2.0 endpoints follow the pattern
    # ``https://login.microsoftonline.com/{segment}/{kind}/v2.0/{endpoint}``
    # except for JWKS which lives at ``/{segment}/discovery/v2.0/keys``.
    base = f"https://login.microsoftonline.com/{segment}"

    # Real Entra ID tokens carry the issuing tenant in ``iss``
    # (``https://login.microsoftonline.com/{tid}/v2.0``) whichever authority
    # the app used, which is exactly what Microsoft's own discovery document
    # publishes as the issuer template. The ``{tenantid}`` placeholder is
    # filled from the token's ``tid`` claim at verify time; which tids are
    # acceptable is then the tid-predicate's job (personal / work_school /
    # both).
    issuer = MICROSOFT_ISSUER_TEMPLATE

    return OAuthProvider(
        name="microsoft",
        authorize_url=f"{base}/oauth2/v2.0/authorize",
        token_url=f"{base}/oauth2/v2.0/token",
        jwks_url=f"{base}/discovery/v2.0/keys",
        issuer=issuer,
        client_id=settings.auth_microsoft_client_id,
        client_secret=settings.auth_microsoft_client_secret,
        tid_predicate=_microsoft_tid_predicate(account_types),
    )


def _authentik_provider(settings: Settings) -> OAuthProvider:
    """Build the Authentik provider entry for the current settings.

    Authentik serves authorize and token at fixed paths for every
    application, and JWKS and the issuer under the application's slug
    (its default "per-provider" issuer mode). Both come from configuration,
    never from a discovery fetch or the request.
    """
    base = settings.auth_authentik_url.rstrip("/")
    slug = settings.auth_authentik_slug
    return OAuthProvider(
        name="authentik",
        authorize_url=f"{base}/application/o/authorize/",
        token_url=f"{base}/application/o/token/",
        jwks_url=f"{base}/application/o/{slug}/jwks/",
        issuer=f"{base}/application/o/{slug}/",
        client_id=settings.auth_authentik_client_id,
        client_secret=settings.auth_authentik_client_secret,
    )


def _provider_for(name: str, settings: Settings) -> OAuthProvider | None:
    """Return the registry entry for ``name`` if the provider is enabled.

    Returns ``None`` for unknown or disabled providers — callers raise 404.
    """
    if name == "google" and settings.google_effectively_enabled:
        return _replace(
            GOOGLE_BASE,
            client_id=settings.auth_google_client_id,
            client_secret=settings.auth_google_client_secret,
        )
    if name == "microsoft" and settings.microsoft_effectively_enabled:
        return _microsoft_provider(settings)
    if name == "authentik" and settings.authentik_effectively_enabled:
        return _authentik_provider(settings)
    return None


# ---------------------------------------------------------------------------
# Sealed oauth_state cookie, next validation — shared with connect (flows)
# ---------------------------------------------------------------------------

_seal_state = flows.seal_state
_unseal_state = flows.unseal_state
_validated_next = flows.validated_next


def _delete_state_cookie(response: RedirectResponse, settings: Settings) -> None:
    """Clear the sealed ``oauth_state`` cookie on the response."""
    flows.delete_state_cookie(response, OAUTH_STATE_COOKIE, settings)


# ---------------------------------------------------------------------------
# Network seams — tests replace these two names on this module
# ---------------------------------------------------------------------------


async def _fetch_jwks(url: str) -> dict[str, Any]:  # pragma: no cover — network wrapper
    """GET the provider's JWKS document.

    Kept as a thin wrapper so tests can monkey-patch the symbol without
    patching ``httpx.AsyncClient`` everywhere. Every caller path that
    matters is exercised against a patched substitute.
    """
    async with httpx.AsyncClient(timeout=flows.HTTP_TIMEOUT_SECONDS) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()


async def _exchange_code(
    *, provider: OAuthProvider, code: str, code_verifier: str, redirect_uri: str
) -> dict[str, Any]:
    """Trade the code (with PKCE verifier) for tokens through Authlib."""
    return await flows.exchange_code(
        token_url=provider.token_url,
        client_id=provider.client_id,
        client_secret=provider.client_secret,
        code=code,
        code_verifier=code_verifier,
        redirect=redirect_uri,
    )


def _expected_issuers(issuer: str | tuple[str, ...], claims: dict[str, Any]) -> tuple[str, ...]:
    """Concrete issuer strings to accept, filling any ``{tenantid}`` template.

    The placeholder is filled only from a well-formed GUID ``tid`` claim; a
    token without one can't match a templated issuer at all.
    """
    raw = (issuer,) if isinstance(issuer, str) else issuer
    tid = claims.get("tid")
    good_tid = isinstance(tid, str) and _TENANT_ID_RE.fullmatch(tid) is not None
    out: list[str] = []
    for item in raw:
        if "{tenantid}" not in item:
            out.append(item)
        elif good_tid:
            out.append(item.replace("{tenantid}", tid))
    return tuple(out)


def _verify_id_token(
    *,
    id_token: str,
    jwks: dict[str, Any],
    audience: str,
    issuer: str | tuple[str, ...],
) -> dict[str, Any]:
    """Verify the signature and the OIDC claims; return the payload dict.

    joserfc (Authlib's JOSE library) checks the signature against the
    provider's JWKS; Authlib's ``CodeIDToken`` checks ``iss``, ``aud``,
    ``exp``, ``iat``, ``sub`` and, when present, ``azp`` and ``at_hash``.
    Raises :class:`ValueError` on any failure — the caller maps it to the
    ``oauth_invalid`` notice path.
    """
    key_set = KeySet.import_key_set(jwks)
    try:
        token = joserfc_jwt.decode(id_token, key_set)
    except Exception as exc:
        msg = f"id_token signature invalid: {type(exc).__name__}"
        raise ValueError(msg) from exc

    issuers = _expected_issuers(issuer, token.claims)
    if not issuers:
        msg = "id_token iss claim invalid: no acceptable issuer"
        raise ValueError(msg)
    claims = CodeIDToken(
        token.claims,
        token.header,
        options={
            "iss": {"essential": True, "values": list(issuers)},
            "aud": {"essential": True, "value": audience},
            "exp": {"essential": True},
        },
        params={"client_id": audience},
    )
    try:
        claims.validate(now=int(time.time()), leeway=0)
    except JoseError as exc:
        msg = f"id_token claims invalid: {type(exc).__name__}"
        raise ValueError(msg) from exc
    return dict(claims)


# ---------------------------------------------------------------------------
# Sign-in event logging — FR-011
# ---------------------------------------------------------------------------


def _log_login(method: str, outcome: str, user_id: str | None) -> None:
    """Emit the canonical sign-in event line.

    Format: ``auth.login method=<m> outcome=<ok|refused> user_id=<id|null>``
    Never includes secrets, codes, state, verifiers, or tokens.
    """
    logger.info(
        "auth.login method=%s outcome=%s user_id=%s",
        method,
        outcome,
        user_id if user_id is not None else "null",
    )


# ---------------------------------------------------------------------------
# Route handlers
# ---------------------------------------------------------------------------


def _callback_redirect_uri(settings: Settings, provider_name: str) -> str:
    """Return the exact URL the provider redirects back to.

    Built from configuration (``APP_BASE_URL``, else the first
    ``ALLOWED_ORIGINS`` entry), never from the request: the Host header is
    attacker-controlled, and the URI must match the one registered with
    the provider byte for byte.
    """
    return flows.redirect_uri(settings, CALLBACK_PATH.format(provider=provider_name))


def _login_redirect(notice: str, settings: Settings) -> RedirectResponse:
    """Build a ``302 /login?notice=...`` response with the state cookie cleared."""
    response = RedirectResponse(url=f"/login?notice={notice}", status_code=302)
    _delete_state_cookie(response, settings)
    return response


@router.get(
    "/oauth/{provider}/authorize",
    summary="Begin an OAuth/OIDC sign-in flow",
    name="oauth_authorize",
    dependencies=[Depends(rate_limit("oauth"))],
)
async def authorize(
    provider: str,
    next: Annotated[str | None, "post-login redirect target"] = None,
) -> RedirectResponse:
    """Seal ``state`` + PKCE into the cookie and 302 to the provider.

    Returns 404 if the provider is unknown or disabled. The ``next`` query
    param, when present, must be an app-relative path — absolute URLs are
    rejected here as defense in depth (FR-014 also re-validates at use
    time on the callback).
    """
    settings = get_settings()
    entry = _provider_for(provider, settings)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown provider")

    safe_next = _validated_next(next)
    # An unsafe ``next`` here is the caller's bug — fall back to root rather
    # than refuse the whole flow. The callback will redo the validation.
    if safe_next == "":
        safe_next = "/"

    flow = flows.new_flow()
    redirect_uri = _callback_redirect_uri(settings, provider)
    sealed = _seal_state(
        {
            "state": flow.state,
            "code_verifier": flow.code_verifier,
            "provider": provider,
            "next": safe_next,
        },
        settings,
    )

    # ``prompt=select_account`` keeps the consent surface honest when a
    # user has multiple provider accounts — Google and Microsoft. Authentik
    # doesn't define that value, and its own session picks the account.
    extra: dict[str, str] = {}
    if provider in ("google", "microsoft"):
        extra["prompt"] = "select_account"
    if provider == "google":
        # Google-specific: short-lived access tokens only; sign-in asks for
        # no refresh token. Connecting a Google account for API access is a
        # separate flow.
        extra["access_type"] = "online"
    target = flows.authorization_url(
        endpoint=entry.authorize_url,
        client_id=entry.client_id,
        scope=entry.scope,
        redirect=redirect_uri,
        flow=flow,
        **extra,
    )

    response = RedirectResponse(url=target, status_code=302)
    flows.set_state_cookie(response, OAUTH_STATE_COOKIE, sealed, settings)
    return response


async def _would_link_unverified_email(
    db: DbSession, *, claims: dict[str, Any], tid: str | None, subject: str, email: str
) -> bool:
    """True when a Microsoft login would link onto an existing account by an
    email Microsoft never verified.

    A work/school tenant's admin sets the ``email`` claim, so it can name
    anyone's address. Only a personal (consumer) account's email, or one
    carrying ``xms_edov`` (email domain owner verified), may link onto an
    existing user by email. Otherwise sign-in works only for an identity
    that is already linked, or as a brand-new account.
    """
    if tid == MICROSOFT_CONSUMER_TID or claims.get("xms_edov") is True:
        return False
    if await get_user_by_external_identity(db, provider="microsoft", subject=subject):
        return False
    return await get_user_by_email(db, email) is not None


#: Providers whose ID token carries the person's groups; a session opened
#: through one keeps them (see :func:`sane_core.auth.service.provider_groups_for`).
PROVIDERS_WITH_GROUPS = frozenset({"authentik"})


async def _sign_in(
    db: DbSession,
    request: Request,
    *,
    provider: str,
    email: str,
    subject: str,
    tid: str | None,
    claims: dict[str, Any],
) -> tuple[User, Session, str]:
    """Find, link or create the account and open a session; return it with the raw token.

    Google's email is verified (the callback checked ``email_verified``); a
    Microsoft email proves ownership only for a personal account or with
    ``xms_edov``. The sign-up gate admits only a proved email through its
    allowlist or an invite.

    Authentik sends the person's username (``preferred_username``), kept on
    the user unless another account has it (the account then keeps its
    current or provisional name, see
    :func:`sane_core.auth.usernames.apply_provider_username`), and their
    groups; the session keeps the groups with the time.
    When the browser is already signed in here as the same user, that session
    takes the fresh groups and a new token instead of a second session opening,
    so signing in at Authentik again is how an app refreshes stale groups.

    Raises :class:`AccountDeletedError` when the account was soft-deleted, and
    :class:`SignupNotAllowedError` when the sign-up gate refuses a new account.
    """
    email_proved = (
        provider != "microsoft" or tid == MICROSOFT_CONSUMER_TID or claims.get("xms_edov") is True
    )
    user, _created = await get_or_create_user_by_verified_email(
        db,
        email=email,
        provider=provider,
        subject=subject,
        tenant_id=tid,
        email_verified=email_proved,
    )
    await apply_provider_username(
        db, user, provider=provider, claim=claims.get("preferred_username")
    )
    groups: list[object] | None = None
    if provider in PROVIDERS_WITH_GROUPS:
        claim = claims.get("groups")
        groups = claim if isinstance(claim, list) else []
        current_token = request.cookies.get(SESSION_COOKIE_NAME)
        current = await get_session_by_token(db, current_token) if current_token else None
        if current is not None and current.user_id == user.id:
            raw_token = await refresh_session_provider_groups(
                db, current, groups=groups, source=provider
            )
            return user, current, raw_token
    session, raw_token = await create_session(
        db,
        user=user,
        user_agent=request.headers.get("user-agent"),
        ip_address=client_ip(request),
        provider_groups=groups,
        provider_groups_from=provider if groups is not None else None,
    )
    return user, session, raw_token


@router.get(
    "/oauth/{provider}/callback",
    summary="OAuth/OIDC callback — verify state, exchange code, open session",
    name="oauth_callback",
    dependencies=[Depends(rate_limit("oauth"))],
)
async def callback(  # noqa: PLR0911, PLR0912, PLR0915, PLR0917 — distinct refusal branches (FR-012/FR-014); FastAPI injects the params
    provider: str,
    request: Request,
    db: DbSession,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    oauth_state_cookie: Annotated[str | None, Cookie(alias=OAUTH_STATE_COOKIE)] = None,
) -> RedirectResponse:
    """Verify + exchange + sign in; redirect to the cookie's ``next``.

    Failure paths all clear the sealed cookie and route to ``/login``
    with a notice query param. The ``next`` query parameter on this
    URL is intentionally NOT a parameter — anything the IdP appended
    is ignored (FR-014).
    """
    settings = get_settings()
    entry = _provider_for(provider, settings)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown provider")

    # Provider-side refusal — consent denied, etc.
    if error is not None:
        _log_login(provider, "refused", None)
        return _login_redirect("oauth_cancelled", settings)

    # State must round-trip exactly through the sealed cookie.
    if oauth_state_cookie is None or state is None or code is None:
        _log_login(provider, "refused", None)
        return _login_redirect("oauth_invalid", settings)

    sealed = _unseal_state(oauth_state_cookie, settings)
    if sealed is None or sealed.get("state") != state or sealed.get("provider") != provider:
        _log_login(provider, "refused", None)
        return _login_redirect("oauth_invalid", settings)

    # Re-validate next at use time per FR-014. Reads ONLY from the cookie;
    # any ``next`` on the callback URL was never bound here.
    cookie_next = sealed.get("next")
    safe_next = _validated_next(cookie_next if isinstance(cookie_next, str) else None)
    if safe_next == "":
        _log_login(provider, "refused", None)
        return _login_redirect("oauth_invalid", settings)

    # The redirect URI comes from configuration, exactly as authorize sent
    # it; nothing in the cookie or the request can change it.
    redirect_uri = _callback_redirect_uri(settings, provider)
    verifier = sealed.get("code_verifier")
    if not isinstance(verifier, str):
        _log_login(provider, "refused", None)
        return _login_redirect("oauth_invalid", settings)

    # --- Code exchange + ID-token validation --------------------------------
    try:
        token_resp = await _exchange_code(
            provider=entry,
            code=code,
            code_verifier=verifier,
            redirect_uri=redirect_uri,
        )
        id_token = token_resp.get("id_token")
        if not isinstance(id_token, str):
            raise ValueError("missing id_token in provider response")
        jwks = await _fetch_jwks(entry.jwks_url)
        claims = _verify_id_token(
            id_token=id_token,
            jwks=jwks,
            audience=entry.client_id,
            issuer=entry.issuer,
        )
    except (httpx.HTTPError, ValueError):
        _log_login(provider, "refused", None)
        return _login_redirect("oauth_invalid", settings)

    # --- Verified-email gate per FR-003 / research.md R2/R3 ----------------
    # Google supplies ``email_verified`` in the ID token (research.md R2).
    # Microsoft personal-account tokens do not always carry that claim —
    # research.md R3 requires "email claim present and treated per-tenant-
    # type for verified-ness." The Microsoft sign-in surface (consent +
    # tid check) is the verification gate; treating the presence of an
    # email claim on a tid-validated token as "verified" matches the spec.
    email = claims.get("email")
    subject = claims.get("sub")
    if not isinstance(email, str) or not isinstance(subject, str):
        _log_login(provider, "refused", None)
        return _login_redirect("oauth_rejected", settings)
    # Google and Authentik both state ``email_verified``; only true counts.
    # Authentik sends false by default (2025.10+) until a scope mapping says
    # the address was confirmed, so an unconfirmed address never signs in.
    if provider in ("google", "authentik") and claims.get("email_verified") is not True:
        _log_login(provider, "refused", None)
        return _login_redirect("oauth_rejected", settings)

    # --- Authentik-only group gate --------------------------------------------
    required_group = settings.auth_authentik_required_group
    if provider == "authentik" and required_group:
        groups = claims.get("groups")
        if not isinstance(groups, list) or required_group not in groups:
            _log_login(provider, "refused", None)
            return _login_redirect("oauth_rejected", settings)

    # --- Microsoft-only tid-claim enforcement (FR-005 / research.md R3) ----
    tenant_id_claim = claims.get("tid")
    if entry.tid_predicate is not None:
        tid_value = tenant_id_claim if isinstance(tenant_id_claim, str) else None
        if not entry.tid_predicate(tid_value):
            _log_login(provider, "refused", None)
            return _login_redirect("oauth_rejected", settings)

    # Microsoft tids ride along into the identity row for audit/forensics
    # (Google omits this — ``tenant_id`` stays NULL for Google rows).
    persisted_tid = tenant_id_claim if isinstance(tenant_id_claim, str) else None

    # --- Unverified Microsoft email: never link to an existing account ------
    if provider == "microsoft" and await _would_link_unverified_email(
        db, claims=claims, tid=persisted_tid, subject=subject, email=email
    ):
        _log_login(provider, "refused", None)
        return _login_redirect("oauth_rejected", settings)

    # --- Account create/link + session --------------------------------------
    try:
        user, session, raw_token = await _sign_in(
            db,
            request,
            provider=provider,
            email=email,
            subject=subject,
            tid=persisted_tid,
            claims=claims,
        )
    except AccountDeletedError:
        # The person proved they own this account at the provider, so saying
        # it was deleted tells them nothing they couldn't already know.
        _log_login(provider, "refused", None)
        return _login_redirect("account_deleted", settings)
    except SignupNotAllowedError:
        _log_login(provider, "refused", None)
        return _login_redirect("signup_closed", settings)

    # With two-step on, the session waits for its second step: the sign-in
    # screen asks for the code, then goes on to ``next``.
    target = safe_next
    if session.two_step_pending:
        target = f"{TWO_STEP_PATH}?{urlencode({'next': safe_next})}"
    response = RedirectResponse(url=target, status_code=302)
    _set_session_cookie(response, raw_token)
    _delete_state_cookie(response, settings)
    _log_login(provider, "ok", user.id)
    return response
