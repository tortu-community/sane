# SPDX-License-Identifier: Apache-2.0
"""Which sign-in methods actually work, and the startup check that one does.

A method works when the login page would offer it: password sign-in when
``AUTH_PASSWORD_ENABLED`` is on; the one-click demo sign-in when ``DEMO`` is
on; Google, Microsoft and magic link only when the oauth-connect plugin is
loaded *and* the method's flag is on with its credentials set (magic link
needs a mail backend). ``GET /auth/providers``
and the startup check read the same answer, so they can't disagree.

Settings already refuse a configuration with every method off. They can't
see the plugin host, though: with ``SANE_PLUGINS_DISABLED=oauth-connect`` (or
a plugin that fails to load) and passwords off, the settings pass and
nobody can sign in. :func:`check_sign_in_methods` runs once the plugins are
loaded and refuses to start in that case, outside ``ENV=test``.
"""

from __future__ import annotations

from dataclasses import dataclass

from sane_core.config import Settings
from sane_core.plugins import registry as plugin_registry

# The plugin that owns OAuth and magic-link sign-in (on by default).
SIGN_IN_PLUGIN_ID = "oauth-connect"

__all__ = [
    "SIGN_IN_PLUGIN_ID",
    "NoSignInMethodError",
    "SignInMethods",
    "available_sign_in_methods",
    "check_sign_in_methods",
]


@dataclass(frozen=True)
class SignInMethods:
    """The methods the login page would offer."""

    password: bool
    magic_link: bool
    oauth: tuple[str, ...]
    # The one-click "try the demo" sign-in (sane_core.auth.demo), DEMO on.
    demo: bool = False

    @property
    def any(self) -> bool:
        return self.password or self.magic_link or bool(self.oauth) or self.demo


class NoSignInMethodError(RuntimeError):
    """No sign-in method works, so Sane refuses to start."""


def available_sign_in_methods(settings: Settings) -> SignInMethods:
    """Return the sign-in methods that work with these settings and plugins."""
    magic_link = False
    oauth: list[str] = []
    # Turned off (SANE_PLUGINS_DISABLED) or failed to load, the plugin isn't
    # registered and its methods aren't offered.
    plugin_cls = plugin_registry.get(SIGN_IN_PLUGIN_ID)
    if plugin_cls is not None:
        magic_link, oauth = plugin_cls.sign_in_methods(settings)  # type: ignore[attr-defined]
    return SignInMethods(
        password=settings.password_effectively_enabled,
        magic_link=magic_link,
        oauth=tuple(oauth),
        demo=settings.demo,
    )


def _oauth_reason(name: str, enabled: bool, key: str) -> str:
    if not enabled:
        return f"{name} is off (AUTH_{key}_ENABLED=false)"
    return f"{name} has no AUTH_{key}_CLIENT_ID/AUTH_{key}_CLIENT_SECRET"


def _magic_link_reason(settings: Settings) -> str:
    if not settings.auth_magic_link_enabled:
        return "magic link is off (AUTH_MAGIC_LINK_ENABLED=false)"
    needs = (
        "RESEND_API_KEY and EMAIL_FROM"
        if settings.magic_link_provider == "resend"
        else "EMAIL_FROM"
    )
    return f"magic link has no mail backend (MAGIC_LINK_PROVIDER={settings.magic_link_provider} needs {needs})"


def _reasons(settings: Settings) -> list[str]:
    """Say why each method is unavailable (only called when none is)."""
    reasons = [
        "password sign-in is off (AUTH_PASSWORD_ENABLED=false)",
        "this isn't a demo site, so there is no demo sign-in (DEMO=false)",
    ]
    if plugin_registry.get(SIGN_IN_PLUGIN_ID) is None:
        what = "the oauth-connect plugin (Google, Microsoft, Authentik and magic-link sign-in)"
        if SIGN_IN_PLUGIN_ID in settings.plugins_disabled:
            reasons.append(f"{what} is turned off in SANE_PLUGINS_DISABLED")
        else:
            reasons.append(f"{what} didn't load (see the plugin.* log lines)")
        return reasons
    reasons.append(_oauth_reason("Google", settings.auth_google_enabled, "GOOGLE"))
    reasons.append(_oauth_reason("Microsoft", settings.auth_microsoft_enabled, "MICROSOFT"))
    if settings.auth_authentik_enabled:
        reasons.append(
            "Authentik has no AUTH_AUTHENTIK_URL/AUTH_AUTHENTIK_SLUG/"
            "AUTH_AUTHENTIK_CLIENT_ID/AUTH_AUTHENTIK_CLIENT_SECRET"
        )
    else:
        reasons.append("Authentik is off (AUTH_AUTHENTIK_ENABLED=false)")
    reasons.append(_magic_link_reason(settings))
    return reasons


def check_sign_in_methods(settings: Settings) -> None:
    """Refuse to start when no sign-in method works (skipped with ENV=test).

    Call it after the plugins are loaded: OAuth and magic link count only
    when the oauth-connect plugin is registered.
    """
    if settings.is_test or available_sign_in_methods(settings).any:
        return
    msg = (
        "No sign-in method works, so nobody could sign in; Sane won't start: "
        + "; ".join(_reasons(settings))
        + ". Turn on AUTH_PASSWORD_ENABLED, or keep the oauth-connect plugin on and "
        "configure Google, Microsoft or magic link with its credentials."
    )
    raise NoSignInMethodError(msg)
