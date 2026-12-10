"""Sane secrets provider ``infisical``: Infisical, through the infisical CLI.

The app's keys are secrets in one Infisical project, environment and folder.
Each secret's name is the environment variable it becomes. The command runs
under ``infisical run``, which fetches that folder's secrets and starts the
command with them in its environment. No value is put on a command line.

Sign-in: on a laptop, ``infisical login`` (kept in the system keyring); on a
server, a machine identity's access token in ``INFISICAL_TOKEN``, taken from
the calling environment only, never from ``.env``.

Settings, in ``.env`` or the environment:

    INFISICAL_PROJECT_ID  the project to read (required)
    INFISICAL_ENV         the environment slug (default: APP_ENV, so dev or prod)
    INFISICAL_PATH        the folder (default /)
    INFISICAL_DOMAIN      a self-hosted or EU instance, e.g. https://eu.infisical.com

Read-only: values are set in Infisical itself (see README.md).

Standard library only, so the runner can load it under any python3.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

__version__ = "0.1.0"

TOKEN_VAR = "INFISICAL_TOKEN"  # noqa: S105 (a variable name, not a token)
# Sign-in material that must never sit in .env.
SIGN_IN_VARS = {TOKEN_VAR, "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET"}
TIMEOUT = 60  # seconds for a listing or a write; infisical run itself has no limit
# APP_ENV -> Infisical's default environment slugs.
ENV_SLUGS = {"dev": "dev", "development": "dev", "prod": "prod", "production": "prod"}
# Names infisical run never injects (its docs: secrets override the shell, except these).
RESERVED = {"HOME", "PATH", "PS1", "PS2", "PWD", "EDITOR", "XAUTHORITY", "USER", "TERM"}
RESERVED |= {"TERMINFO", "SHELL", "MAIL"}
RESERVED_PREFIXES = ("XDG_", "LC_")
_POSIX_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def written_in_dotenv(root: str | None, names: set[str]) -> list[str]:
    """Which of *names* are given a value in the app's .env. Names only."""
    if not root:
        return []
    path = Path(root) / ".env"
    if not path.is_file():
        return []
    found = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, _, rest = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = rest.split(" #", 1)[0].strip().strip("'\"")
        if key in names and value and key not in found:
            found.append(key)
    return sorted(found)


def env_slug(settings) -> str:
    """The Infisical environment slug for this run."""
    if settings.get("INFISICAL_ENV"):
        return settings["INFISICAL_ENV"]
    app_env = settings.get("APP_ENV") or "dev"
    return ENV_SLUGS.get(app_env, app_env)


def _reserved(key: str) -> bool:
    return key in RESERVED or key.startswith(RESERVED_PREFIXES)


