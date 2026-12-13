"""Sane secrets provider ``keeper``: Keeper Secrets Manager, through ksm.

Every key becomes a Keeper notation reference in the environment, and the
command runs under ``ksm exec``, which swaps each ``keeper://`` value for the
secret before the command starts. No value is put on a command line or
written to disk by this provider.

Records follow the same naming standard as the 1password provider: the record
titled ``<SECRETS_APP>-<APP_ENV>-<key, lower case, dashes>``, field
``password``. So SECRET_KEY for an app called demo, in prod, is
``keeper://demo-prod-secret-key/field/password``. A template hint names a
record (by UID or title) and field instead:

    STRIPE_KEY=   # keeper: XXXXXXXXXXXXXXXXXXXXXX/field/password
    SMTP_USER=    # keeper: XXXXXXXXXXXXXXXXXXXXXX/field/login

A key marked ``# optional`` is only handed over when its record exists.

Sign-in is a Keeper Secrets Manager client configuration made once from a
one-time access token: on a laptop ``ksm profile init`` (kept in the OS
keyring or a keeper.ini), on a server ``KSM_CONFIG`` (the base64
configuration) in the calling environment, never in ``.env``.

Read only: ksm takes new values only as command-line arguments (README.md).

Standard library only, so the runner can load it under any python3.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

__version__ = "0.1.0"

DEFAULT_FIELD = "field/password"
TIMEOUT = 60  # seconds for a listing; ksm exec itself has no limit
# Sign-in material that must never sit in .env.
SIGN_IN_VARS = {"KSM_CONFIG", "KSM_TOKEN", "KSM_CONFIG_BASE64_1"}
INI = "keeper.ini"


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


def escape(title: str) -> str:
    """Escape the characters Keeper notation reserves in a record title."""
    for ch in "\\/[]":
        title = title.replace(ch, "\\" + ch)
    return title


def split_record(notation: str) -> tuple[str, str]:
    """(record UID or title, unescaped; the rest) of ``<record>/<selector>``."""
    record, i = [], 0
    while i < len(notation):
        ch = notation[i]
        if ch == "\\" and i + 1 < len(notation):
            record.append(notation[i + 1])
            i += 2
            continue
        if ch == "/":
            return "".join(record), notation[i + 1 :]
        record.append(ch)
        i += 1
    return "".join(record), ""


def ini_locations(environ, cwd: Path) -> list[Path]:
    """Where ksm looks for keeper.ini, in its order."""
    home = Path(environ.get("HOME") or Path.home())
    places = [cwd / INI]
    if environ.get("KSM_INI_DIR"):
        places.append(Path(environ["KSM_INI_DIR"]) / INI)
    places += [home / INI, home / ".config" / "ksm" / INI, home / ".keeper" / INI]
    places.append(Path("/etc/ksm") / INI)
    return places


class KeeperProvider:
    name = "keeper"
    api = 1
    # ksm exec swaps references for values in memory. Its client config
    # (keyring or keeper.ini) holds the client's key, never secret values.
    writes_to_disk = False
    settings_keys = ()

    def __init__(self, *, which=shutil.which, run=subprocess.run, environ=None, cwd=None):
        self._which = which
        self._run = run
        self._environ = environ
        self._cwd = cwd

    # --- helpers ---------------------------------------------------------------------

    @property
    def environ(self):
        return os.environ if self._environ is None else self._environ

    def notation(self, entry, settings) -> tuple[str, str]:
        """(record UID or title, keeper:// reference) for one key."""
        hint = entry.hint("keeper").removeprefix("keeper://")
        if hint:
            record, selector = split_record(hint)
            body = hint if selector else f"{hint}/{DEFAULT_FIELD}"
            return record, f"keeper://{body}"
        suffix = entry.key.lower().replace("_", "-")
        record = f"{settings['SECRETS_APP']}-{settings['APP_ENV']}-{suffix}"
        return record, f"keeper://{escape(record)}/{DEFAULT_FIELD}"

    def _unnamed(self, keys, settings) -> list[str]:
        """Settings missing for keys that rely on the naming standard."""
        if all(e.hint("keeper") for e in keys):
            return []
        return [need for need in ("SECRETS_APP", "APP_ENV") if not settings.get(need)]

    def _records(self) -> list[dict] | None:
        """Every record shared with this client: UID, type and title, no values.

        ``ksm secret list`` prints no field values unless asked (``-q -v``).
        None if ksm fails.
        """
        try:
            done = self._run(
                ["ksm", "secret", "list", "--json"],
                capture_output=True,
                text=True,
                check=False,
                env=dict(self.environ),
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
        return [r for r in data if isinstance(r, dict)]

    @staticmethod
    def _index(records: list[dict]) -> tuple[set[str], dict[str, int]]:
        uids = {str(r.get("uid") or r.get("record_uid") or "") for r in records}
        titles: dict[str, int] = {}
        for r in records:
            title = str(r.get("title", ""))
            titles[title] = titles.get(title, 0) + 1
        return uids, titles

    def _config_problems(self, settings) -> list[str]:
        """Where the client config sits, without reading it."""
        env = self.environ
        root = Path(settings.get("SECRETS_ROOT") or ".").resolve()
        cwd = Path(self._cwd or Path.cwd())
        problems = []
        found = [p for p in [root / INI, *ini_locations(env, cwd)] if p.is_file()]
        for path in dict.fromkeys(p.resolve() for p in found):
            if path.is_relative_to(root):
                problems.append(
                    f"a Keeper client config {path} is inside the app folder; move it out "
                    "(it opens every record shared with that application)"
                )
            elif os.name == "posix" and path.stat().st_mode & 0o077:
                problems.append(f"the Keeper client config {path} is readable by others: chmod 600")
        has_config = env.get("KSM_CONFIG") or env.get("KSM_CONFIG_BASE64_1") or found
        if env.get("KSM_TOKEN") and not has_config:
            problems.append(
                "KSM_TOKEN is a one-time token, and ksm would save a new keeper.ini from it: "
                "run `ksm profile init` once on a laptop, or set KSM_CONFIG on a server"
            )
        return problems

    # --- interface version 1 ---------------------------------------------------------

    def references(self, keys, settings):
        if self._unnamed(keys, settings):
            return {e.key: self.notation(e, settings)[1] if e.hint("keeper") else "" for e in keys}
        return {e.key: self.notation(e, settings)[1] for e in keys}

    def check(self, keys, settings):
        problems = [
            f"SECRETS_PROVIDER=keeper needs {need} in .env (records are named "
            "<SECRETS_APP>-<APP_ENV>-<key>)"
            for need in self._unnamed(keys, settings)
        ]
        written = written_in_dotenv(settings.get("SECRETS_ROOT"), SIGN_IN_VARS)
        if written:
            problems.append(
                f"{', '.join(written)} written in .env: delete it there and set it in the "
                "calling environment (your shell, the service unit, a CI secret)"
            )
        if not self._which("ksm"):
            problems.append(
                "the ksm CLI isn't on PATH (pip install keeper-secrets-manager-cli, "
                "https://docs.keeper.io/keeperpam/secrets-manager/secrets-manager-command-line-interface)"
            )
        problems += self._config_problems(settings)
        if problems:
            return problems

        records = self._records()
        if records is None:
            return [
                "ksm couldn't list records: set KSM_CONFIG (the base64 client config) in the "
                "calling environment on a server, or run `ksm profile init` on a laptop"
            ]
        uids, titles = self._index(records)
        missing, ambiguous = [], []
        for e in keys:
            record, _ = self.notation(e, settings)
            if record in uids:
                continue
            if titles.get(record, 0) > 1:
                ambiguous.append(record)
            elif record not in titles and not e.optional:
                missing.append(record)
        if missing:
            problems.append(f"no Keeper record shared with this client: {', '.join(missing)}")
        if ambiguous:
            problems.append(
                f"more than one record titled {', '.join(ambiguous)}: rename one, or pin the "
                "key to a record UID with a # keeper: hint"
            )
        return problems

    def launch(self, keys, settings, command):
        for need in self._unnamed(keys, settings):
            raise SystemExit(f"secrets: SECRETS_PROVIDER=keeper needs {need} in .env")
        if not self._which("ksm"):
            raise SystemExit("secrets: SECRETS_PROVIDER=keeper needs the ksm CLI on PATH")
        refs = {e.key: self.notation(e, settings) for e in keys}
        optional = [e for e in keys if e.optional]
        if optional:
            records = self._records()
            if records is None:
                print(
                    "secrets: couldn't list Keeper records; optional keys left out", file=sys.stderr
                )
                uids, titles = set(), {}
            else:
                uids, titles = self._index(records)
            for e in optional:
                record = refs[e.key][0]
                if record not in uids and record not in titles:
                    del refs[e.key]
        env = {key: ref for key, (_, ref) in refs.items()}
        return env, ["ksm", "exec", "--", *command]
