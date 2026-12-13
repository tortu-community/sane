"""Secrets setup for ``sane init``: pick where secrets live, then write ``.env``.

The scaffold's ``.env.example`` (committed) lists every key the app reads.
``.env`` (git-ignored) is the developer's copy, and its ``SECRETS_PROVIDER``
switch picks where values come from; ``scripts/with-secrets.sh`` reads it:

- ``env``: the values are written in ``.env`` itself.
- ``1password``: ``.env`` holds only the switch, the vault and the app
  environment; each key is fetched through the op CLI (signed in on a laptop,
  or a service account token on a server) from an item named
  ``<app>-<APP_ENV>-<key>``, field ``credential``.

A template key with a value is a setting, not a secret, as in the template's
own ``scripts/secrets/run.py``; only the empty keys are walked through.
"""

from __future__ import annotations

import base64
import json
import os
import secrets as secrets_lib
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import typer

from sane_cli.console import stdout

PROVIDERS: tuple[str, ...] = ("env", "1password")
# No default: a run with no --secrets and no terminal stops (see commands/init.py),
# so plain text on disk is always a choice someone made.

#: Shown whenever .env is chosen, at the prompt or with --secrets env.
PLAIN_ENV_WARNING = (
    "A .env file keeps every key in plain text in the app folder. It is "
    "git-ignored and readable only by you, but it isn't encrypted: anything "
    "that can read the folder can read the keys, including backups, sync "
    "tools, a copied or zipped folder, coding agents and a lost laptop. Fine "
    "for trying Sane on your own machine; for anything shared or deployed, "
    "use 1password or another provider (docs/SECRETS_PROVIDERS.md)."
)
TEMPLATE_NAME = ".env.example"
ENV_NAME = ".env"

#: The provider's own settings; never walked through as secrets.
SETTINGS: tuple[str, ...] = ("SECRETS_PROVIDER", "SECRETS_APP", "APP_ENV", "OP_VAULT")

#: Keys that hold a Fernet key (32 random bytes, urlsafe base64).
FERNET_KEYS: frozenset[str] = frozenset({"CONNECTIONS_MASTER_KEY", "MEDIA_STORE_KEY"})

_CHOICES = {"1": "env", "2": "1password", "env": "env", "1password": "1password"}


@dataclass(frozen=True)
class TemplateKey:
    key: str
    value: str
    optional: bool
    setting: bool
    op_hint: str

    @property
    def generated(self) -> bool:
        """Signing and encryption keys are random, so sane init can make them."""
        return self.fernet or self.key == "SECRET_KEY" or self.key.endswith("_SECRET_KEY")

    @property
    def fernet(self) -> bool:
        """Encryption keys are Fernet keys, not hex."""
        return self.key in FERNET_KEYS

    def new_value(self) -> str:
        """A fresh random value in this key's format."""
        if self.fernet:
            return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
        return secrets_lib.token_hex(32)

    @property
    def generate_hint(self) -> str:
        if self.fernet:
            return (
                "python3 -c 'import base64, os; "
                "print(base64.urlsafe_b64encode(os.urandom(32)).decode())'"
            )
        return "python3 -c 'import secrets; print(secrets.token_hex(32))'"


def parse_template(text: str) -> list[TemplateKey]:
    """Read ``KEY=value  # hints`` lines; comments and blanks are skipped."""
    keys: list[TemplateKey] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, rest = line.partition("=")
        value, _, comment = rest.partition(" #")
        hints = [hint.strip() for hint in comment.strip().lstrip("#").split(";")]
        op_hint = next((h[3:].strip() for h in hints if h.startswith("op:")), "")
        value = value.strip()
        key = key.strip()
        keys.append(
            TemplateKey(
                key=key,
                value=value,
                optional="optional" in hints,
                setting="setting" in hints or bool(value) or key in SETTINGS,
                op_hint=op_hint,
            )
        )
    return keys


def secret_keys(template: list[TemplateKey]) -> list[TemplateKey]:
    return [entry for entry in template if not entry.setting]


def item_name(app: str, app_env: str, entry: TemplateKey) -> tuple[str, str]:
    """Return the 1Password ``(item title, field)`` the provider reads for *entry*."""
    suffix, _, field = entry.op_hint.partition("/")
    suffix = suffix or entry.key.lower().replace("_", "-")
    return f"{app}-{app_env}-{suffix}", field or "credential"


def validate_provider(value: str) -> str:
    choice = _CHOICES.get(value.strip().lower())
    if choice is None:
        raise ValueError(f"Unknown secrets provider {value!r}: use env or 1password.")
    return choice


def warn_plain_env() -> None:
    """Say what keeping keys in .env means, in plain words."""
    stdout.print(f"[yellow]Plain text on disk:[/yellow] {PLAIN_ENV_WARNING}")


def prompt_provider() -> str:
    """Ask where secrets live, before any work starts.

    There is no default: Enter alone asks again, and picking .env shows what
    that means and asks once more, so plain text on disk is a conscious choice.
    """
    stdout.print(
        "Where will this app's secrets live?\n"
        "  1) a .env file in the app folder (git-ignored, plain text)\n"
        "  2) 1Password, through the op CLI (a service account on servers)"
    )
    while True:
        answer = typer.prompt("Choose 1 or 2")
        try:
            choice = validate_provider(answer)
        except ValueError as exc:
            stdout.print(f"[yellow]{exc}[/yellow]")
            continue
        if choice != "env":
            return choice
        warn_plain_env()
        if typer.confirm("Keep this app's keys in plain text in .env?", default=False):
            return choice


