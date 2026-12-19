# SPDX-License-Identifier: Apache-2.0
"""Pydantic request/response schemas for the auth module."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from sane_core.auth.passwords import MAX_LENGTH as PASSWORD_MAX
from sane_core.auth.passwords import MIN_LENGTH as PASSWORD_MIN
from sane_core.auth.username_rules import USERNAME_MAX
from sane_core.demo.banner import DemoInfo
from sane_core.users.languages import SUPPORTED_LANGUAGES, normalize_language_tag


class RegisterRequest(BaseModel):
    """POST /api/v1/auth/register body."""

    email: EmailStr
    username: str = Field(
        min_length=1,
        max_length=USERNAME_MAX,
        description=(
            "The username to sign up with: 3 to 150 letters, digits, '.', '_' or '-', "
            "unique ignoring case. A taken one is a 409 username_taken; a bad one a "
            "422 invalid_username."
        ),
    )
    password: str = Field(
        min_length=PASSWORD_MIN,
        max_length=PASSWORD_MAX,
        description=(
            "Plain-text password, 8 to 256 characters and not a common password. "
            "Hashed immediately; never logged, never returned."
        ),
    )
    invite_token: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description=(
            "The token from an invite sent to this email. When sign-ups are closed "
            "(SIGNUP_MODE allowlist or invite_only), a password sign-up needs it."
        ),
    )


class LoginRequest(BaseModel):
    """POST /api/v1/auth/login body."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=PASSWORD_MAX)


class PasswordChangeRequest(BaseModel):
    """POST /api/v1/auth/me/password body."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(
        min_length=1,
        max_length=PASSWORD_MAX,
        description="The password the account has now.",
    )
    new_password: str = Field(
        min_length=PASSWORD_MIN,
        max_length=PASSWORD_MAX,
        description="The new password: 8 to 256 characters and not a common password.",
    )


class PasswordChanged(BaseModel):
    """What POST /api/v1/auth/me/password did."""

    other_sessions_ended: int = Field(
        description="How many other sign-ins were ended. The one that made the change stays."
    )


#: Where the signed-in user's own picture is served (``sane_core.users.picture_router``).
MY_PICTURE_PATH = "/api/v1/auth/me/picture"


def picture_url_for(path: str, storage_id: str | None, *, small: bool = False) -> str | None:
    """The URL of a picture, or ``None`` without one.

    ``v`` changes whenever the picture does, so a browser may cache each URL
    for good (the route answers ``immutable`` when ``v`` is current).
    """
    if storage_id is None:
        return None
    size = "&size=small" if small else ""
    return f"{path}?v={storage_id[:16]}{size}"


class UserPublic(BaseModel):
    """User-facing shape for user records. Never includes the password hash."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    email: EmailStr
    created_at: datetime
    is_sane_admin: bool = False
    display_name: str | None = None
    #: Every account has one, unique ignoring case. Authentik owns it for an
    #: account that signs in there; otherwise the person chose it, or it is
    #: a provisional name Sane gave (``username_provisional``).
    username: str
    #: True while the username is a provisional one (``user-`` and 8 hex
    #: digits): the console asks the person to choose one.
    username_provisional: bool = False
    #: Whether the person may choose their username now (PATCH /me
    #: ``username``): only while it's provisional, and never when Authentik
    #: owns it.
    username_editable: bool = False
    #: Whether the sign-in provider (Authentik) owns the username: it changes
    #: only there.
    username_owned_by_provider: bool = False
    preferred_language: str | None = None
    picture_id: str | None = Field(default=None, exclude=True)
    picture_small_id: str | None = Field(default=None, exclude=True)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def picture_url(self) -> str | None:
        """The user's picture (512 px square WebP), or null: show initials."""
        return picture_url_for(MY_PICTURE_PATH, self.picture_id)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def picture_small_url(self) -> str | None:
        """The 128 px copy, for small avatars, or null."""
        return picture_url_for(MY_PICTURE_PATH, self.picture_small_id, small=True)


