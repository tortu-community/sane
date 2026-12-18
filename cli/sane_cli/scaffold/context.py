"""Input validation + the Jinja2 render context for the scaffold (research R1).

The context is small and explicit: everything a template may reference is
built here, in one place, from the two operator answers plus the pinned
versions and the scaffold timestamp.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from sane_cli import __version__
from sane_cli.manifest import (
    HOSTNAME_RULE,
    PREFIX_RULE,
    is_valid_hostname,
    is_valid_prefix,
)
from sane_cli.pin import (
    SANE_CORE_GIT_URL,
    SANE_CORE_PIN,
    SANE_CORE_SUBDIR,
    SANE_CORE_TAG_PREFIX,
    CliSource,
    sane_cli_source,
)

__all__ = [
    "APP_NAME_RULE",
    "PREFIX_RULE",
    "HOSTNAME_RULE",
    "validate_app_name",
    "validate_prefix",
    "validate_hostname",
    "build_context",
    "PIN_CONTEXT",
]

#: Where sane-core installs from (pin.py), for templates: the backend's
#: [tool.uv.sources] entry is rendered from these, never hard-coded.
PIN_CONTEXT: dict[str, str] = {
    "sane_core_git_url": SANE_CORE_GIT_URL,
    "sane_core_tag_prefix": SANE_CORE_TAG_PREFIX,
    "sane_core_subdir": SANE_CORE_SUBDIR,
}


# The app name lands in a file path (charter/<name>-definition.yaml) and, as
# plain text, in shell scripts, Python, TypeScript, TOML and YAML. A strict
# character set keeps it inert in every one of them.
APP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
APP_NAME_RULE = (
    "1-64 characters: ASCII letters, digits, spaces, '.', '_' or '-', "
    "starting with a letter or digit, with no '..'"
)


def validate_app_name(value: str) -> str:
    """Return the validated (stripped) app name or raise ValueError with the rule."""
    name = value.strip()
    if not APP_NAME_RE.fullmatch(name) or ".." in name:
        raise ValueError(f"Invalid app name {value!r}. Rule: {APP_NAME_RULE}.")
    return name


def validate_prefix(value: str) -> str:
    """Return the validated prefix or raise ValueError with the rule stated."""
    if not is_valid_prefix(value):
        raise ValueError(f"Invalid app prefix {value!r}. Rule: {PREFIX_RULE}.")
    return value


def validate_hostname(value: str) -> str:
    """Return the validated (lowercased) hostname or raise ValueError with the rule."""
    normalized = value.strip().lower()
    if not is_valid_hostname(normalized):
        raise ValueError(f"Invalid production hostname {value!r}. Rule: must be {HOSTNAME_RULE}.")
    return normalized


def build_context(
    app_name: str,
    prefix: str,
    hostname: str,
    *,
    now: datetime | None = None,
    cli_source: CliSource | None = None,
    ai: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build the full render context from validated inputs.

    Derived values: ``env_prefix`` is the uppercased prefix (Constitution
    §VI.6), ``dev_hostname`` is ``<prefix>.localhost`` (Constitution §III.4),
    ``scaffolded_at`` is an ISO 8601 timestamp with offset (data-model §1).
    ``sane_cli_spec`` is where this sane-cli came from (pin.sane_cli_source),
    which the app's ``bin/sane`` runs. ``ai`` is the AI choice
    (:meth:`sane_cli.scaffold.ai.AiChoice.context`); none means no AI.
    """
    app_name = validate_app_name(app_name)
    prefix = validate_prefix(prefix)
    hostname = validate_hostname(hostname)
    timestamp = now if now is not None else datetime.now().astimezone()
    if timestamp.tzinfo is None:
        raise ValueError("scaffold timestamp must carry a UTC offset")
    return {
        "app_name": app_name,
        "app_prefix": prefix,
        "production_hostname": hostname,
        "env_prefix": prefix.upper(),
        "dev_hostname": f"{prefix}.localhost",
        "sane_core_version": SANE_CORE_PIN,
        "sane_cli_version": __version__,
        "scaffolded_at": timestamp.isoformat(),
        "sane_cli_spec": (cli_source or sane_cli_source(__version__)).spec,
        **PIN_CONTEXT,
        "ai_provider": "none",
        "ai_local_url": "",
        "ai_model": "",
        **(ai or {}),
    }