def render_env(template_text: str, values: dict[str, str]) -> str:
    """The template with *values* filled in; comments and order are kept."""
    lines: list[str] = []
    for raw in template_text.splitlines():
        stripped = raw.strip()
        key = stripped.partition("=")[0].strip()
        if stripped and not stripped.startswith("#") and "=" in stripped and key in values:
            lines.append(f"{key}={values[key]}")
        else:
            lines.append(raw)
    return "\n".join(lines) + "\n"


def write_env(target: Path, text: str) -> Path:
    """Write ``.env`` readable by its owner only."""
    path = target / ENV_NAME
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    path.chmod(0o600)
    return path


def generate_keys(target: Path) -> dict[str, str]:
    """Fresh values for every signing and encryption key in *target*'s ``.env.example``.

    ``sane init`` makes these before the hello-world smoke (the backend needs
    ``SECRET_KEY`` at import time, before ``.env`` exists) and then offers the
    same values to :func:`setup`, so the smoke and ``.env`` agree.
    """
    template_text = (target / TEMPLATE_NAME).read_text(encoding="utf-8")
    return {
        entry.key: entry.new_value()
        for entry in secret_keys(parse_template(template_text))
        if entry.generated
    }


def _ask_value(entry: TemplateKey, generated: str | None = None) -> str:
    if entry.generated:
        label = f"{entry.key} (Enter to generate one)"
    elif entry.optional:
        label = f"{entry.key} (optional, Enter to skip)"
    else:
        label = f"{entry.key} (Enter to fill in later)"
    value = typer.prompt(label, default="", show_default=False, hide_input=True)
    if not value and entry.generated:
        value = generated or entry.new_value()
    return value


def _existing_items(vault: str) -> set[str]:
    out = subprocess.run(
        ["op", "item", "list", "--vault", vault, "--format", "json"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {item.get("title", "") for item in json.loads(out or "[]")}


def setup(
    target: Path,
    provider: str,
    *,
    app: str,
    interactive: bool,
    op_vault: str | None = None,
    app_env: str = "dev",
    which: Callable[[str], str | None] = shutil.which,
    list_items: Callable[[str], set[str]] = _existing_items,
    generated: dict[str, str] | None = None,
) -> list[str]:
    """Write ``.env`` for *provider* and walk through each secret; return notices.

    *generated* holds keys made earlier (see :func:`generate_keys`);
    they are used wherever a key would otherwise be generated here.
    """
    generated = generated or {}
    template_text = (target / TEMPLATE_NAME).read_text(encoding="utf-8")
    keys = secret_keys(parse_template(template_text))
    values: dict[str, str] = {"SECRETS_PROVIDER": provider, "SECRETS_APP": app}

    if provider == "env":
        if interactive and keys:
            stdout.print(
                "[bold]Secrets[/bold]: each value goes into .env (git-ignored), "
                "and nothing you type is shown."
            )
        for entry in keys:
            if interactive:
                values[entry.key] = _ask_value(entry, generated.get(entry.key))
            elif entry.generated:
                values[entry.key] = generated.get(entry.key) or entry.new_value()
        write_env(target, render_env(template_text, values))
        empty = [e.key for e in keys if not values.get(e.key) and not e.optional]
        notices = ["Secrets: written to .env in plain text (git-ignored, owner-only)."]
        if empty:
            notices.append(f"Still empty in .env: {', '.join(empty)}.")
        return notices

    # 1password: .env carries the switch only; values stay in the vault.
    vault = op_vault
    if not vault and interactive:
        vault = typer.prompt("1Password vault ID (from `op vault list`)").strip()
    if interactive:
        app_env = typer.prompt("App environment (dev or prod)", default=app_env).strip()
    values.update({"OP_VAULT": vault or "", "APP_ENV": app_env})
    write_env(target, render_env(template_text, values))

    stdout.print(
        f"[bold]Secrets[/bold]: 1Password vault {vault or '(not set)'}. "
        "Create each item below as an API Credential, with the value in the field named:"
    )
    wanted = []
    for entry in keys:
        title, field = item_name(app, app_env, entry)
        wanted.append((title, entry))
        note = " (optional)" if entry.optional else ""
        hint = f" (generate: {entry.generate_hint})" if entry.generated else ""
        stdout.print(f"  {title}  field {field}{note}{hint}")

    notices = [f"Secrets: 1Password, vault {vault or '(not set)'}; .env holds only the switch."]
    if which("op") is None:
        notices.append(
            "The op CLI isn't installed here. Install it to run the app; on a server, "
            "set OP_SERVICE_ACCOUNT_TOKEN in the environment (never in .env)."
        )
        return notices
    if interactive and vault and typer.confirm("Check the vault for these items now?", True):
        try:
            have = list_items(vault)
        except (subprocess.CalledProcessError, OSError, ValueError) as exc:
            notices.append(f"Couldn't list the vault ({exc.__class__.__name__}); check op signin.")
            return notices
        missing = [title for title, entry in wanted if title not in have and not entry.optional]
        if missing:
            notices.append(f"Not in the vault yet: {', '.join(missing)}.")
        else:
            notices.append("Every required item is in the vault.")
    return notices
