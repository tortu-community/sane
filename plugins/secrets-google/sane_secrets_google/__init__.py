"""Sane secrets provider ``google``: Google Cloud Secret Manager, through gcloud.

Each key in ``.env.example`` is one secret in Secret Manager. Its name follows
the naming standard, ``<SECRETS_APP>-<APP_ENV>-<key lower, dashes>``, so
SECRET_KEY for an app called demo, in prod, is ``demo-prod-secret-key``. A
template hint ``# gsm: <secret id>`` names a different secret. A key marked
``# optional`` is skipped when its secret can't be read.

When a command starts, the provider asks gcloud for the latest version of each
secret (``gcloud secrets versions access latest``), keeps the values in memory
and hands them to the command in its environment. No value touches the disk or
a command line; ``store()`` passes a new value to gcloud on stdin.

Settings, in ``.env`` or the environment:

    GSM_PROJECT   the Google Cloud project that holds the secrets. When empty,
                  gcloud's own project is used (CLOUDSDK_CORE_PROJECT, or
                  ``gcloud config set project``).

Sign-in is gcloud's own: ``gcloud auth login`` on a laptop; on a server, the
attached service account or workload identity.

Standard library only, so the runner can load it under any python3. Uses the
Google Cloud CLI (https://cloud.google.com/sdk, Apache-2.0); no client library.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

__version__ = "0.1.0"

HINT = "gsm"
# A key as .env.example spells it; anything else passed to store() or
# retire() is taken as a secret ID as is.
_KEY_RE = re.compile(r"[A-Z][A-Z0-9_]*")
# Secret Manager secret IDs: letters, digits, hyphen and underscore, up to 255.
_SECRET_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,255}")
INSTALL_URL = "https://cloud.google.com/sdk/docs/install"


def _secret_id(path: str) -> str:
    """The secret ID from a resource name (projects/<p>/secrets/<id>[/...])."""
    parts = path.split("/")
    if "secrets" in parts and parts.index("secrets") + 1 < len(parts):
        return parts[parts.index("secrets") + 1]
    return path


def _why(stderr: str) -> str:
    """A secret-free reason from gcloud's error text (which never holds a value)."""
    if "PERMISSION_DENIED" in stderr or "[403]" in stderr:
        return "permission denied"
    if "NOT_FOUND" in stderr or "[404]" in stderr:
        return "not found"
    return ""


