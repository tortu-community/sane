# SPDX-License-Identifier: Apache-2.0
"""The startup check: Sane won't start when no sign-in method actually works.

Settings alone refuse every method being off, but they can't see the plugin
host: passwords off with the oauth-connect plugin disabled (or failed to
load) used to pass on the Google or magic-link settings alone. The check runs
once the plugins are loaded and is skipped with ENV=test.
"""

from __future__ import annotations

from typing import Any

import pytest
from cryptography.fernet import Fernet

from sane_core.auth import methods
from sane_core.auth.methods import (
    SIGN_IN_PLUGIN_ID,
    NoSignInMethodError,
    available_sign_in_methods,
    check_sign_in_methods,
)
from sane_core.config import Settings, get_settings
from sane_core.main import create_sane_app
from sane_core.plugins.builtin.oauth_connect.plugin import OAuthConnectPlugin

GOOGLE = {
    "auth_google_enabled": True,
    "auth_google_client_id": "gid",
    "auth_google_client_secret": "gsecret",
}
MICROSOFT = {
    "auth_microsoft_enabled": True,
    "auth_microsoft_client_id": "mid",
    "auth_microsoft_client_secret": "msecret",
}
MAGIC_LINK = {
    "auth_magic_link_enabled": True,
    "magic_link_provider": "resend",
    "resend_api_key": "re_key",
    "email_from": "app@example.com",
}
NOTHING_ELSE = {
    "auth_google_enabled": False,
    "auth_microsoft_enabled": False,
    "auth_magic_link_enabled": False,
}


def _settings(env: str = "development", **values: Any) -> Settings:
    """Validated settings outside ENV=test, passwords off unless given."""
    base: dict[str, Any] = {
        "env": env,
        "connections_master_key": Fernet.generate_key().decode(),
        "auth_password_enabled": False,
        **NOTHING_ELSE,
    }
    return Settings(**{**base, **values})  # type: ignore[arg-type]


def _unvalidated(**values: Any) -> Settings:
    """Settings that skip validation, for combinations Settings itself refuses."""
    base: dict[str, Any] = {"env": "development", "auth_password_enabled": False}
    return Settings.model_construct(**{**base, **values})


@pytest.fixture
def plugin_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        methods.plugin_registry,
        "get",
        lambda pid: OAuthConnectPlugin if pid == SIGN_IN_PLUGIN_ID else None,
    )


@pytest.fixture
def plugin_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(methods.plugin_registry, "get", lambda _pid: None)


# --- Combinations that start -------------------------------------------------


@pytest.mark.usefixtures("plugin_missing")
def test_password_alone_starts_without_the_plugin() -> None:
    settings = _settings(auth_password_enabled=True)
    check_sign_in_methods(settings)
    assert available_sign_in_methods(settings).password


@pytest.mark.usefixtures("plugin_loaded")
@pytest.mark.parametrize(
    ("values", "offered", "magic_link"),
    [
        (GOOGLE, ("google",), False),
        (MICROSOFT, ("microsoft",), False),
        ({**GOOGLE, **MICROSOFT}, ("google", "microsoft"), False),
        (MAGIC_LINK, (), True),
    ],
)
def test_one_working_plugin_method_starts(
    values: dict, offered: tuple[str, ...], magic_link: bool
) -> None:
    settings = _settings(**values)
    check_sign_in_methods(settings)
    found = available_sign_in_methods(settings)
    assert (found.oauth, found.magic_link, found.password) == (offered, magic_link, False)


@pytest.mark.usefixtures("plugin_loaded")
def test_console_magic_link_counts_in_development() -> None:
    settings = _settings(
        auth_magic_link_enabled=True, magic_link_provider="console", email_from="d@example.com"
    )
    check_sign_in_methods(settings)


@pytest.mark.usefixtures("plugin_missing")
def test_demo_sign_in_alone_starts() -> None:
    """A demo site with passwords off and no OAuth still has the demo sign-in."""
    settings = _settings(demo=True)
    check_sign_in_methods(settings)
    found = available_sign_in_methods(settings)
    assert (found.demo, found.password, found.magic_link, found.oauth) == (True, False, False, ())


def test_settings_refuse_every_method_off_unless_demo() -> None:
    with pytest.raises(ValueError, match="or DEMO"):
        _settings()
    assert _settings(demo=True).demo