class ProfileUpdate(BaseModel):
    """PATCH /api/v1/auth/me body. Send only the fields to change; ``null`` clears one."""

    model_config = ConfigDict(extra="forbid")

    username: str | None = Field(
        default=None,
        max_length=USERNAME_MAX,
        description=(
            "Choose a username, only while yours is provisional and Authentik doesn't "
            "own it (else 409 username_not_editable): 3 to 150 letters, digits, '.', "
            "'_' or '-', unique ignoring case. Can't be cleared."
        ),
    )

    display_name: str | None = Field(
        default=None,
        max_length=200,
        description=("Name shown in the UI. Blank or null clears it (the username is shown)."),
    )
    preferred_language: str | None = Field(
        default=None,
        max_length=35,
        description=(
            "BCP-47 tag such as 'en' or 'es-MX'. Its language must be one Sane ships: "
            + ", ".join(SUPPORTED_LANGUAGES)
            + ". Null clears it."
        ),
    )

    @field_validator("preferred_language")
    @classmethod
    def _check_language(cls, value: str | None) -> str | None:
        return None if value is None else normalize_language_tag(value)


class MagicLinkRequest(BaseModel):
    """POST /api/v1/auth/magic-link/request body."""

    email: EmailStr
    next: str = Field(
        default="/",
        max_length=512,
        description="Post-login redirect target (app-relative). Defaults to /.",
    )


class MagicLinkRequested(BaseModel):
    """202 response body — identical for success, rate-limited, delivery-failed."""

    detail: str = Field(description="Neutral confirmation — never reveals account state.")


class MagicLinkVerify(BaseModel):
    """POST /api/v1/auth/magic-link/verify body."""

    token: str = Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
        description="64 hex chars — the raw token from the emailed link.",
    )


class ProvidersResponse(BaseModel):
    """GET /api/v1/auth/providers — login-page discovery of enabled methods.

    Only effectively-enabled methods appear (flag AND credentials present).
    The frontend renders buttons/forms strictly from this response — config
    change, no code change (SC-006).
    """

    password: bool = Field(description="Email + password method is enabled.")
    magic_link: bool = Field(description="Magic-link (passwordless email) method is enabled.")
    oauth: list[str] = Field(
        default_factory=list,
        description=(
            "OAuth provider IDs whose flag AND credentials are configured. "
            "Disabled providers are absent (not present with false)."
        ),
    )
    demo: DemoInfo | None = Field(
        default=None,
        description=(
            "Present only with DEMO on: the demo banner's facts. The login page then "
            "offers the one-click demo sign-in (POST /api/v1/auth/demo)."
        ),
    )


# ---------------------------------------------------------------------------
# Two-step sign-in
# ---------------------------------------------------------------------------


class TwoStepChallenge(BaseModel):
    """A sign-in that still needs its second step.

    Password login and magic-link verify answer this instead of the user when
    the account has two-step on. The session cookie is set, but the session
    signs nobody in until ``POST /api/v1/auth/two-step/verify`` takes a code.
    """

    two_step_required: Literal[True] = True


SignInResult = UserPublic | TwoStepChallenge
"""What a sign-in route answers: the user, or a two-step challenge."""


class TotpCode(BaseModel):
    """A code from the authenticator app."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=6, max_length=12, description="The 6-digit code.")


class TwoStepCode(BaseModel):
    """An authenticator code or a recovery code: send exactly one."""

    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(default=None, min_length=6, max_length=12)
    recovery_code: str | None = Field(default=None, min_length=8, max_length=40)

    @model_validator(mode="after")
    def _exactly_one(self) -> TwoStepCode:
        if (self.code is None) == (self.recovery_code is None):
            msg = "Send either code or recovery_code."
            raise ValueError(msg)
        return self


class TwoStepEnrollmentOut(BaseModel):
    """The new secret, shown once. Type it into the app, or open the link."""

    secret: str = Field(description="Base32 TOTP secret.")
    otpauth_uri: str = Field(description="otpauth:// link with the app's name as issuer.")


class RecoveryCodesOut(BaseModel):
    """Single-use recovery codes, shown once. Only their hashes are kept."""

    recovery_codes: list[str]


class TwoStepStatusOut(BaseModel):
    enabled: bool
    recovery_codes_left: int
    required: bool = Field(
        description="True for a Sane super admin while admins must use two-step sign-in."
    )