class GoogleProvider:
    name = "google"
    api = 1
    # Values live in Secret Manager and reach the command only in memory.
    writes_to_disk = False
    settings_keys = ("GSM_PROJECT",)

    def __init__(self, *, which=shutil.which, run=subprocess.run, environ=None):
        self._which = which
        self._run = run
        self._environ = environ

    # --- helpers ---------------------------------------------------------------------

    @property
    def environ(self):
        return os.environ if self._environ is None else self._environ

    def secret_name(self, entry, settings) -> str:
        """The secret ID for one template key: its hint, else the naming standard."""
        hinted = entry.hint(HINT)
        if hinted:
            return hinted
        suffix = entry.key.lower().replace("_", "-")
        return f"{settings['SECRETS_APP']}-{settings['APP_ENV']}-{suffix}"

    def _for_name(self, name: str, settings) -> str:
        """store()/retire() take a key (API_KEY) or a secret ID as is."""
        if _KEY_RE.fullmatch(name) and not self._missing_settings(settings):
            return (
                f"{settings['SECRETS_APP']}-{settings['APP_ENV']}-{name.lower().replace('_', '-')}"
            )
        return name

    @staticmethod
    def _missing_settings(settings) -> list[str]:
        return [need for need in ("SECRETS_APP", "APP_ENV") if not settings.get(need)]

    def _missing_for(self, keys, settings) -> list[str]:
        """Settings the naming standard needs, if any key relies on it."""
        if all(e.hint(HINT) for e in keys):
            return []
        return self._missing_settings(settings)

    @staticmethod
    def project(settings) -> str:
        return settings.get("GSM_PROJECT", "")

    def _gcloud(self, args, settings, *, stdin: str | None = None):
        project = self.project(settings)
        env = dict(self.environ)
        # Never wait on a prompt: fail instead.
        env["CLOUDSDK_CORE_DISABLE_PROMPTS"] = "1"
        return self._run(
            ["gcloud", *args, *([f"--project={project}"] if project else [])],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
        )

    def _access(self, secret: str, settings):
        """(value, None) or (None, reason). The value stays in memory."""
        done = self._gcloud(
            ["secrets", "versions", "access", "latest", f"--secret={secret}"], settings
        )
        if done.returncode != 0:
            return None, _why(done.stderr or "")
        # gcloud prints the payload as UTF-8 with no terminator added.
        return done.stdout, None

    def _where(self, settings) -> str:
        project = self.project(settings)
        return f"Secret Manager ({project})" if project else "Secret Manager"

    # --- interface version 1 ---------------------------------------------------------

    def references(self, keys, settings):
        """Each key's secret version resource name. No gcloud, no values."""
        if self._missing_for(keys, settings):
            return {e.key: "" for e in keys}
        project = self.project(settings)
        prefix = f"projects/{project}/" if project else ""
        return {
            e.key: f"{prefix}secrets/{self.secret_name(e, settings)}/versions/latest" for e in keys
        }

    def check(self, keys, settings):
        """gcloud on PATH, signed in, a project, and every required secret readable."""
        problems = [
            f"SECRETS_PROVIDER=google needs {need} in .env"
            for need in self._missing_for(keys, settings)
        ]
        if problems:
            return problems
        if not self._which("gcloud"):
            return [f"the gcloud CLI isn't on PATH ({INSTALL_URL})"]

        problems = self._signin_problems(settings)
        return problems or self._read_problems(keys, settings)

    def _signin_problems(self, settings) -> list[str]:
        """An active account (or an access token file) and a project."""
        problems = []
        if not self.environ.get("CLOUDSDK_AUTH_ACCESS_TOKEN_FILE"):
            done = self._gcloud(
                ["auth", "list", "--filter=status:ACTIVE", "--format=value(account)"], settings
            )
            if done.returncode != 0 or not done.stdout.strip():
                problems.append(
                    "gcloud has no active account: run gcloud auth login on a laptop; "
                    "on a server, attach a service account or workload identity"
                )
        if not self.project(settings):
            done = self._gcloud(["config", "get-value", "project"], settings)
            if done.returncode != 0 or not done.stdout.strip():
                problems.append(
                    "no Google Cloud project: set GSM_PROJECT in .env "
                    "(or CLOUDSDK_CORE_PROJECT, or gcloud config set project)"
                )
        return problems

    def _read_problems(self, keys, settings) -> list[str]:
        """Every required secret readable.

        Reading is the only test that needs no more than the Secret Accessor
        role (listing needs Viewer). The values are dropped at once.
        """
        failed: dict[str, list[str]] = {}
        for e in keys:
            if e.optional:
                continue
            secret = self.secret_name(e, settings)
            _, why = self._access(secret, settings)
            if why is not None:
                failed.setdefault(why, []).append(secret)
        where = self._where(settings)
        problems = []
        for why, names in failed.items():
            if why == "not found":
                problems.append(f"not in {where}: {', '.join(names)}")
            elif why == "permission denied":
                problems.append(
                    f"can't read {', '.join(names)} in {where}: the account needs "
                    "roles/secretmanager.secretAccessor"
                )
            else:
                problems.append(f"couldn't read {', '.join(names)} from {where}")
        return problems

    def launch(self, keys, settings, command):
        for need in self._missing_for(keys, settings):
            raise SystemExit(f"secrets: SECRETS_PROVIDER=google needs {need} in .env")
        if not self._which("gcloud"):
            raise SystemExit("secrets: SECRETS_PROVIDER=google needs the gcloud CLI on PATH")
        env: dict[str, str] = {}
        failed: list[str] = []
        for e in keys:
            secret = self.secret_name(e, settings)
            value, why = self._access(secret, settings)
            if why is None:
                env[e.key] = value
            elif not e.optional:
                failed.append(f"{secret} ({why})" if why else secret)
        if failed:
            raise SystemExit(
                f"secrets: couldn't read from {self._where(settings)}: {', '.join(failed)} "
                "(scripts/with-secrets.sh --check)"
            )
        return env, list(command)

    def resolve(self, refs, settings):
        values = {}
        for key, ref in refs.items():
            if not ref:
                continue
            value, why = self._access(_secret_id(ref), settings)
            if why is None:
                values[key] = value
        return values

    def list(self, settings):
        """This app's secrets (<app>-<env>-*): names and creation times, never values."""
        done = self._gcloud(["secrets", "list", "--format=json"], settings)
        if done.returncode != 0:
            raise RuntimeError(f"gcloud couldn't list secrets in {self._where(settings)}")
        prefix = ""
        if not self._missing_settings(settings):
            prefix = f"{settings['SECRETS_APP']}-{settings['APP_ENV']}-"
        items = []
        for secret in json.loads(done.stdout or "[]"):
            name = _secret_id(secret.get("name", ""))
            if name.startswith(prefix):
                items.append({"name": name, "created": secret.get("createTime", "")})
        return items

    def store(self, name, value, settings):
        """Add a new version; the value reaches gcloud on stdin, never as an argument.

        Creates the secret first (automatic replication) when it doesn't exist.
        """
        secret = self._for_name(name, settings)
        if not _SECRET_ID_RE.fullmatch(secret):
            raise ValueError(f"{secret!r} isn't a valid Secret Manager secret ID")
        exists = (
            self._gcloud(
                ["secrets", "describe", secret, "--format=value(name)"], settings
            ).returncode
            == 0
        )
        if exists:
            args = ["secrets", "versions", "add", secret, "--data-file=-"]
        else:
            args = ["secrets", "create", secret, "--replication-policy=automatic", "--data-file=-"]
        done = self._gcloud(args, settings, stdin=value)
        if done.returncode != 0:
            raise RuntimeError(f"gcloud couldn't store {secret} in {self._where(settings)}")

    def retire(self, name, settings):
        """After cutover: disable every enabled version but the newest. Never deletes.

        Returns the version IDs it disabled. A disabled version can be turned
        back on with ``gcloud secrets versions enable``.
        """
        secret = self._for_name(name, settings)
        done = self._gcloud(["secrets", "versions", "list", secret, "--format=json"], settings)
        if done.returncode != 0:
            raise RuntimeError(f"gcloud couldn't list the versions of {secret}")
        enabled = sorted(
            (
                int(v["name"].rsplit("/", 1)[-1])
                for v in json.loads(done.stdout or "[]")
                if v.get("state") == "ENABLED"
            ),
            reverse=True,
        )
        disabled, failed = [], []
        for version in enabled[1:]:
            done = self._gcloud(
                ["secrets", "versions", "disable", str(version), f"--secret={secret}"], settings
            )
            (disabled if done.returncode == 0 else failed).append(str(version))
        if failed:
            raise RuntimeError(
                f"gcloud couldn't disable version(s) {', '.join(failed)} of {secret}"
            )
        return disabled