@pytest.mark.usefixtures("plugin_missing")
def test_the_app_factory_starts_a_demo_site_with_only_the_demo_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("AUTH_PASSWORD_ENABLED", "false")
    monkeypatch.setenv("AUTH_GOOGLE_ENABLED", "false")
    monkeypatch.setenv("AUTH_MICROSOFT_ENABLED", "false")
    monkeypatch.setenv("AUTH_MAGIC_LINK_ENABLED", "false")
    monkeypatch.setenv("SANE_PLUGINS_DISABLED", SIGN_IN_PLUGIN_ID)
    monkeypatch.setenv("DEMO", "true")
    get_settings.cache_clear()
    try:
        assert create_sane_app() is not None
    finally:
        get_settings.cache_clear()


# --- Combinations that refuse to start ---------------------------------------


@pytest.mark.usefixtures("plugin_missing")
@pytest.mark.parametrize("env", ["development", "production"])
def test_plugin_disabled_with_passwords_off_refuses(env: str) -> None:
    values = {**GOOGLE, **MAGIC_LINK, "sane_plugins_disabled": "maps, oauth-connect"}
    if env == "production":
        values["allowed_origins"] = "https://app.example.com"
    settings = _settings(env, **values)
    with pytest.raises(NoSignInMethodError) as err:
        check_sign_in_methods(settings)
    message = str(err.value)
    assert "No sign-in method works" in message
    assert "AUTH_PASSWORD_ENABLED=false" in message
    assert "turned off in SANE_PLUGINS_DISABLED" in message
    assert "DEMO=false" in message


@pytest.mark.usefixtures("plugin_missing")
def test_plugin_that_failed_to_load_refuses() -> None:
    with pytest.raises(NoSignInMethodError, match="didn't load"):
        check_sign_in_methods(_settings(**GOOGLE))


@pytest.mark.usefixtures("plugin_loaded")
@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (
            {"auth_google_enabled": False, "auth_microsoft_enabled": False},
            ["Google is off (AUTH_GOOGLE_ENABLED=false)", "Microsoft is off"],
        ),
        (
            {"auth_google_enabled": True, "auth_microsoft_enabled": True},
            [
                "Google has no AUTH_GOOGLE_CLIENT_ID/AUTH_GOOGLE_CLIENT_SECRET",
                "Microsoft has no AUTH_MICROSOFT_CLIENT_ID",
            ],
        ),
        (
            {"auth_authentik_enabled": False},
            ["Authentik is off (AUTH_AUTHENTIK_ENABLED=false)"],
        ),
        (
            {"auth_authentik_enabled": True},
            ["Authentik has no AUTH_AUTHENTIK_URL/AUTH_AUTHENTIK_SLUG"],
        ),
        (
            {"auth_magic_link_enabled": False},
            ["magic link is off (AUTH_MAGIC_LINK_ENABLED=false)"],
        ),
        (
            {"auth_magic_link_enabled": True, "magic_link_provider": "resend"},
            ["magic link has no mail backend", "needs RESEND_API_KEY and EMAIL_FROM"],
        ),
        (
            {"auth_magic_link_enabled": True, "magic_link_provider": "console"},
            ["MAGIC_LINK_PROVIDER=console needs EMAIL_FROM"],
        ),
    ],
)
def test_flags_without_credentials_or_mail_refuse(values: dict, expected: list[str]) -> None:
    """Flags alone don't count: each method needs its credentials or mail backend."""
    with pytest.raises(NoSignInMethodError) as err:
        check_sign_in_methods(_unvalidated(**values))
    for part in expected:
        assert part in str(err.value)


# --- ENV=test and the app factory --------------------------------------------


@pytest.mark.usefixtures("plugin_missing")
def test_env_test_skips_the_check() -> None:
    check_sign_in_methods(_unvalidated(env="test"))


@pytest.mark.usefixtures("plugin_missing")
def test_the_app_factory_runs_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("CONNECTIONS_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("AUTH_PASSWORD_ENABLED", "false")
    monkeypatch.setenv("AUTH_GOOGLE_ENABLED", "true")
    monkeypatch.setenv("AUTH_GOOGLE_CLIENT_ID", "gid")
    monkeypatch.setenv("AUTH_GOOGLE_CLIENT_SECRET", "gsecret")
    monkeypatch.setenv("SANE_PLUGINS_DISABLED", SIGN_IN_PLUGIN_ID)
    get_settings.cache_clear()
    try:
        with pytest.raises(NoSignInMethodError, match="SANE_PLUGINS_DISABLED"):
            create_sane_app()
    finally:
        get_settings.cache_clear()
