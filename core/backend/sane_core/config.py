"""Typed application settings loaded from environment variables.

All configuration is defined here. No other module reads environment variables directly.
Missing required secrets cause startup to fail loudly with a Pydantic validation error.
"""

from __future__ import annotations

import ipaddress
import re
import warnings
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from limits import parse_many
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Hosts for which a plain-http origin is still accepted in production.
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# A DNS name with at least one dot: labels of letters, digits and hyphens.
_DOMAIN = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")


# Schemes that name Postgres but no driver. SQLAlchemy would open them with its
# default driver (psycopg), and Sane's async engine and migrations need asyncpg.
_DRIVERLESS_POSTGRES = frozenset({"postgres", "postgresql"})


def asyncpg_url(url: str) -> str:
    """Return ``url`` with a driverless Postgres scheme set to ``postgresql+asyncpg``.

    ``postgresql://`` and ``postgres://`` (what most hosts and tools hand out)
    become ``postgresql+asyncpg://``; the rest of the URL is kept exactly, and
    any other URL, one that names a driver included, is returned unchanged.
    """
    scheme, sep, rest = url.strip().partition("://")
    if sep and scheme.lower() in _DRIVERLESS_POSTGRES:
        return f"postgresql+asyncpg://{rest}"
    return url


def _split_lower(raw: str) -> list[str]:
    """Split a comma-separated setting into stripped, lower-case, non-empty entries."""
    return [part.strip().lower() for part in raw.split(",") if part.strip()]


def parse_connection_keys(raw: str) -> dict[int, str]:
    """Parse CONNECTIONS_KEYS (``'2:<key>,3:<key>'``) into ``{version: key}``.

    Raises ``ValueError`` on a malformed entry. Messages never include a key.
    """
    keys: dict[int, str] = {}
    for position, entry in enumerate(filter(None, (part.strip() for part in raw.split(","))), 1):
        version_text, sep, key = entry.partition(":")
        if not sep or not version_text.strip().isdigit() or int(version_text) < 1:
            msg = f"CONNECTIONS_KEYS entry {position} must look like '<version>:<key>'."
            raise ValueError(msg)
        version = int(version_text)
        if version in keys:
            msg = f"CONNECTIONS_KEYS lists key version {version} twice."
            raise ValueError(msg)
        try:
            Fernet(key.strip().encode("utf-8"))
        except (ValueError, TypeError) as exc:
            msg = f"CONNECTIONS_KEYS version {version} is not a valid Fernet key."
            raise ValueError(msg) from exc
        keys[version] = key.strip()
    return keys


# An Authentik application slug, which becomes a path segment in its URLs.
_AUTHENTIK_SLUG_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")


