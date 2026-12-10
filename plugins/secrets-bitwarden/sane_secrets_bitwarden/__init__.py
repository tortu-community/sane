"""Sane secrets provider ``bitwarden``: Bitwarden Secrets Manager, through bws.

The app's keys are secrets in one Secrets Manager project. Each secret's name
is the environment variable it becomes, so ``SECRET_KEY`` in ``.env.example``
is the secret named ``SECRET_KEY`` in the project. The command runs under
``bws run``, which fetches the project's secrets and starts the command with
them in its environment. No value is written to disk or put on a command line.

Sign-in is a machine account's access token in ``BWS_ACCESS_TOKEN``, taken
from the calling environment only (a shell, a service unit, a CI secret),
never from ``.env``.

Settings, in ``.env`` or the environment:

    BWS_PROJECT_ID   the project to read (required)
    BWS_SERVER_URL   a self-hosted or EU server (optional; bws reads it itself)

A template hint ``# bws: <secret id>`` pins a key to one secret; ``check()``
then makes sure that secret's name matches the key, because ``bws run`` names
variables by the secret's name.

Writes are not supported: ``bws secret create`` and ``bws secret edit`` take
the value only as a command-line argument (see README.md).

Standard library only, so the runner can load it under any python3.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

__version__ = "0.1.0"

TOKEN_VAR = "BWS_ACCESS_TOKEN"  # noqa: S105 (a variable name, not a token)
TIMEOUT = 60  # seconds for a listing; bws run itself has no limit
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
    return found


class BitwardenProvider:
    name = "bitwarden"
    api = 1
    # bws run hands values to the command in memory. bws keeps an encrypted
    # sign-in state file (~/.config/bws/state), never secret values.
    writes_to_disk = False
    settings_keys = ("BWS_PROJECT_ID", "BWS_SERVER_URL")

    def __init__(self, *, which=shutil.which, run=subprocess.run, environ=None, posix=None):
        self._which = which
        self._run = run
        self._environ = environ
        self._posix = os.name == "posix" if posix is None else posix

    # --- helpers ---------------------------------------------------------------------

    @property
    def environ(self):
        return os.environ if self._environ is None else self._environ

    def _env(self, settings) -> dict[str, str]:
        env = dict(self.environ)
        if settings.get("BWS_SERVER_URL"):
            env["BWS_SERVER_URL"] = settings["BWS_SERVER_URL"]
        return env

    def _secrets(self, settings) -> list[dict] | None:
        """Every secret in the project, values included, parsed in memory.

        ``bws secret list`` prints values with the names; there is no names-only
        listing. The output goes to a pipe, is parsed here, and only what the
        caller asks for leaves this method. None if bws fails.
        """
        project = settings.get("BWS_PROJECT_ID")
        if not project:
            return None
        try:
            done = self._run(
                ["bws", "secret", "list", project, "--output", "json"],
                capture_output=True,
                text=True,
                check=False,
                env=self._env(settings),
                timeout=TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode != 0:
            return None
        try:
            data = json.loads(done.stdout or "[]")
        except ValueError:
            return None
        if not isinstance(data, list):
            return None
        return [s for s in data if isinstance(s, dict)]

    def _ref(self, entry, project: str) -> str:
        secret_id = entry.hint("bws")
        if secret_id:
            return f"bws://{project}/id/{secret_id}"
        return f"bws://{project}/{entry.key}"

    def _stop(self, settings) -> str:
        """Why launch() can't start, or ""."""
        if not settings.get("BWS_PROJECT_ID"):
            return "SECRETS_PROVIDER=bitwarden needs BWS_PROJECT_ID in .env"
        if not self._which("bws"):
            return "SECRETS_PROVIDER=bitwarden needs the bws CLI on PATH"
        if not self.environ.get(TOKEN_VAR):
            return (
                "SECRETS_PROVIDER=bitwarden needs BWS_ACCESS_TOKEN in the calling "
                "environment (not in .env)"
            )
        return ""

    # --- interface version 1 ---------------------------------------------------------

    def references(self, keys, settings):
        project = settings.get("BWS_PROJECT_ID") or "<BWS_PROJECT_ID>"
        return {e.key: self._ref(e, project) for e in keys}

    def _preflight(self, keys, settings) -> list[str]:
        """Problems found without running bws."""
        problems = []
        if not settings.get("BWS_PROJECT_ID"):
            problems.append(
                "SECRETS_PROVIDER=bitwarden needs BWS_PROJECT_ID in .env "
                "(the Secrets Manager project to read)"
            )
        if written_in_dotenv(settings.get("SECRETS_ROOT"), {TOKEN_VAR}):
            problems.append(
                "BWS_ACCESS_TOKEN is written in .env: delete it there and set it in the "
                "calling environment (your shell, the service unit, a CI secret)"
            )
        elif not self.environ.get(TOKEN_VAR):
            problems.append(
                "BWS_ACCESS_TOKEN isn't set in the calling environment: export the "
                "machine account's access token before starting (never in .env)"
            )
        if not self._which("bws"):
            problems.append(
                "the bws CLI isn't on PATH (https://bitwarden.com/help/secrets-manager-cli/)"
            )
        bad = [e.key for e in keys if not _POSIX_NAME.match(e.key)]
        if bad:
            problems.append(f"not usable as variable names: {', '.join(bad)}")
        return problems

    def check(self, keys, settings):
        problems = self._preflight(keys, settings)
        if problems:
            return problems
        found = self._secrets(settings)
        if found is None:
            return [
                f"bws couldn't list project {settings['BWS_PROJECT_ID']}: is the access "
                "token valid, and can its machine account read that project?"
            ]
        counts: dict[str, int] = {}
        names_by_id: dict[str, str] = {}
        for secret in found:
            key = str(secret.get("key", ""))
            counts[key] = counts.get(key, 0) + 1
            names_by_id[str(secret.get("id", ""))] = key

        missing = []
        for e in keys:
            secret_id = e.hint("bws")
            if secret_id and secret_id in names_by_id:
                if names_by_id[secret_id] != e.key:
                    problems.append(
                        f"secret {secret_id} is named {names_by_id[secret_id]} in Bitwarden, "
                        f"so bws run sets {names_by_id[secret_id]}, not {e.key}: rename one"
                    )
            elif not e.optional and (secret_id or e.key not in counts):
                missing.append(f"{e.key} (secret {secret_id})" if secret_id else e.key)
        if missing:
            problems.append(f"not in the Bitwarden project: {', '.join(missing)}")
        dupes = sorted(k for k, n in counts.items() if n > 1)
        if dupes:
            problems.append(
                f"more than one secret named {', '.join(dupes)} in the project; "
                "bws run refuses duplicate names"
            )
        return problems

    def launch(self, keys, settings, command):
        stop = self._stop(settings)
        if stop:
            raise SystemExit(f"secrets: {stop}")
        # bws run joins its arguments with spaces and hands the line to `sh -c`
        # (powershell on Windows). Quoting each argument keeps them intact;
        # `exec` lets the app replace that shell, so signals reach it.
        if self._posix:
            tail = ["exec", *(shlex.quote(str(a)) for a in command)]
        else:
            tail = [str(a) for a in command]
        return {}, ["bws", "run", "--project-id", settings["BWS_PROJECT_ID"], "--", *tail]

    def resolve(self, refs, settings):
        """Values for *refs* (from references()), in memory only."""
        found = self._secrets(settings) or []
        by_key = {str(s.get("key", "")): s for s in found}
        by_id = {str(s.get("id", "")): s for s in found}
        values = {}
        for key, ref in refs.items():
            _, _, tail = str(ref).partition("://")
            parts = tail.split("/")
            pinned = len(parts) == 3 and parts[1] == "id"
            secret = by_id.get(parts[2]) if pinned else by_key.get(key)
            if secret is not None and isinstance(secret.get("value"), str):
                values[key] = secret["value"]
        return values

    def list(self, settings):
        """Secret names and when each last changed; values are dropped here."""
        return [
            {"name": str(s.get("key", "")), "updated": s.get("revisionDate")}
            for s in self._secrets(settings) or []
        ]
