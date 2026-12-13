#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Live test of Sane's secrets providers against your own real accounts.

    uv run scripts/live-secrets-providers.py

For each provider (1Password, Google Secret Manager, Apple Keychain, Bitwarden
Secrets Manager, Infisical, Keeper) it:

  1. checks the CLI is installed and signed in (dry run: changes nothing);
  2. after "proceed?", creates ONE throwaway test secret with a random dummy
     value (never a real credential), in a test app with a random name;
  3. runs Sane's own runner (scripts/secrets/run.py, the code behind
     with-secrets.sh) and the plugin exactly as an app would: --check, launch
     a command that gets the value, a --check that must catch a missing key,
     and resolve / list / store / retire where the plugin has them;
  4. deletes the test secret and checks it's gone;
  5. saves the results as Markdown (and posts them as a GitHub comment if
     SANE_LIVE_POST is set), ready to paste into an issue.

No value is ever printed. Commands report only a SHA-256 of what they saw.
Providers with no CLI or no sign-in are skipped and named. Keeper is built and
passes the conformance kit but no maintainer has a Keeper Secrets Manager
account, so it runs only with SANE_LIVE_KEEPER=1. If you have one, please run
it and open an issue with the results.

Optional settings (environment variables):
  SANE_LIVE_ONLY               comma list, e.g. "google,keychain"
  SANE_LIVE_SHA                sane commit or branch to test (default: main)
  SANE_LIVE_POST               post the results as a comment, e.g. "owner/repo#12"
  SANE_LIVE_LOG_DIR            where results are saved (default ~/sane-live-tests)
  SANE_LIVE_OP_VAULT           1Password vault name (default "Sane Live Test";
                               made for the run and removed after, if missing)
  SANE_LIVE_GSM_PROJECT        Google Cloud project (default: gcloud's project)
  BWS_ACCESS_TOKEN             Bitwarden machine-account token, or instead
  SANE_LIVE_BWS_TOKEN_REF      an op:// reference to it (read with op)
  SANE_LIVE_BWS_PROJECT_ID     Bitwarden project (default: the only one listed)
  SANE_LIVE_INFISICAL_PROJECT_ID  Infisical project ID
  SANE_LIVE_KEEPER=1           also test Keeper (needs your own KSM account)
  SANE_LIVE_KSM_FOLDER         Keeper shared folder UID the KSM app can edit
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

VERSION = "1.1"
REPO_URL = "https://github.com/tortu-community/sane.git"
DEFAULT_REF = "main"
POST_TO = os.environ.get("SANE_LIVE_POST", "")  # "owner/repo#N", or "" to post nothing
LOG_DIR = Path(os.environ.get("SANE_LIVE_LOG_DIR") or Path.home() / "sane-live-tests").expanduser()
TIMEOUT = 180
# Said after a stop, for a run an agent is watching (it posts results for the agent).
AGENT = " Come back to the agent." if POST_TO else ""

# ---------------------------------------------------------------------- terminal

TTY = sys.stdout.isatty()


def c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if TTY else text


def bar(color: str, label: str, below: str = "") -> None:
    """A full-width colored status bar (SUCCESS, FAILURE ...)."""
    width = max(60, min(shutil.get_terminal_size((80, 20)).columns, 100))
    codes = {"green": "30;42", "red": "97;41", "blue": "97;44", "amber": "30;43", "purple": "97;45"}
    print()
    print(c(codes[color], " " * width))
    print(c(codes[color] + ";1", f" {label}".ljust(width)))
    print(c(codes[color], " " * width))
    if below:
        print(below)


def progress(done: int, total: int, label: str) -> None:
    width = 30
    filled = int(width * done / max(total, 1))
    line = f"[{'#' * filled}{'-' * (width - filled)}] {done}/{total} {label}"
    print(c("36", line))


def info(msg: str) -> None:
    print(f"  {msg}")


def stop(msg: str) -> None:
    print(c("31", f"\n  {msg}"))
    bar("red", "STOPPED: see the line above." + AGENT)
    sys.exit(1)


# ---------------------------------------------------------------------- shell


def sh(args, *, env=None, stdin=None, timeout=TIMEOUT, cwd=None):
    """Run a command, capture output, never raise on failure."""
    try:
        return subprocess.run(
            [str(a) for a in args],
            input=stdin,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            cwd=cwd,
            check=False,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(args, 127, "", f"{args[0]}: not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", f"{args[0]}: timed out")


def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


# ---------------------------------------------------------------------- results


@dataclass
class Result:
    provider: str
    status: str = "SKIP"  # PASS, FAIL, SKIP, ERROR
    reason: str = ""
    steps: list[tuple[str, bool, str]] = field(default_factory=list)


class Leak(Exception):
    pass


class Run:
    """One provider's live run: a temp app, a secret, the checks, the cleanup."""

    def __init__(self, ctx, provider):
        self.ctx = ctx
        self.p = provider
        tag = secrets.token_hex(3)
        self.app = f"sanelive{tag}"
        self.env_name = "dev"
        self.key = f"SANE_LIVE_TEST_{tag.upper()}"
        self.missing_key = f"SANE_LIVE_MISSING_{tag.upper()}"
        self.value = f"sane-live-dummy-{secrets.token_hex(16)}"
        self.value2 = f"sane-live-dummy-{secrets.token_hex(16)}"
        self.root = ctx.tmp / "apps" / provider.name
        self.result = Result(provider.label)
        self.created = False

    # -- the test app ------------------------------------------------------------

    def build_app(self, settings: dict[str, str], with_missing=False):
        root = self.root
        if not (root / "scripts" / "secrets").exists():
            shutil.copytree(
                self.ctx.sane / "core" / "scripts" / "secrets", root / "scripts" / "secrets"
            )
        lines = [
            f"SECRETS_PROVIDER={self.p.switch}",
            f"SECRETS_APP={self.app}",
            f"APP_ENV={self.env_name}",
        ]
        lines += [f"{k}={v}   # setting" for k, v in settings.items() if v]
        lines.append(f"{self.key}=")
        if with_missing:
            lines.append(f"{self.missing_key}=")
        (root / ".env.example").write_text("\n".join(lines) + "\n")
        (root / ".env").write_text("")
        if self.p.package:
            (root / "pyproject.toml").write_text(
                f'[project]\nname = "{self.app}"\nversion = "0.0.0"\n\n'
                f'[tool.sane.secrets]\n{self.p.switch} = "{self.ctx.versions[self.p.package]}"\n'
            )

    def install_plugin(self):
        if not self.p.package:
            return
        target = self.root / ".sane" / "secrets"
        done = sh(
            [
                "uv",
                "pip",
                "install",
                "--quiet",
                "--python",
                self.ctx.python,
                "--target",
                target,
                str(self.ctx.sane / "plugins" / self.p.plugin_dir),
            ]
        )
        if done.returncode != 0:
            raise RuntimeError(f"couldn't install the {self.p.package} plugin: {tail(done.stderr)}")
        extra = os.environ.get("SANE_LIVE_TEST_EXTRA_SITE")  # test hook: stand-in backends
        if extra:
            for f in Path(extra).glob("*.py"):
                shutil.copy(f, target / f.name)

    # -- calls -------------------------------------------------------------------

    def guard(self, *texts):
        for t in texts:
            if t and (self.value in t or self.value2 in t):
                raise Leak("a test value showed up in output")

    def runner_check(self):
        done = sh(
            [self.ctx.python, "-I", self.root / "scripts/secrets/run.py", self.root, "--check"],
            env=self.p.env(self.ctx),
        )
        self.guard(done.stdout, done.stderr)
        return done

    def runner_launch(self):
        code = "import hashlib,os,sys; print('SHA=' + hashlib.sha256(os.environ.get(sys.argv[1], '').encode()).hexdigest())"
        done = sh(
            [
                self.ctx.python,
                "-I",
                self.root / "scripts/secrets/run.py",
                self.root,
                "--",
                self.ctx.python,
                "-I",
                "-c",
                code,
                self.key,
            ],
            env=self.p.env(self.ctx),
        )
        self.guard(done.stdout, done.stderr)
        for line in done.stdout.splitlines():
            if line.startswith("SHA="):
                return line[4:], done
        return "", done

    def helper(self, op, extra_env=None):
        env = self.p.env(self.ctx)
        env.update(extra_env or {})
        done = sh([self.ctx.python, "-I", self.ctx.helper, self.root, op, self.key], env=env)
        self.guard(done.stdout, done.stderr)
        try:
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"ok": False, "why": tail(done.stderr) or "no output"}

    # -- steps -------------------------------------------------------------------

    def step(self, name, ok, why=""):
        self.result.steps.append((name, bool(ok), "" if ok else why))
        self.ctx.tick(f"{self.p.label}: {name} {'ok' if ok else 'FAILED'}")
        if not ok:
            print(c("31", f"    {name}: {why}"))

    def run(self):
        p = self.p
        settings = p.settings(self.ctx, self)
        self.build_app(settings)
        self.install_plugin()

        # 1. create the throwaway secret
        if p.creates_via_store:
            out = self.helper("store", {"SANE_LIVE_VALUE": self.value})
            ok, why = out.get("ok"), out.get("why", "")
        else:
            ok, why = p.create(self.ctx, self, self.value)
        self.created = bool(ok)
        self.step("create test secret", ok, why)
        if not ok:
            return

        # 2. runner --check
        done = self.runner_check()
        self.step(
            "runner --check says ready",
            done.returncode == 0 and "secrets: ready" in done.stdout,
            tail(done.stderr or done.stdout),
        )

        # 3. launch: the command gets the value
        got, done = self.runner_launch()
        self.step(
            "launch hands the command the value",
            got == sha(self.value),
            "wrong value" if got else tail(done.stderr or done.stdout),
        )

        # 4. --check catches a missing key
        self.build_app(settings, with_missing=True)
        done = self.runner_check()
        self.step(
            "--check catches a missing key",
            done.returncode == 1
            and self.missing_key.lower().replace("_", "-")
            in (done.stderr + done.stdout).lower().replace("_", "-"),
            f"exit {done.returncode}: {tail(done.stderr or done.stdout)}",
        )
        self.build_app(settings)

        # 5. optional members
        if "resolve" in p.members:
            out = self.helper("resolve")
            self.step(
                "resolve() returns the value",
                out.get("sha") == sha(self.value),
                out.get("why", "wrong value"),
            )
        if "list" in p.members:
            out = self.helper("list", {"SANE_LIVE_VALUE": self.value})
            self.step(
                "list() names it, no values",
                out.get("found") and not out.get("leak"),
                out.get("why", "not listed"),
            )
        if "store" in p.members:
            out = self.helper("store", {"SANE_LIVE_VALUE": self.value2})
            got, done = self.runner_launch() if out.get("ok") else ("", None)
            self.step(
                "store() a new value, launch sees it",
                got == sha(self.value2),
                out.get("why", "") or "launch saw a different value",
            )
        if "retire" in p.members:
            out = self.helper("retire")
            got, _ = self.runner_launch()
            self.step(
                "retire() disables the old version only",
                out.get("ok") and out.get("disabled", 0) >= 1 and got == sha(self.value2),
                out.get("why", "")
                or f"disabled {out.get('disabled')}, launch ok={got == sha(self.value2)}",
            )

    def cleanup(self):
        if not self.created:
            return
        ok, why = self.p.delete(self.ctx, self)
        if ok:
            self.created = False
        self.step("delete test secret", ok, why)
        if ok:
            done = self.runner_check()
            self.step(
                "--check fails once it's gone",
                done.returncode == 1,
                "check still passes after delete (cached copy?)",
            )


def tail(text: str, n: int = 240) -> str:
    text = " ".join((text or "").split())
    return text[-n:]


# ---------------------------------------------------------------------- helper (runs under the app's python)

HELPER = r"""
import hashlib, json, os, sys
from pathlib import Path
root, op, key = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
sys.path.insert(0, str(root / "scripts" / "secrets"))
import run as runner
def out(**kw):
    print(json.dumps(kw)); sys.exit(0)
try:
    provider, settings, keys, _ = runner.plan(root, dict(os.environ))
    target = provider.impl
    entry = [e for e in keys if e.key == key]
    if op == "store":
        target.store(key, os.environ["SANE_LIVE_VALUE"], settings); out(ok=True)
    if op == "resolve":
        refs = target.references(entry, settings)
        vals = target.resolve(refs, settings)
        v = vals.get(key)
        out(ok=v is not None, sha=hashlib.sha256(v.encode()).hexdigest() if v is not None else "")
    if op == "list":
        items = target.list(settings)
        blob = json.dumps(items, default=str)
        name = target.secret_name(entry[0], settings) if hasattr(target, "secret_name") else key
        found = any(i.get("name") == name for i in items)
        leak = os.environ.get("SANE_LIVE_VALUE", "~~") in blob
        out(ok=True, found=found, leak=leak, count=len(items))
    if op == "retire":
        name = target.secret_name(entry[0], settings)
        d = target.retire(name, settings); out(ok=True, disabled=len(d))
    if op == "keychain_delete":
        import keyring
        service = f"sane/{settings['SECRETS_APP']}/{settings['APP_ENV']}"
        keyring.delete_password(service, key); out(ok=True)
    out(ok=False, why=f"unknown op {op}")
except SystemExit:
    raise
except BaseException as exc:
    out(ok=False, why=f"{exc.__class__.__name__}: {str(exc)[:200]}")
"""


# ---------------------------------------------------------------------- providers


class Provider:
    name = label = switch = ""
    package = plugin_dir = ""
    members: tuple[str, ...] = ()
    creates_via_store = False
    cli = ""

    def __init__(self):
        self.extra_env: dict[str, str] = {}
        self.ready_settings: dict[str, str] = {}
        self.plan_note = ""

    def env(self, ctx):
        env = dict(os.environ)
        env.update(self.extra_env)
        env.pop("SANE_SECRETS_PATH", None)
        return env

    def settings(self, ctx, run):
        return dict(self.ready_settings)

    def preflight(self, ctx) -> str:
        """'' when ready, else why it's skipped."""
        raise NotImplementedError

    def create(self, ctx, run, value):  # -> (ok, why)
        raise NotImplementedError

    def delete(self, ctx, run):
        raise NotImplementedError


class OnePassword(Provider):
    name, label, switch, cli = "1password", "1Password", "1password", "op"

    def preflight(self, ctx):
        if not shutil.which("op"):
            return "op CLI not installed (brew install 1password-cli)"
        if sh(["op", "whoami"]).returncode != 0 and sh(["op", "vault", "list"]).returncode != 0:
            return "op not signed in (turn on CLI integration in the 1Password app, or op signin)"
        self.vault_name = os.environ.get("SANE_LIVE_OP_VAULT", "Sane Live Test")
        got = sh(["op", "vault", "get", self.vault_name, "--format", "json"])
        self.make_vault = got.returncode != 0
        self.vault_id = "" if self.make_vault else json.loads(got.stdout)["id"]
        self.plan_note = (
            f"makes vault '{self.vault_name}' for the run and removes it after"
            if self.make_vault
            else f"uses vault '{self.vault_name}'"
        )
        return ""

    def settings(self, ctx, run):
        if self.make_vault and not self.vault_id:
            got = sh(["op", "vault", "create", self.vault_name, "--format", "json"])
            if got.returncode != 0:
                raise RuntimeError(f"couldn't make vault: {tail(got.stderr)}")
            self.vault_id = json.loads(got.stdout)["id"]
            self.made_vault = True
        return {"OP_VAULT": self.vault_id}

    def title(self, run):
        return f"{run.app}-{run.env_name}-{run.key.lower().replace('_', '-')}"

    def create(self, ctx, run, value):
        template = {
            "title": self.title(run),
            "category": "API_CREDENTIAL",
            "fields": [
                {"id": "credential", "type": "CONCEALED", "label": "credential", "value": value}
            ],
        }
        tpl = ctx.private / "op-item.json"
        tpl.write_text(json.dumps(template))
        tpl.chmod(0o600)
        done = sh(
            [
                "op",
                "item",
                "create",
                "--vault",
                self.vault_id,
                "--template",
                tpl,
                "--format",
                "json",
            ]
        )
        tpl.unlink()
        if done.returncode != 0:
            return False, tail(done.stderr)
        self.item_id = json.loads(done.stdout)["id"]
        return True, ""

    def delete(self, ctx, run):
        done = sh(["op", "item", "delete", self.item_id, "--vault", self.vault_id])
        ok = done.returncode == 0
        if ok and getattr(self, "made_vault", False):
            gone = sh(["op", "vault", "delete", self.vault_id])
            if gone.returncode != 0:
                return False, f"item deleted; vault not removed: {tail(gone.stderr)}"
        return ok, tail(done.stderr)


class Google(Provider):
    name, label, switch, cli = "google", "Google Secret Manager", "google", "gcloud"
    package, plugin_dir = "sane-secrets-google", "secrets-google"
    members = ("resolve", "list", "store", "retire")
    creates_via_store = True

    def preflight(self, ctx):
        if not shutil.which("gcloud"):
            return "gcloud not installed"
        acct = sh(["gcloud", "auth", "list", "--filter=status:ACTIVE", "--format=value(account)"])
        if acct.returncode != 0 or not acct.stdout.strip():
            return "gcloud not signed in (gcloud auth login)"
        project = (
            os.environ.get("SANE_LIVE_GSM_PROJECT")
            or sh(["gcloud", "config", "get-value", "project"]).stdout.strip()
        )
        if not project or project == "(unset)":
            return "no project: set SANE_LIVE_GSM_PROJECT"
        api = sh(
            [
                "gcloud",
                "services",
                "list",
                "--enabled",
                f"--project={project}",
                "--filter=config.name=secretmanager.googleapis.com",
                "--format=value(config.name)",
            ]
        )
        if "secretmanager.googleapis.com" not in api.stdout:
            return f"Secret Manager API is off in {project} (gcloud services enable secretmanager.googleapis.com --project={project})"
        self.ready_settings = {"GSM_PROJECT": project}
        self.extra_env = {"CLOUDSDK_CORE_DISABLE_PROMPTS": "1"}
        self.plan_note = f"project {project}"
        return ""

    def delete(self, ctx, run):
        name = f"{run.app}-{run.env_name}-{run.key.lower().replace('_', '-')}"
        done = sh(
            [
                "gcloud",
                "secrets",
                "delete",
                name,
                "--quiet",
                f"--project={self.ready_settings['GSM_PROJECT']}",
            ],
            env=self.env(ctx),
        )
        return done.returncode == 0, tail(done.stderr)


class Keychain(Provider):
    name, label, switch, cli = "keychain", "Apple Keychain", "keychain", ""
    package, plugin_dir = "sane-secrets-keychain", "secrets-keychain"
    members = ("resolve", "store")
    creates_via_store = True

    def preflight(self, ctx):
        if platform.system() != "Darwin" and not os.environ.get("SANE_LIVE_TEST_KEYCHAIN"):
            return "not a Mac"
        self.plan_note = (
            "login keychain, service sane/<test app>/dev (macOS may ask to allow python once)"
        )
        return ""

    def delete(self, ctx, run):
        out = run.helper("keychain_delete")
        return out.get("ok"), out.get("why", "")


class Bitwarden(Provider):
    name, label, switch, cli = "bitwarden", "Bitwarden Secrets Manager", "bitwarden", "bws"
    package, plugin_dir = "sane-secrets-bitwarden", "secrets-bitwarden"
    members = ("resolve", "list")

    def preflight(self, ctx):
        if not shutil.which("bws"):
            return "bws CLI not installed (no Bitwarden Secrets Manager set up)"
        token = os.environ.get("BWS_ACCESS_TOKEN", "")
        ref = os.environ.get("SANE_LIVE_BWS_TOKEN_REF", "")
        if not token and ref:
            got = sh(["op", "read", ref])
            token = got.stdout.strip() if got.returncode == 0 else ""
        if not token:
            return "no BWS_ACCESS_TOKEN (or SANE_LIVE_BWS_TOKEN_REF) set"
        self.extra_env = {"BWS_ACCESS_TOKEN": token}
        project = os.environ.get("SANE_LIVE_BWS_PROJECT_ID", "")
        if not project:
            got = sh(["bws", "project", "list", "--output", "json"], env=self.env(ctx))
            if got.returncode != 0:
                return "bws couldn't list projects with that token"
            projects = json.loads(got.stdout or "[]")
            if len(projects) != 1:
                return f"{len(projects)} projects visible: set SANE_LIVE_BWS_PROJECT_ID"
            project = projects[0]["id"]
        self.ready_settings = {"BWS_PROJECT_ID": project}
        self.plan_note = "one secret in the test project (bws takes the dummy value as an argument)"
        return ""

    def create(self, ctx, run, value):
        done = sh(
            [
                "bws",
                "secret",
                "create",
                run.key,
                value,
                self.ready_settings["BWS_PROJECT_ID"],
                "--output",
                "json",
            ],
            env=self.env(ctx),
        )
        if done.returncode != 0:
            return False, tail(done.stderr).replace(value, "<dummy>")
        self.secret_id = json.loads(done.stdout)["id"]
        return True, ""

    def delete(self, ctx, run):
        done = sh(["bws", "secret", "delete", self.secret_id], env=self.env(ctx))
        return done.returncode == 0, tail(done.stderr)


class Infisical(Provider):
    name, label, switch, cli = "infisical", "Infisical", "infisical", "infisical"
    package, plugin_dir = "sane-secrets-infisical", "secrets-infisical"
    members = ("resolve", "list")

    def where(self):
        args = [
            "--env=dev",
            f"--projectId={self.ready_settings['INFISICAL_PROJECT_ID']}",
            "--path=/",
        ]
        if os.environ.get("INFISICAL_DOMAIN"):
            args.append(f"--domain={os.environ['INFISICAL_DOMAIN']}")
        return args

    def preflight(self, ctx):
        if not shutil.which("infisical"):
            return "infisical CLI not installed (no Infisical account set up)"
        project = os.environ.get("SANE_LIVE_INFISICAL_PROJECT_ID", "")
        if not project:
            return "no SANE_LIVE_INFISICAL_PROJECT_ID set"
        self.ready_settings = {
            "INFISICAL_PROJECT_ID": project,
            "INFISICAL_ENV": "dev",
            "INFISICAL_PATH": "/",
        }
        got = sh(["infisical", "secrets", *self.where(), "--output", "json", "--silent"])
        if got.returncode != 0:
            return (
                f"infisical couldn't read the project (infisical login?): {tail(got.stderr, 120)}"
            )
        self.plan_note = (
            "one shared secret at / in env dev (CLI takes the dummy value as an argument)"
        )
        return ""

    def create(self, ctx, run, value):
        done = sh(
            [
                "infisical",
                "secrets",
                "set",
                f"{run.key}={value}",
                *self.where(),
                "--type=shared",
                "--silent",
            ]
        )
        return done.returncode == 0, tail(done.stderr).replace(value, "<dummy>")

    def delete(self, ctx, run):
        done = sh(
            ["infisical", "secrets", "delete", run.key, *self.where(), "--type=shared", "--silent"]
        )
        return done.returncode == 0, tail(done.stderr)


class Keeper(Provider):
    name, label, switch, cli = "keeper", "Keeper Secrets Manager", "keeper", "ksm"
    package, plugin_dir = "sane-secrets-keeper", "secrets-keeper"

    def preflight(self, ctx):
        if not os.environ.get("SANE_LIVE_KEEPER"):
            return (
                "built and passes the conformance kit, not live-tested (no maintainer has a "
                "Keeper account; set SANE_LIVE_KEEPER=1 to test with yours)"
            )
        if not shutil.which("ksm"):
            return "ksm CLI not installed (no Keeper Secrets Manager set up)"
        if sh(["ksm", "secret", "list", "--json"]).returncode != 0:
            return "ksm has no working client config (ksm profile init)"
        self.folder = os.environ.get("SANE_LIVE_KSM_FOLDER", "")
        if not self.folder:
            return "no SANE_LIVE_KSM_FOLDER (a shared folder UID the KSM app can edit)"
        self.plan_note = (
            "one login record in the test shared folder (ksm takes the dummy value as an argument)"
        )
        return ""

    def create(self, ctx, run, value):
        title = f"{run.app}-{run.env_name}-{run.key.lower().replace('_', '-')}"
        done = sh(
            [
                "ksm",
                "secret",
                "add",
                "field",
                "--sf",
                self.folder,
                "--rt",
                "login",
                "--title",
                title,
                f"password={value}",
            ]
        )
        if done.returncode != 0:
            return False, tail(done.stderr).replace(value, "<dummy>")
        lines = [ln.strip() for ln in done.stdout.splitlines() if ln.strip()]
        self.uid = lines[-1] if lines else ""
        return bool(self.uid), "no record UID printed"

    def delete(self, ctx, run):
        done = sh(["ksm", "secret", "delete", "-u", self.uid])
        return done.returncode == 0, tail(done.stderr)


PROVIDERS = [OnePassword, Google, Keychain, Bitwarden, Infisical, Keeper]

# ---------------------------------------------------------------------- the run


class Ctx:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sane-live-"))
        self.private = self.tmp / "private"
        self.private.mkdir(mode=0o700)
        self.sane = self.tmp / "sane"
        self.helper = self.tmp / "helper.py"
        self.helper.write_text(HELPER)
        self.python = ""
        self.versions: dict[str, str] = {}
        self.done = 0
        self.total = 1

    def tick(self, label):
        self.done += 1
        progress(self.done, self.total, label)


def pick_python(ctx) -> list[str]:
    """Use PATH's python3 (what with-secrets.sh runs) when it can run the runner."""
    notes = []
    py = shutil.which("python3")
    ver = (
        sh([py, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"]).stdout.strip()
        if py
        else ""
    )
    if ver and tuple(int(x) for x in ver.split(".")) >= (3, 11):
        ctx.python = py
        notes.append(
            f"python3 on PATH is {ver}: the runner runs under it, as with-secrets.sh would"
        )
    else:
        found = sh(["uv", "python", "find", ">=3.11"]).stdout.strip()
        if not found:
            stop("No Python 3.11+ found. Run: uv python install 3.12   then run this again.")
        ctx.python = found
        notes.append(
            c(
                "33",
                f"FINDING: python3 on PATH is {ver or 'missing'}; Sane's runner needs 3.11+ "
                "(it imports tomllib), so with-secrets.sh would fail on this Mac. "
                f"Testing with {found} instead.",
            )
        )
    return notes


def fetch_sane(ctx, ref: str) -> str:
    done = sh(
        ["git", "clone", "--quiet", "--filter=blob:none", "--no-checkout", REPO_URL, ctx.sane],
        timeout=300,
    )
    if done.returncode != 0:
        stop(f"Couldn't clone sane: {tail(done.stderr)}")
    done = sh(["git", "-C", ctx.sane, "checkout", "--quiet", ref], timeout=300)
    if done.returncode != 0:
        stop(f"Couldn't check out {ref}: {tail(done.stderr)}")
    import tomllib

    for d in (ctx.sane / "plugins").glob("secrets-*/pyproject.toml"):
        meta = tomllib.loads(d.read_text())["project"]
        ctx.versions[meta["name"]] = meta["version"]
    return sh(["git", "-C", ctx.sane, "rev-parse", "HEAD"]).stdout.strip()


def ask(prompt: str) -> bool:
    if os.environ.get("SANE_LIVE_TEST_YES"):  # test hook: answer yes without a terminal
        return True
    try:
        with open("/dev/tty") as tty:
            print(c("1", prompt), end=" ", flush=True)
            return tty.readline().strip().lower() in ("y", "yes")
    except OSError:
        return False


def report(ctx, results, sha_, notes) -> str:
    host = socket.gethostname().split(".")[0]
    lines = [
        f"## Live test: Sane secrets providers (v{VERSION})",
        "",
        f"* Mac: {host}",
        f"* sane commit: {sha_[:9]}",
        f"* When: {time.strftime('%Y-%m-%d %H:%M %Z')}",
    ]
    lines += [f"* {n}" for n in notes]
    lines += ["", "| Provider | Result | Detail |", "|---|---|---|"]
    for r in results:
        if r.status in ("SKIP", "ERROR"):
            detail = r.reason
        else:
            failed = [f"{s} ({w})" if w else s for s, ok, w in r.steps if not ok]
            detail = (
                ("all %d steps passed" % len(r.steps))
                if not failed
                else "failed: " + "; ".join(failed)
            )
        lines.append(f"| {r.provider} | {r.status} | {detail.replace('|', '/')} |")
    lines += ["", "<details><summary>Steps</summary>", ""]
    for r in results:
        if r.steps:
            lines.append(f"**{r.provider}**")
            lines += [
                f"* {'ok' if ok else 'FAILED'}: {s}" + (f" ({w})" if w else "")
                for s, ok, w in r.steps
            ]
            lines.append("")
    lines += [
        "</details>",
        "",
        "No secret values were printed; commands reported SHA-256 only. "
        "Test secrets held random dummy values and were deleted.",
    ]
    if os.environ.get("SANE_LIVE_SIGNATURE"):
        lines += ["", os.environ["SANE_LIVE_SIGNATURE"]]
    return "\n".join(lines)


def main() -> int:
    print(c("1", f"\nSane secrets providers: live test v{VERSION}\n"))
    for tool in ("git", "uv"):
        if not shutil.which(tool):
            stop(f"{tool} isn't installed.")
    gh_ok = bool(shutil.which("gh")) and sh(["gh", "auth", "status"]).returncode == 0
    ref = os.environ.get("SANE_LIVE_SHA", DEFAULT_REF)
    only = {s.strip() for s in os.environ.get("SANE_LIVE_ONLY", "").split(",") if s.strip()}

    ctx = Ctx()
    try:
        print(c("1", "DRY RUN (changes nothing)"))
        notes = pick_python(ctx)
        for n in notes:
            info(n)
        sha_ = fetch_sane(ctx, ref)
        info(f"sane {ref} ({sha_[:9]}) fetched into a temp folder")
        if POST_TO and not gh_ok:
            info(
                c(
                    "33",
                    f"gh isn't signed in: results will be saved locally but not posted to {POST_TO}",
                )
            )

        results, ready = [], []
        for cls in PROVIDERS:
            p = cls()
            if only and p.name not in only:
                continue
            try:
                why = p.preflight(ctx)
            except Exception as exc:  # noqa: BLE001
                why = f"preflight error: {exc.__class__.__name__}"
            r = Result(p.label, reason=why)
            results.append(r)
            if why:
                info(f"{c('33', 'SKIP ')} {p.label}: {why}")
            else:
                info(f"{c('32', 'READY')} {p.label}: {p.plan_note}")
                ready.append((p, r))

        if not ready:
            bar(
                "amber",
                "NOTHING TO TEST: no provider is installed and signed in",
                "  The SKIP lines above say what each one needs." + AGENT,
            )
            return 1

        print()
        info("For each READY provider, after you say yes, this will:")
        info("  make one test secret with a random dummy value, run Sane's runner and plugin")
        info(
            "  against it, delete it, and save the results"
            + (f" and post them to {POST_TO}." if POST_TO else ".")
        )
        if not ask("\nproceed? [y/N]"):
            bar("amber", "NOT RUN: you said no, nothing was changed")
            return 0

        ctx.total = sum(4 + len(p.members) + 2 for p, _ in ready)
        print()
        for p, r in ready:
            print(c("1", f"\n{p.label}"))
            run = Run(ctx, p)
            run.result = r
            try:
                run.run()
            except Leak:
                r.steps.append(
                    ("no value in output", False, "a test value showed up in output (redacted)")
                )
            except Exception as exc:  # noqa: BLE001
                r.status, r.reason = "ERROR", f"{exc.__class__.__name__}: {tail(str(exc), 200)}"
                print(c("31", f"    error: {r.reason}"))
            finally:
                try:
                    run.cleanup()
                except Exception as exc:  # noqa: BLE001
                    r.steps.append(("delete test secret", False, f"{exc.__class__.__name__}"))
                if run.created:
                    print(
                        c(
                            "31",
                            f"    LEFT BEHIND: test secret for {run.app} in {p.label}; delete it by hand"
                            + AGENT,
                        )
                    )
            if r.status != "ERROR":
                r.status = "PASS" if r.steps and all(ok for _, ok, _ in r.steps) else "FAIL"

        body = report(
            ctx, results, sha_, [n.replace("\033[33m", "").replace("\033[0m", "") for n in notes]
        )
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log = LOG_DIR / f"live-provider-tests-{time.strftime('%Y%m%d-%H%M%S')}.md"
        log.write_text(body)
        posted = ""
        if POST_TO and gh_ok:
            repo, _, number = POST_TO.partition("#")
            f = ctx.private / "comment.md"
            f.write_text(body)
            done = sh(
                [
                    "gh",
                    "api",
                    f"repos/{repo}/issues/{number}/comments",
                    "-F",
                    f"body=@{f}",
                    "--jq",
                    ".html_url",
                ]
            )
            posted = done.stdout.strip() if done.returncode == 0 else ""

        print(c("1", "\nResults"))
        for r in results:
            color = {"PASS": "32", "FAIL": "31", "ERROR": "31", "SKIP": "33"}[r.status]
            info(
                f"{c(color, r.status.ljust(5))} {r.provider}"
                + (f": {r.reason}" if r.reason else "")
            )
        info(f"saved: {log}")
        if posted:
            info(f"posted: {posted}")
        elif POST_TO:
            info(c("33", f"not posted to {POST_TO}." + AGENT))

        tested = [r for r in results if r.status != "SKIP"]
        if tested and all(r.status == "PASS" for r in tested):
            bar(
                "green",
                f"SUCCESS: {len(tested)} provider(s) passed, {len(results) - len(tested)} skipped",
                f"  Results: {posted or log}",
            )
            return 0
        bar("red", "FAILURE: some providers failed." + AGENT, f"  Results: {posted or log}")
        return 1
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        stop("The script hit an error of its own (above).")
        return 1
    finally:
        shutil.rmtree(ctx.tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