class Settings(BaseSettings):
    """Sane runtime configuration.

    Loaded from environment variables and/or a .env file at repo root.
    Never construct directly in application code — call :func:`get_settings`
    so the instance is cached.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # A startup error must not print the bad value: it may be a key.
        hide_input_in_errors=True,
    )

    # --- Environment ------------------------------------------------------
    env: Literal["development", "production", "test"] = "development"
    debug: bool = False

    # --- Database ---------------------------------------------------------
    database_url: str = Field(
        default="postgresql+asyncpg://localhost:5432/sane",
        description=(
            "Async SQLAlchemy URL of the app's Postgres database, "
            "postgresql+asyncpg://user:password@host:5432/name. Postgres only, in "
            "every ENV (dev, test, production); SQLite is refused at startup. A "
            "driverless postgresql:// or postgres:// URL gets the asyncpg driver."
        ),
    )

    # --- Security ---------------------------------------------------------
    secret_key: str = Field(
        min_length=32,
        description=(
            "64-char random hex. Used for session token entropy and CSRF. "
            'Generate with: python -c "import secrets; print(secrets.token_hex(32))"'
        ),
    )
    # Declared before connections_master_key so its validator can see them.
    connections_keys: str = Field(
        default="",
        description=(
            "More Fernet keys for connection secrets, for key rotation: comma-separated "
            "'<version>:<key>' pairs, e.g. '2:<key>,3:<key>'. CONNECTIONS_MASTER_KEY is "
            "version 1. The highest version encrypts new secrets; every listed version "
            "still decrypts. Re-encrypt old secrets with "
            "'python -m sane_core.cli connections rotate-keys'."
        ),
    )
    connections_master_key: str = Field(
        default="",
        description=(
            "32-byte urlsafe-base64 Fernet key. Encrypts stored Connection credentials. "
            "Required; Sane refuses to start without it (empty is allowed only with ENV=test). "
            'Generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
        ),
    )
    session_expire_hours: int = Field(default=24, ge=1, le=24 * 30)

    # --- Two-step sign-in (sane_core.auth.two_step) -------------------------
    two_step_required_for_admins: bool = Field(
        default=True,
        description=(
            "Sane super admins and group admins must turn on two-step sign-in before "
            "admin-only routes work for them. May be false only with ENV=test or "
            "ENV=development; production refuses to start with it off."
        ),
    )
    two_step_pending_minutes: int = Field(
        default=10,
        ge=1,
        le=60,
        description="How long a sign-in waits for its second step before it must start over.",
    )

    # --- Provider groups (groups a sign-in provider sends, e.g. Authentik) --
    provider_groups_max_age_minutes: int = Field(
        default=15,
        ge=1,
        le=24 * 60,
        description=(
            "How long the groups a sign-in provider sent stay trusted on a session. "
            "Past this, the session's provider groups count as stale (no group "
            "matches) until the person signs in at that provider again, so someone "
            "removed from a group there loses it here within this time."
        ),
    )

    # --- SSO (Phase 2) ----------------------------------------------------
    sso_private_key_path: Path = Path("./keys/sane_sso.pem")
    sso_token_expire_minutes: int = Field(default=15, ge=1, le=60)

    # --- Auth providers (feature 001-auth-providers) ---------------------
    # Each method may be independently toggled; at-least-one effectively
    # enabled (flag + required credentials) is enforced at startup.
    auth_password_enabled: bool = Field(default=True, description="Toggle email + password login.")

    # Google OIDC (Phase 3).
    auth_google_enabled: bool = Field(default=True)
    auth_google_client_id: str = Field(default="")
    auth_google_client_secret: str = Field(default="")

    # Microsoft OIDC (Phase 5). Default disabled at MVP — frontend hides the
    # button and direct flows 404 while the backend code path is implemented.
    auth_microsoft_enabled: bool = Field(default=False)
    auth_microsoft_client_id: str = Field(default="")
    auth_microsoft_client_secret: str = Field(default="")
    auth_microsoft_account_types: Literal["personal", "work_school", "both"] = Field(
        default="personal",
        description=(
            "Which Microsoft account types are accepted. Selects the Entra "
            "authority (consumers | organizations | common) and the tid-claim "
            "enforcement rule per research.md R3."
        ),
    )

    # Authentik OIDC: a self-hosted identity provider. Off unless turned on.
    # The issuer is ``<AUTH_AUTHENTIK_URL>/application/o/<AUTH_AUTHENTIK_SLUG>/``
    # (Authentik's default per-provider issuer mode).
    auth_authentik_enabled: bool = Field(default=False)
    auth_authentik_url: str = Field(
        default="",
        description="Authentik's base URL, e.g. https://auth.example.com (https, no path).",
    )
    auth_authentik_slug: str = Field(default="", description="The application's slug in Authentik.")
    auth_authentik_client_id: str = Field(default="")
    auth_authentik_client_secret: str = Field(default="")
    auth_authentik_required_group: str = Field(
        default="",
        description=(
            "When set, sign-in is refused unless the ID token's groups claim "
            "names this Authentik group."
        ),
    )

    # Magic link (Phase 4).
    auth_magic_link_enabled: bool = Field(default=True)
    magic_link_provider: Literal["resend", "console"] = Field(default="resend")
    resend_api_key: str = Field(default="")
    email_from: str = Field(default="")
    magic_link_expire_minutes: int = Field(default=15, ge=1, le=120)

    # --- App email (sane_core.email) ---------------------------------------
    # The app's id ("bugout"): the owner id of its app-owned connections.
    # send_email uses the app's email connection unless it is given a group.
    app_id: str = Field(default="")
    # connection (send through an smtp or resend connection) | console (log
    # the message and keep it in memory; development and tests only).
    email_backend: Literal["connection", "console"] = Field(default="connection")

    # FR-013 rate limits on magic-link request.
    magic_link_rate_limit_per_email: int = Field(default=5, ge=1, le=1000)
    magic_link_rate_limit_per_ip: int = Field(default=20, ge=1, le=10000)
    magic_link_rate_window_minutes: int = Field(default=60, ge=1, le=1440)

    # --- oauth-connect plugin ---------------------------------------------
    # The public origin people reach the app at (scheme + host, no path).
    # OAuth redirect URIs are built from it, never from the request's Host
    # header. Empty means the first ALLOWED_ORIGINS entry (the frontend,
    # which proxies /api/* to the backend).
    app_base_url: str = Field(
        default="",
        description="Public origin for OAuth redirect URIs, e.g. https://app.example.com.",
    )
    # Connecting outside accounts (Google). Off unless turned on. Empty
    # client id/secret fall back to the Google sign-in client
    # (AUTH_GOOGLE_CLIENT_ID/SECRET), which needs the connect callback
    # registered as a second redirect URI.
    oauth_connect_google_enabled: bool = Field(default=False)
    oauth_connect_google_client_id: str = Field(default="")
    oauth_connect_google_client_secret: str = Field(default="")
    oauth_connect_google_scopes: str = Field(
        default="openid email",
        description=(
            "Space-separated Google scopes asked for when connecting an account, "
            "e.g. 'openid email https://www.googleapis.com/auth/drive.readonly'."
        ),
    )

    # --- Registry health polling (Phase 2 Commit 5) -----------------------
    # Interval between health polls per registered app, in seconds. 0 disables
    # the poller entirely (useful in tests and CI).
    registry_health_interval_seconds: int = Field(default=300, ge=0, le=3600)
    # Per-request timeout for a single health poll (must be < interval).
    registry_health_timeout_seconds: float = Field(default=10.0, ge=1.0, le=60.0)
    # Let registry fetches (manifest + health) reach private, loopback and
    # link-local addresses. Off by default so a registered URL can't reach
    # cloud metadata or the host's LAN (SSRF); turn on only for local dev
    # where apps run on localhost.
    registry_allow_private_urls: bool = Field(default=False)

    # --- Translations (sane_core.i18n) -------------------------------------
    # How often each worker reloads the translation overrides an admin saved,
    # so a fix made through one worker reaches the others. 0 turns it off.
    i18n_overrides_refresh_seconds: int = Field(
        default=60,
        ge=0,
        le=3600,
        description="Seconds between reloads of translation overrides (0: never).",
    )

    # --- CORS -------------------------------------------------------------
    allowed_origins: str = Field(
        default="http://localhost:3000",
        description=(
            "Comma-separated origin allowlist, used for CORS and the CSRF origin check. "
            "In production: no wildcards, and https only (http is allowed for localhost)."
        ),
    )

    # --- Rate limits (slowapi) --------------------------------------------
    # One limiter for the app, keyed by client IP (see ``TRUSTED_PROXIES``).
    # Limits use the ``limits`` syntax: "10/minute", several joined by ";".
    rate_limit_enabled: bool = Field(default=True, description="Turn every rate limit off.")
    rate_limit_storage_uri: str = Field(
        default="memory://",
        description=(
            "Where counters live. memory:// is per process; use redis://host:6379 "
            "to share counts across workers."
        ),
    )
    rate_limit_login: str = Field(default="10/minute;100/hour")
    rate_limit_register: str = Field(default="5/minute;30/hour")
    # Changing your password (POST /auth/me/password) checks the current one,
    # so it is limited like login, per client IP and, separately, per user.
    rate_limit_password_change: str = Field(default="10/minute;100/hour")
    # A flood guard only: the silent per-email / per-IP hourly windows below
    # (MAGIC_LINK_RATE_LIMIT_*) do the real limiting without a visible 429.
    rate_limit_magic_link_request: str = Field(default="30/minute")
    rate_limit_magic_link_verify: str = Field(default="10/minute;60/hour")
    # Shared by OAuth sign-in's authorize and callback routes.
    rate_limit_oauth: str = Field(default="20/minute;200/hour")
    # Shared by connecting an outside account's start and callback routes.
    rate_limit_oauth_connect: str = Field(default="20/minute;200/hour")
    rate_limit_groups_invite: str = Field(default="10/minute;100/hour")
    # Two-step code attempts (second step, disable, recovery codes), counted
    # per client IP and, separately, per user.
    rate_limit_two_step: str = Field(default="5/minute;30/hour")
    # A user's own "export my data" and "delete my data" (/auth/me/export, /auth/me/delete).
    rate_limit_account_export: str = Field(default="5/minute;30/hour")
    rate_limit_account_delete: str = Field(default="5/minute;20/hour")
    # Uploading a profile picture (POST /auth/me/picture): decoding is CPU work.
    rate_limit_account_picture: str = Field(default="10/minute;60/hour")
    # Proxies whose X-Forwarded-For is believed when finding the client IP.
    # Empty (the default) trusts no forwarded header: the client is the TCP peer.
    trusted_proxies: str = Field(
        default="",
        description=(
            "Comma-separated IPs or CIDRs of reverse proxies in front of Sane "
            "(e.g. 172.16.0.0/12 for a Docker network). Empty trusts no forwarded headers."
        ),
    )

    # --- Logs and error tracking -------------------------------------------
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO", description="Root log level."
    )
    log_format: Literal["auto", "json", "console"] = Field(
        default="auto",
        description="auto: JSON lines in production, readable lines elsewhere.",
    )
    sentry_dsn: str = Field(
        default="",
        description=(
            "GlitchTip (or Sentry) DSN. Empty: error tracking is off and sentry-sdk "
            "is never initialised."
        ),
    )
    sentry_environment: str = Field(default="", description="Defaults to ENV.")
    sentry_traces_sample_rate: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Share of requests traced (0 = errors only)."
    )

    # --- Plugin host (feature 002-socket-registry-plugin-loader) -----------
    # Comma-separated plugin ids the loader must skip (opt-out flags).
    # Parsed via the ``plugins_disabled`` property.
    sane_plugins_disabled: str = Field(
        default="",
        description=(
            "Comma-separated plugin ids to skip at load (env SANE_PLUGINS_DISABLED). "
            "Skipped plugins stay visible on GET /api/v1/plugins as skipped/disabled."
        ),
    )
    # Plugin switches (sane_core.plugins.switches): how stale a process's
    # copy of the off list may get before it reads the table again.
    plugin_switch_refresh_seconds: float = Field(
        default=5.0,
        ge=0.0,
        description=(
            "Seconds a process keeps its copy of which plugins are switched off "
            "(env PLUGIN_SWITCH_REFRESH_SECONDS). 0 reads the table on every check."
        ),
    )
    # POST /api/v1/admin/restart ends the server process so its restart policy
    # brings it back with plugins loaded or unloaded per their switches. Off by
    # default: without a restart policy the app would stay down.
    admin_restart_enabled: bool = Field(
        default=False,
        description=(
            "Let super admins restart the server process from the admin pages "
            "(env ADMIN_RESTART_ENABLED). Needs a restart policy, such as Docker's "
            "restart: unless-stopped."
        ),
    )
    # Explicit location of the pin-bearing pyproject.toml. Unset → the
    # loader walks up from CWD to the nearest pyproject with [tool.sane].
    sane_pyproject_path: Path | None = Field(
        default=None,
        description=(
            "Path to the consuming app's pyproject.toml carrying [tool.sane.plugins] "
            "(env SANE_PYPROJECT_PATH). Optional; default is a walk-up search."
        ),
    )

    # --- Background jobs (sane_core.jobs) ---------------------------------
    jobs_modules: str = Field(
        default="",
        description=(
            "Comma-separated Python modules the job worker imports before it starts "
            "(env JOBS_MODULES), so an app's tasks are known: each module registers "
            "its blueprint with sane_core.jobs.register_jobs. Plugins need no entry."
        ),
    )

    # --- Demo mode (sane_core.demo, docs/DEMO.md) --------------------------
    # A demo site runs the app's own code with fake data that resets itself.
    demo: bool = Field(
        default=False,
        description=(
            "Demo mode: show the demo banner, offer a one-click 'try the demo' sign-in "
            "as a demo user, and reset the demo data on DEMO_RESET_CRON. Off by default."
        ),
    )
    demo_reset_cron: str = Field(
        default="0 */6 * * *",
        description=(
            "When the job worker wipes and reseeds the demo data (cron, in UTC). "
            "Default: every 6 hours. Used only with DEMO on."
        ),
    )
    demo_allow_production_reset: bool = Field(
        default=False,
        description=(
            "Let the demo reset run with ENV=production. A demo site runs in production, "
            "so it sets this; any other production install leaves it off."
        ),
    )

    # --- Tenancy / isolation (feature 533-tenancy, opt-in) ----------------
    # OFF by default: bare sane-core and existing distributions stay
    # single-tenant. When true, ``create_sane_app`` mounts ``TenancyMiddleware``
    # (the persona firewall). See ``sane_core.tenancy``.
    tenancy_enabled: bool = Field(
        default=False,
        description="Mount the tenancy persona firewall + enable the isolation model.",
    )
    # Request header that overrides the stored active persona (CF sets this to
    # ``X-CF-Active-Persona``).
    active_persona_header: str = Field(default="X-Active-Persona")
    # Comma-separated path prefixes the firewall gates. Empty → fail-closed
    # (every non-exempt, non-OPTIONS path is gated). Parsed via
    # ``tenancy_scoped_prefix_list``.
    tenancy_scoped_prefixes: str = Field(
        default="",
        description="Comma-separated scoped path prefixes; empty means gate all (fail-closed).",
    )
    # Comma-separated path prefixes exempt from the *persona-required* gate
    # (auth/login/health/persona-management). Parsed via
    # ``tenancy_exempt_prefix_list``.
    tenancy_exempt_prefixes: str = Field(
        default="",
        description="Comma-separated path prefixes exempt from the persona-required gate.",
    )

    # --- Groups ------------------------------------------------------------
    # Who may create a group through the API: any signed-in user ("anyone"),
    # or only a Sane super admin ("sane_admin").
    group_creation: Literal["anyone", "sane_admin"] = Field(
        default="anyone",
        description="Who may create a group: anyone signed in, or only a Sane super admin.",
    )

    # --- Sign-up access gate ---------------------------------------------
    # Who may get an account at all. Checked wherever an account is created
    # (password register, magic link, Google, Microsoft); existing accounts
    # keep signing in. See ``sane_core.auth.signup``.
    signup_mode: Literal["open", "allowlist", "invite_only"] = Field(
        default="open",
        description=(
            "open: anyone may sign up. allowlist: only SIGNUP_ALLOWED_EMAILS / "
            "SIGNUP_ALLOWED_DOMAINS, or someone holding an invite. invite_only: only "
            "someone holding an invite."
        ),
    )
    signup_allowed_emails: str = Field(
        default="",
        description="Comma-separated email addresses that may sign up (SIGNUP_MODE=allowlist).",
    )
    signup_allowed_domains: str = Field(
        default="",
        description=(
            "Comma-separated email domains that may sign up (SIGNUP_MODE=allowlist). "
            "Exact match: example.com does not cover mail.example.com."
        ),
    )

    # --- Media / artifact store (promotion #534, opt-in) ------------------
    # Durable blob storage for content.Media bytes. Additive + opt-in: no
    # module constructs a store unless a consuming app calls
    # ``sane_core.storage.get_media_store``. Defaults keep bare sane-core on
    # LocalDisk with an inert on-disk directory.
    media_store_backend: Literal["local_disk", "object_store", "encrypted_file"] = Field(
        default="local_disk",
        description=(
            "Durable media-blob backend: local_disk (dev/CI default), "
            "object_store (prod, stubbed), encrypted_file (Fernet at rest)."
        ),
    )
    media_store_dir: Path = Field(
        default=Path("./data/media"),
        description="Base directory for LocalDisk/EncryptedFile media blobs + JSON sidecars.",
    )
    media_store_key: str = Field(
        default="",
        description=(
            "urlsafe-base64 Fernet key for the encrypted_file media backend. "
            "Falls back to CONNECTIONS_MASTER_KEY when empty."
        ),
    )

    # --- AI / Design Agent (Phase 4) --------------------------------------
    # Off by default: AI is on only when SANE_MODEL_PROVIDER is set (and the
    # `ai` extra is installed; see plugins/loader.py). Canonical SANE_* env vars.
    #   anthropic  Anthropic API, ANTHROPIC_API_KEY (billed per token)
    #   openai     OpenAI API, OPENAI_API_KEY (billed per token)
    #   local      any OpenAI-compatible model server you run yourself (Ollama,
    #              LM Studio, llama.cpp, Jan, LocalAI) at SANE_LOCAL_MODEL_URL
    #   ollama     the older name for local, at OLLAMA_BASE_URL (kept working)
    sane_model_provider: Literal["anthropic", "openai", "local", "ollama"] | None = None
    # PydanticAI model names use ``provider:model`` form — e.g.,
    # ``anthropic:claude-sonnet-4-20250514``; for local, the model's own name
    # on that server (e.g. ``llama3.2``). Empty falls back to the provider
    # default in ``sane_core.plugins.builtin.design_agent._DEFAULT_MODELS``.
    sane_model_name: str | None = None
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    # The local server's OpenAI-compatible base URL (ends in /v1) and, only if
    # that server asks for one, its key.
    sane_local_model_url: str = "http://localhost:11434/v1"
    sane_local_model_key: str = ""
    ollama_base_url: str = "http://localhost:11434"

    # ---------------------------------------------------------------------
    # Derived / validated
    # ---------------------------------------------------------------------

    @property
    def cors_origins(self) -> list[str]:
        """Parse ``allowed_origins`` into a list, stripping whitespace and empty entries."""
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def plugins_disabled(self) -> list[str]:
        """Parse ``sane_plugins_disabled`` into a clean id list."""
        return [p.strip() for p in self.sane_plugins_disabled.split(",") if p.strip()]

    @property
    def jobs_module_list(self) -> list[str]:
        """Parse ``jobs_modules`` into a clean module-path list."""
        return [m.strip() for m in self.jobs_modules.split(",") if m.strip()]

    @property
    def tenancy_scoped_prefix_list(self) -> list[str]:
        """Parse ``tenancy_scoped_prefixes`` into a clean prefix list."""
        return [p.strip() for p in self.tenancy_scoped_prefixes.split(",") if p.strip()]

    @property
    def tenancy_exempt_prefix_list(self) -> list[str]:
        """Parse ``tenancy_exempt_prefixes`` into a clean prefix list."""
        return [p.strip() for p in self.tenancy_exempt_prefixes.split(",") if p.strip()]

    @property
    def signup_allowed_email_set(self) -> frozenset[str]:
        """``signup_allowed_emails`` as a set of lower-case addresses."""
        return frozenset(_split_lower(self.signup_allowed_emails))

    @property
    def signup_allowed_domain_set(self) -> frozenset[str]:
        """``signup_allowed_domains`` as a set of lower-case domains (no ``@``)."""
        return frozenset(d.removeprefix("@") for d in _split_lower(self.signup_allowed_domains))

    @property
    def trusted_proxy_networks(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        """Parse ``trusted_proxies`` into networks (a bare IP becomes a /32 or /128)."""
        return [
            ipaddress.ip_network(e.strip(), strict=False)
            for e in self.trusted_proxies.split(",")
            if e.strip()
        ]

    @property
    def log_json(self) -> bool:
        """True when log lines are JSON (``LOG_FORMAT=json``, or auto in production)."""
        if self.log_format == "auto":
            return self.is_production
        return self.log_format == "json"

    @property
    def public_base_url(self) -> str:
        """The origin OAuth redirect URIs are built on (no trailing slash).

        ``APP_BASE_URL`` when set, else the first ``ALLOWED_ORIGINS`` entry.
        Raises ``RuntimeError`` when neither names an origin.
        """
        base = self.app_base_url or next(iter(self.cors_origins), "")
        if not base:
            msg = "Set APP_BASE_URL (or ALLOWED_ORIGINS) to build OAuth redirect URIs"
            raise RuntimeError(msg)
        return base.rstrip("/")

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def is_test(self) -> bool:
        return self.env == "test"

    @property
    def ai_enabled(self) -> bool:
        """True when SANE_MODEL_PROVIDER names a provider. AI is off by default."""
        return self.sane_model_provider is not None

    @property
    def model_provider(self) -> Literal["anthropic", "openai", "local"]:
        """Unified model-provider accessor — reads SANE_MODEL_PROVIDER, with
        ``ollama`` read as ``local``; ``anthropic`` when unset (AI is then off,
        see :attr:`ai_enabled`). Code should ALWAYS read
        ``settings.model_provider`` instead of ``settings.sane_model_provider``
        directly.
        """
        if self.sane_model_provider == "ollama":
            return "local"
        if self.sane_model_provider is not None:
            return self.sane_model_provider
        return "anthropic"

    @property
    def model_name(self) -> str:
        """Unified model-name accessor: SANE_MODEL_NAME, or empty for the
        provider's default model."""
        return (self.sane_model_name or "").strip()

    @property
    def local_model_url(self) -> str:
        """The local server's OpenAI-compatible base URL (``.../v1``)."""
        if self.sane_model_provider == "ollama":
            return self.ollama_base_url.rstrip("/") + "/v1"
        return self.sane_local_model_url.rstrip("/")

    @field_validator("sane_pyproject_path", mode="before")
    @classmethod
    def _empty_path_is_unset(cls, v: object) -> object:
        """An empty SANE_PYPROJECT_PATH (as an env template leaves it) means unset.

        Without this, ``""`` becomes ``Path(".")`` and the loader reads the
        working directory instead of walking up to the pin-bearing pyproject.
        """
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("database_url")
    @classmethod
    def _require_postgres(cls, v: str) -> str:
        """DATABASE_URL must be Postgres: Sane no longer runs on SQLite.

        Sane keeps its tables in their own schema and each app and plugin in
        theirs, which SQLite can't do, so dev, tests and CI use Postgres too.
        A driverless ``postgresql://`` or ``postgres://`` URL gets the asyncpg
        driver, which the engine and the migrations need.
        """
        scheme = v.strip().split(":", 1)[0].lower()
        if scheme.startswith("sqlite"):
            msg = (
                "DATABASE_URL is a SQLite URL, and Sane runs only on Postgres "
                "(in development and tests too). Point it at a Postgres database, "
                "e.g. postgresql+asyncpg://sane:<password>@localhost:5432/sane; "
                "the dev compose file starts one (see docs/SETUP.md)."
            )
            raise ValueError(msg)
        if scheme not in _DRIVERLESS_POSTGRES and not scheme.startswith("postgresql+"):
            msg = "DATABASE_URL must be a Postgres URL starting with postgresql+asyncpg://"
            raise ValueError(msg)
        return asyncpg_url(v)

    @field_validator("demo_reset_cron")
    @classmethod
    def _validate_demo_reset_cron(cls, v: str) -> str:
        """DEMO_RESET_CRON must be a cron expression the job scheduler can read."""
        from croniter import croniter  # noqa: PLC0415 — procrastinate's own cron parser

        value = " ".join(v.split())
        if not croniter.is_valid(value):
            msg = "DEMO_RESET_CRON is not a valid cron expression (e.g. '0 */6 * * *')."
            raise ValueError(msg)
        return value

    @field_validator("app_base_url")
    @classmethod
    def _validate_app_base_url(cls, v: str) -> str:
        """APP_BASE_URL must be a bare http(s) origin: no path, query or fragment."""
        value = v.strip().rstrip("/")
        if not value:
            return ""
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            msg = "APP_BASE_URL must start with http:// or https:// and name a host"
            raise ValueError(msg)
        if parts.path or parts.query or parts.fragment or "@" in parts.netloc:
            msg = "APP_BASE_URL must be an origin only (no path, query, fragment or user info)"
            raise ValueError(msg)
        return value

    @field_validator("auth_authentik_url")
    @classmethod
    def _validate_authentik_url(cls, v: str) -> str:
        """AUTH_AUTHENTIK_URL must be a bare http(s) origin: no path, query or fragment."""
        value = v.strip().rstrip("/")
        if not value:
            return ""
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            msg = "AUTH_AUTHENTIK_URL must start with http:// or https:// and name a host"
            raise ValueError(msg)
        if parts.path or parts.query or parts.fragment or "@" in parts.netloc:
            msg = (
                "AUTH_AUTHENTIK_URL must be an origin only (no path, query, fragment or user info)"
            )
            raise ValueError(msg)
        return value

    @field_validator("auth_authentik_slug")
    @classmethod
    def _validate_authentik_slug(cls, v: str) -> str:
        """An Authentik slug is letters, digits, hyphens and underscores only."""
        value = v.strip()
        if value and not _AUTHENTIK_SLUG_RE.fullmatch(value):
            msg = "AUTH_AUTHENTIK_SLUG may hold only letters, digits, '-' and '_'"
            raise ValueError(msg)
        return value

    @field_validator("allowed_origins")
    @classmethod
    def _validate_origins(cls, v: str, info) -> str:
        """In production, refuse wildcard origins and plain-http ones off localhost.

        These origins are trusted with the session cookie (CORS with
        credentials, and the CSRF origin check), so in production each must be
        an https origin; http is accepted only for localhost.
        """
        env = info.data.get("env", "development")
        if env != "production":
            return v
        if "*" in v:
            msg = "ALLOWED_ORIGINS must not contain wildcards in production"
            raise ValueError(msg)
        for origin in (o.strip() for o in v.split(",")):
            if not origin:
                continue
            parts = urlsplit(origin)
            local_http = parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS
            if parts.scheme != "https" and not local_http:
                msg = (
                    f"ALLOWED_ORIGINS entry {origin!r} must use https in production "
                    "(http is allowed only for localhost)"
                )
                raise ValueError(msg)
        return v

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, v: object) -> object:
        """Accept LOG_LEVEL=info as well as INFO."""
        return v.strip().upper() if isinstance(v, str) else v

    @field_validator("trusted_proxies")
    @classmethod
    def _validate_trusted_proxies(cls, v: str) -> str:
        """Every TRUSTED_PROXIES entry must be an IP address or CIDR network."""
        for entry in (e.strip() for e in v.split(",")):
            if not entry:
                continue
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError as exc:
                msg = f"TRUSTED_PROXIES entry {entry!r} is not an IP address or CIDR"
                raise ValueError(msg) from exc
        return v

    @field_validator(
        "rate_limit_login",
        "rate_limit_register",
        "rate_limit_password_change",
        "rate_limit_magic_link_request",
        "rate_limit_magic_link_verify",
        "rate_limit_oauth",
        "rate_limit_oauth_connect",
        "rate_limit_groups_invite",
        "rate_limit_two_step",
        "rate_limit_account_export",
        "rate_limit_account_delete",
    )
    @classmethod
    def _validate_rate_limit(cls, v: str) -> str:
        """Fail at startup, not at the first request, on a malformed limit."""
        try:
            parse_many(v)
        except ValueError as exc:
            msg = f"{v!r} is not a rate limit (expected e.g. '10/minute' or '5/minute;50/hour')"
            raise ValueError(msg) from exc
        return v

    @field_validator("two_step_required_for_admins")
    @classmethod
    def _two_step_on_in_production(cls, v: bool, info) -> bool:
        """Production can't run admins without two-step: refuse to start."""
        if not v and info.data.get("env", "development") == "production":
            msg = (
                "TWO_STEP_REQUIRED_FOR_ADMINS=false is allowed only with ENV=test or "
                "ENV=development; admins must use two-step sign-in in production."
            )
            raise ValueError(msg)
        return v

    @field_validator("signup_allowed_emails")
    @classmethod
    def _validate_signup_emails(cls, v: str) -> str:
        """Each SIGNUP_ALLOWED_EMAILS entry is one plain address (``name@domain``)."""
        for position, entry in enumerate(_split_lower(v), 1):
            local, sep, domain = entry.rpartition("@")
            if not sep or not local or "@" in local or not _DOMAIN.fullmatch(domain):
                msg = f"SIGNUP_ALLOWED_EMAILS entry {position} is not an email address."
                raise ValueError(msg)
        return v

    @field_validator("signup_allowed_domains")
    @classmethod
    def _validate_signup_domains(cls, v: str) -> str:
        """Each SIGNUP_ALLOWED_DOMAINS entry is a domain (``example.com``, ``@`` optional)."""
        for entry in _split_lower(v):
            if not _DOMAIN.fullmatch(entry.removeprefix("@")):
                msg = f"SIGNUP_ALLOWED_DOMAINS entry {entry!r} is not a domain like example.com."
                raise ValueError(msg)
        return v

    @model_validator(mode="after")
    def _validate_signup_gate(self) -> Settings:
        """An allowlist with nothing on it would let nobody but invitees in.

        That is what ``invite_only`` says, so require one of the lists rather
        than guess which the operator meant.
        """
        if self.signup_mode == "allowlist" and not (
            self.signup_allowed_email_set or self.signup_allowed_domain_set
        ):
            msg = (
                "SIGNUP_MODE=allowlist needs SIGNUP_ALLOWED_EMAILS or SIGNUP_ALLOWED_DOMAINS "
                "(use SIGNUP_MODE=invite_only to let in only people holding an invite)."
            )
            raise ValueError(msg)
        if self.signup_mode == "allowlist" and not (
            self.magic_link_effectively_enabled
            or self.google_effectively_enabled
            or self.microsoft_effectively_enabled
            or self.authentik_effectively_enabled
        ):
            warnings.warn(
                "SIGNUP_MODE=allowlist admits only a proved email (magic link, Google, "
                "Microsoft or Authentik), and none of those is enabled: password sign-ups "
                "need an invite.",
                RuntimeWarning,
                stacklevel=2,
            )
        return self

    @field_validator("connections_keys")
    @classmethod
    def _check_connection_keys(cls, v: str) -> str:
        """Each CONNECTIONS_KEYS entry is '<version>:<key>' with a real Fernet key."""
        parse_connection_keys(v)
        return v

    @field_validator("connections_master_key")
    @classmethod
    def _require_master_key(cls, v: str, info) -> str:
        """An encryption key is required, and must be a real Fernet key.

        Sane refuses to start without CONNECTIONS_MASTER_KEY (or, for an
        install that has rotated, CONNECTIONS_KEYS) outside ENV=test, so
        stored credentials are never written in the clear or left unreadable
        by a key that was never set. A malformed key fails here, at startup,
        instead of at the first encrypt.
        """
        env = info.data.get("env", "development")
        extra = info.data.get("connections_keys", "")
        if not v:
            if env == "test" or extra:
                return v
            msg = (
                f"CONNECTIONS_MASTER_KEY is required (ENV={env}). "
                "Generate with: python -c 'from cryptography.fernet import Fernet; "
                "print(Fernet.generate_key().decode())'"
            )
            raise ValueError(msg)
        try:
            Fernet(v.encode("utf-8"))
        except (ValueError, TypeError) as exc:
            msg = "CONNECTIONS_MASTER_KEY is not a valid Fernet key (32 bytes, urlsafe base64)."
            raise ValueError(msg) from exc
        if 1 in parse_connection_keys(extra):
            msg = (
                "Key version 1 is CONNECTIONS_MASTER_KEY; "
                "don't list version 1 in CONNECTIONS_KEYS as well."
            )
            raise ValueError(msg)
        return v

    @property
    def connection_keys(self) -> dict[int, str]:
        """Every configured connection key by version (CONNECTIONS_MASTER_KEY is 1)."""
        keys = parse_connection_keys(self.connections_keys)
        if self.connections_master_key:
            keys[1] = self.connections_master_key
        return keys

    # ---------------------------------------------------------------------
    # Auth provider derived predicates + startup validation
    # ---------------------------------------------------------------------

    @property
    def google_effectively_enabled(self) -> bool:
        """True iff the Google flag is on AND both credentials are present."""
        return bool(
            self.auth_google_enabled
            and self.auth_google_client_id
            and self.auth_google_client_secret
        )

    @property
    def microsoft_effectively_enabled(self) -> bool:
        """True iff the Microsoft flag is on AND both credentials are present."""
        return bool(
            self.auth_microsoft_enabled
            and self.auth_microsoft_client_id
            and self.auth_microsoft_client_secret
        )

    @property
    def authentik_effectively_enabled(self) -> bool:
        """True iff the Authentik flag is on AND its URL, slug and credentials are set."""
        return bool(
            self.auth_authentik_enabled
            and self.auth_authentik_url
            and self.auth_authentik_slug
            and self.auth_authentik_client_id
            and self.auth_authentik_client_secret
        )

    @property
    def google_connect_client_id(self) -> str:
        """Client id for connecting Google accounts (falls back to sign-in's)."""
        return self.oauth_connect_google_client_id or self.auth_google_client_id

    @property
    def google_connect_client_secret(self) -> str:
        """Client secret for connecting Google accounts (falls back to sign-in's)."""
        return self.oauth_connect_google_client_secret or self.auth_google_client_secret

    @property
    def google_connect_effectively_enabled(self) -> bool:
        """True iff connecting Google is on AND a client id + secret resolve."""
        return bool(
            self.oauth_connect_google_enabled
            and self.google_connect_client_id
            and self.google_connect_client_secret
        )

    @property
    def magic_link_effectively_enabled(self) -> bool:
        """True iff magic-link flag is on AND provider config is complete.

        Resend requires ``RESEND_API_KEY`` and ``EMAIL_FROM``; the ``console``
        provider (dev/test only) requires only ``EMAIL_FROM`` for the
        log-rendered "from" line.
        """
        if not self.auth_magic_link_enabled:
            return False
        if self.magic_link_provider == "resend":
            return bool(self.resend_api_key and self.email_from)
        # console provider only ships in non-prod; still requires from-line.
        return bool(self.email_from)

    @property
    def email_configured(self) -> bool:
        """True iff the configured sender can send email (used for invites).

        Same provider as magic links, but independent of the magic-link sign-in
        flag: an app can send invites without offering magic-link sign-in.
        """
        if self.magic_link_provider == "resend":
            return bool(self.resend_api_key and self.email_from)
        # The console provider only logs, and refuses to run in production.
        return bool(self.email_from) and not self.is_production

    @property
    def password_effectively_enabled(self) -> bool:
        """Password method needs no extra credentials — flag is enough."""
        return self.auth_password_enabled

    def _check_authentik(self, *, prod: bool) -> None:
        """Authentik on needs its URL, slug and client; production needs https."""
        if self.auth_authentik_enabled and not (
            self.auth_authentik_url
            and self.auth_authentik_slug
            and self.auth_authentik_client_id
            and self.auth_authentik_client_secret
        ):
            msg = (
                "AUTH_AUTHENTIK_ENABLED is true but AUTH_AUTHENTIK_URL/AUTH_AUTHENTIK_SLUG/"
                "AUTH_AUTHENTIK_CLIENT_ID/AUTH_AUTHENTIK_CLIENT_SECRET are not all set."
            )
            if prod:
                raise ValueError(msg)
            warnings.warn(msg, RuntimeWarning, stacklevel=2)
        if prod and self.auth_authentik_url.startswith("http://"):
            msg = "AUTH_AUTHENTIK_URL must use https in production."
            raise ValueError(msg)

    @model_validator(mode="after")
    def _validate_auth_providers(self) -> Settings:
        """Enforce the spec's startup contract for auth providers.

        Rules:
        - At least one method MUST be effectively enabled (FR-002 + spec
          Assumptions: "at least one method enabled" is config-validated).
          A demo site's one-click demo sign-in (``DEMO``) counts as one.
        - In production, a method whose flag is True but whose credentials
          are missing is a hard error (fail loudly).
        - In development/test, the same situation downgrades to a warning
          (the method is treated as not effectively enabled).
        """
        prod = self.env == "production"

        # Per-method credential checks (only fire when the flag is True).
        if self.auth_google_enabled and not (
            self.auth_google_client_id and self.auth_google_client_secret
        ):
            msg = (
                "AUTH_GOOGLE_ENABLED is true but AUTH_GOOGLE_CLIENT_ID/"
                "AUTH_GOOGLE_CLIENT_SECRET are not set."
            )
            if prod:
                raise ValueError(msg)
            warnings.warn(msg, RuntimeWarning, stacklevel=2)

        if self.auth_microsoft_enabled and not (
            self.auth_microsoft_client_id and self.auth_microsoft_client_secret
        ):
            msg = (
                "AUTH_MICROSOFT_ENABLED is true but AUTH_MICROSOFT_CLIENT_ID/"
                "AUTH_MICROSOFT_CLIENT_SECRET are not set."
            )
            if prod:
                raise ValueError(msg)
            warnings.warn(msg, RuntimeWarning, stacklevel=2)

        self._check_authentik(prod=prod)

        if self.oauth_connect_google_enabled and not (
            self.google_connect_client_id and self.google_connect_client_secret
        ):
            msg = (
                "OAUTH_CONNECT_GOOGLE_ENABLED is true but no client is set: set "
                "OAUTH_CONNECT_GOOGLE_CLIENT_ID/OAUTH_CONNECT_GOOGLE_CLIENT_SECRET "
                "(or the AUTH_GOOGLE_* pair they fall back to)."
            )
            if prod:
                raise ValueError(msg)
            warnings.warn(msg, RuntimeWarning, stacklevel=2)

        if self.auth_magic_link_enabled:
            if self.magic_link_provider == "resend" and not (
                self.resend_api_key and self.email_from
            ):
                msg = (
                    "AUTH_MAGIC_LINK_ENABLED is true with provider=resend but "
                    "RESEND_API_KEY/EMAIL_FROM are not set."
                )
                if prod:
                    raise ValueError(msg)
                warnings.warn(msg, RuntimeWarning, stacklevel=2)
            if self.magic_link_provider == "console" and prod:
                msg = (
                    "MAGIC_LINK_PROVIDER=console is for development only and "
                    "MUST NOT be used in production."
                )
                raise ValueError(msg)

        if self.email_backend == "console" and prod:
            msg = (
                "EMAIL_BACKEND=console is for development only and MUST NOT be used in production."
            )
            raise ValueError(msg)

        # At-least-one-effectively-enabled gate.
        any_enabled = (
            self.password_effectively_enabled
            or self.google_effectively_enabled
            or self.microsoft_effectively_enabled
            or self.authentik_effectively_enabled
            or self.magic_link_effectively_enabled
            or self.demo
        )
        if not any_enabled:
            msg = (
                "No auth methods are effectively enabled. Enable at least one of "
                "AUTH_PASSWORD_ENABLED, AUTH_GOOGLE_ENABLED (+ credentials), "
                "AUTH_MICROSOFT_ENABLED (+ credentials), "
                "AUTH_AUTHENTIK_ENABLED (+ URL, slug and credentials), or "
                "AUTH_MAGIC_LINK_ENABLED (+ provider credentials), or DEMO."
            )
            raise ValueError(msg)

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached Settings instance.

    Cached via ``@lru_cache`` so settings are read from env exactly once per process.
    Tests override via ``get_settings.cache_clear()`` in fixtures.
    """
    return Settings()  # type: ignore[call-arg]