class InfisicalProvider:
    name = "infisical"
    api = 1
    # infisical run hands values to the command in memory. The CLI itself keeps
    # a copy of fetched secrets under ~/.infisical for offline use (README.md).
    writes_to_disk = False
    settings_keys = ("INFISICAL_PROJECT_ID", "INFISICAL_ENV", "INFISICAL_PATH", "INFISICAL_DOMAIN")

    def __init__(self, *, which=shutil.which, run=subprocess.run, environ=None):
        self._which = which
        self._run = run
        self._environ = environ

    # --- helpers ---------------------------------------------------------------------

    @property
    def environ(self):
        return os.environ if self._environ is None else self._environ

    def _where(self, settings) -> list[str]:
        """The flags that pick project, environment, folder and instance."""
        args = [
            f"--env={env_slug(settings)}",
            f"--projectId={settings['INFISICAL_PROJECT_ID']}",
            f"--path={settings.get('INFISICAL_PATH') or '/'}",
        ]
        if settings.get("INFISICAL_DOMAIN"):
            args.append(f"--domain={settings['INFISICAL_DOMAIN']}")
        return args

    def _label(self, settings) -> str:
        return f"{env_slug(settings)}:{settings.get('INFISICAL_PATH') or '/'}"

    def _call(self, args):
        """Run the infisical CLI; None if it couldn't run or failed."""
        try:
            done = self._run(
                ["infisical", *args],
                capture_output=True,
                text=True,
                check=False,
                env=dict(self.environ),
                timeout=TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done if done.returncode == 0 else None

    def _secrets(self, settings) -> dict[str, str] | None:
        """Every secret in the folder, values included, parsed in memory.

        ``infisical secrets`` prints values with the names; there is no
        names-only listing. The output goes to a pipe, is parsed here, and only
        what the caller asks for leaves this method. None if the CLI fails.
        """
        if not settings.get("INFISICAL_PROJECT_ID"):
            return None
        done = self._call(["secrets", *self._where(settings), "--output", "json", "--silent"])
        if done is None:
            return None
        try:
            data = json.loads(done.stdout or "[]")
        except ValueError:
            return None
        if not isinstance(data, list):
            return None
        return {
            str(s.get("secretKey", "")): str(s.get("secretValue", ""))
            for s in data
            if isinstance(s, dict) and s.get("secretKey")
        }

    def _stop(self, settings) -> str:
        """Why launch() can't run, or ""."""
        if not settings.get("INFISICAL_PROJECT_ID"):
            return "SECRETS_PROVIDER=infisical needs INFISICAL_PROJECT_ID in .env"
        if not self._which("infisical"):
            return "SECRETS_PROVIDER=infisical needs the infisical CLI on PATH"
        return ""

    def _preflight(self, keys, settings) -> list[str]:
        """Problems found without running the CLI."""
        problems = []
        if not settings.get("INFISICAL_PROJECT_ID"):
            problems.append(
                "SECRETS_PROVIDER=infisical needs INFISICAL_PROJECT_ID in .env "
                "(the project to read; it's in the project's settings)"
            )
        domain = settings.get("INFISICAL_DOMAIN", "")
        if domain and not domain.startswith(("https://", "http://")):
            problems.append(
                f"INFISICAL_DOMAIN should be a URL, like https://eu.infisical.com: {domain}"
            )
        written = written_in_dotenv(settings.get("SECRETS_ROOT"), SIGN_IN_VARS)
        if written:
            problems.append(
                f"{', '.join(written)} written in .env: delete it there and set it in the "
                "calling environment (your shell, the service unit, a CI secret)"
            )
        if not self._which("infisical"):
            problems.append(
                "the infisical CLI isn't on PATH (https://infisical.com/docs/cli/overview)"
            )
        bad = [e.key for e in keys if not _POSIX_NAME.match(e.key)]
        if bad:
            problems.append(f"not usable as variable names: {', '.join(bad)}")
        reserved = [e.key for e in keys if _reserved(e.key)]
        if reserved:
            problems.append(f"infisical run never injects these names: {', '.join(reserved)}")
        return problems

    # --- interface version 1 ---------------------------------------------------------

    def references(self, keys, settings):
        project = settings.get("INFISICAL_PROJECT_ID") or "<INFISICAL_PROJECT_ID>"
        folder = (settings.get("INFISICAL_PATH") or "/").rstrip("/")
        return {e.key: f"infisical://{project}/{env_slug(settings)}{folder}/{e.key}" for e in keys}

    def check(self, keys, settings):
        problems = self._preflight(keys, settings)
        if problems:
            return problems
        found = self._secrets(settings)
        if found is None:
            if self.environ.get(TOKEN_VAR):
                why = "is INFISICAL_TOKEN valid, and can its identity read that environment?"
            else:
                why = (
                    "sign in with `infisical login` on a laptop, or set INFISICAL_TOKEN "
                    "(a machine identity's access token) in the calling environment on a server"
                )
            return [f"infisical couldn't list {self._label(settings)}: {why}"]
        missing = [e.key for e in keys if not e.optional and e.key not in found]
        if missing:
            return [f"not in Infisical {self._label(settings)}: {', '.join(missing)}"]
        return []

    def launch(self, keys, settings, command):
        stop = self._stop(settings)
        if stop:
            raise SystemExit(f"secrets: {stop}")
        return {}, ["infisical", "run", *self._where(settings), "--silent", "--", *command]

    def resolve(self, refs, settings):
        """Values for *refs* (from references()), in memory only."""
        found = self._secrets(settings) or {}
        return {key: found[key] for key in refs if key in found}

    def list(self, settings):
        """Secret names in the folder; values are dropped here."""
        return [{"name": name} for name in sorted(self._secrets(settings) or {})]
