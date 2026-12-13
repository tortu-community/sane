"""Sane secrets provider ``fnox``: one bridge to about 25 secrets managers.

fnox (https://fnox.jdx.dev, by jdx, MIT) reads ``fnox.toml``, which maps each
environment variable name to a backend (1Password, Bitwarden Secrets Manager,
Infisical, Vault, AWS, Google Cloud, Azure, Keeper, the OS keychain, age and
more) and runs a command with the values. fnox signs no one in: each backend
uses the login or machine token it already has.

When a command starts, the runner hands it to ``fnox exec``, asking only for
the keys ``.env.example`` lists. fnox fetches them and starts the command with
them in its environment, so no value passes through Sane, a command line or
the disk.

Sane runs fnox with two of its features off, because both keep values outside
the backend: its daemon (values held in a background process between
commands) is switched off with ``--no-daemon`` and ``FNOX_DAEMON=off``, and
its sync cache (an encrypted copy of values in ``fnox.local.toml``) has no
switch, so the config is loaded by explicit path (fnox then skips
``fnox.local.toml``) and a key that still carries a cache is refused.

Settings, in ``.env`` or the environment:

    FNOX_CONFIG   the fnox config, relative to the app root
                  (default: fnox.toml, .fnox.toml or .config/fnox.toml)
    FNOX_PROFILE  fnox profile(s) to use, comma-separated (fnox's own name)

Standard library only, so the runner can load it under any python3.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

__version__ = "0.1.0"

__all__ = ["FnoxProvider", "config_template"]

# Where fnox looks in a directory, in its own order.
CONFIG_NAMES = ("fnox.toml", ".fnox.toml", ".config/fnox.toml")
LOCAL_NAMES = ("fnox.local.toml", ".fnox.local.toml", ".config/fnox.local.toml")
# fnox's rule for secret names; also keeps a name from reading as a flag.
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Provider types whose `value` is a reference to the item, not ciphertext.
REFERENCE_TYPES = frozenset(
    {
        "1password",
        "aws-ps",
        "aws-sm",
        "azure-ac",
        "azure-sm",
        "bitwarden",
        "bitwarden-sm",
        "doppler",
        "enpass",
        "foks",
        "gcp-sm",
        "gopass",
        "infisical",
        "keepass",
        "keeper-sm",
        "keychain",
        "kubernetes",
        "passage",
        "password-store",
        "passwordstate",
        "proton-pass",
        "vault",
    }
)
# Keeps fnox's per-user daemon out of every call Sane makes.
DAEMON_OFF = {"FNOX_DAEMON": "off"}
TRUE = ("1", "true", "yes", "on")
DOCS = "https://fnox.jdx.dev"


class ConfigError(Exception):
    """A config fnox couldn't use; the message names files, never values."""


def _table(data: dict, key: str) -> dict:
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def _read_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError:
        # The parser's message can quote the line, and a line may hold a value.
        raise ConfigError(f"{path} isn't valid TOML") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"can't read {path} ({exc.__class__.__name__})") from None


def _layers(path: Path, seen: set[Path]) -> list[tuple[Path, dict]]:
    """A config file's imports (underneath, in order), then the file itself."""
    seen.add(path.resolve())
    data = _read_toml(path)
    imports = data.get("import", [])
    out: list[tuple[Path, dict]] = []
    for item in [imports] if isinstance(imports, str) else imports:
        target = Path(str(item)).expanduser()
        if not target.is_absolute():
            target = path.parent / target
        if target.resolve() in seen:
            continue
        if not target.is_file():
            raise ConfigError(f"{path.name} imports {item}, which isn't there")
        out += _layers(target, seen)
    out.append((path, data))
    return out


def global_config(environ) -> Path:
    """fnox's global config.toml, which it loads under every project."""
    for var, tail in (("FNOX_CONFIG_DIR", ()), ("XDG_CONFIG_HOME", ("fnox",))):
        value = environ.get(var, "")
        if value and Path(value).is_absolute():
            return Path(value, *tail, "config.toml")
    home = Path(environ.get("HOME") or Path.home())
    if sys.platform == "win32":
        home = Path(environ.get("USERPROFILE") or home)
        return home / "AppData" / "Local" / "fnox" / "config.toml"
    return home / ".config" / "fnox" / "config.toml"


def profiles_of(settings) -> list[str]:
    """Named profiles from FNOX_PROFILE; `default` is the top level itself."""
    raw = settings.get("FNOX_PROFILE") or ""
    return [p.strip() for p in raw.split(",") if p.strip() and p.strip() != "default"]


@dataclass
class Config:
    """The parts of fnox's merged config that Sane needs, read without fnox."""

    path: Path
    profiles: list[str]
    secrets: dict[str, dict] = field(default_factory=dict)
    providers: dict[str, dict] = field(default_factory=dict)
    defined_profiles: set[str] = field(default_factory=set)
    default_provider: str = ""
    daemon_on: Path | None = None  # the file that turned the daemon on

    @classmethod
    def load(cls, path: Path, profiles: list[str], environ) -> Config:
        layers: list[tuple[Path, dict]] = []
        glob = global_config(environ)
        if glob.is_file():
            layers += _layers(glob, set())
        layers += _layers(path, set())

        secrets: dict[str, dict] = {}
        providers: dict[str, dict] = {}
        named: dict[str, dict] = {}
        default_provider = ""
        daemon_on: Path | None = None
        for source, data in layers:
            secrets.update(_table(data, "secrets"))
            for name, prov in _table(data, "providers").items():
                if isinstance(prov, dict) and prov.get("merge") and name in providers:
                    providers[name] = {**providers[name], **prov}
                else:
                    providers[name] = prov if isinstance(prov, dict) else {}
            if isinstance(data.get("default_provider"), str):
                default_provider = data["default_provider"]
            daemon = _table(data, "daemon")
            if "enabled" in daemon:
                daemon_on = source if daemon["enabled"] is True else None
            for name, prof in _table(data, "profiles").items():
                if not isinstance(prof, dict):
                    continue
                merged = named.setdefault(name, {})
                for key, value in prof.items():
                    if isinstance(value, dict) and isinstance(merged.get(key), dict):
                        merged[key] = {**merged[key], **value}
                    else:
                        merged[key] = value

        cfg = cls(path=path, profiles=profiles, daemon_on=daemon_on)
        cfg.defined_profiles = set(named)
        no_defaults = str(environ.get("FNOX_NO_DEFAULTS", "")).lower() in TRUE
        cfg.secrets = {} if (no_defaults and profiles) else dict(secrets)
        cfg.providers = dict(providers)
        cfg.default_provider = default_provider

        def apply(name: str, stack: tuple[str, ...]) -> None:
            prof = named.get(name)
            if prof is None or name in stack:
                return
            for parent in prof.get("inherits", []) or []:
                apply(str(parent), (*stack, name))
            cfg.providers.update(_table(prof, "providers"))
            cfg.secrets.update(_table(prof, "secrets"))
            if isinstance(prof.get("default_provider"), str):
                cfg.default_provider = prof["default_provider"]

        for name in profiles:
            apply(name, ())
        cfg.secrets = {k: v if isinstance(v, dict) else {} for k, v in cfg.secrets.items()}
        return cfg

    def provider_of(self, entry: dict) -> tuple[str, str]:
        """(provider name, provider type) a secret resolves with; "" if none."""
        name = entry.get("provider") or self.default_provider
        if not name and len(self.providers) == 1:
            # fnox uses the only provider when exactly one is configured.
            name = next(iter(self.providers))
        if not isinstance(name, str) or not name:
            return "", ""
        kind = self.providers.get(name, {}).get("type", "")
        return name, kind if isinstance(kind, str) else ""


@dataclass
class Findings:
    """What the config says about the keys Sane asked for. Names only."""

    missing: list[str] = field(default_factory=list)  # required, not in the config
    synced: list[str] = field(default_factory=list)  # a sync cache fnox would read
    as_file: list[str] = field(default_factory=list)  # fnox writes a temp file
    plain: list[str] = field(default_factory=list)  # the `plain` provider
    defaults: list[str] = field(default_factory=list)  # a literal fallback value
    no_provider: list[str] = field(default_factory=list)

    @property
    def refused(self) -> list[str]:
        return sorted({*self.synced, *self.as_file})


def _findings(cfg: Config, keys) -> Findings:
    f = Findings()
    for e in keys:
        entry = cfg.secrets.get(e.key)
        if entry is None:
            if not e.optional:
                f.missing.append(e.key)
            continue
        if entry.get("sync"):
            f.synced.append(e.key)
        if entry.get("as_file") is True:
            f.as_file.append(e.key)
        if "default" in entry:
            f.defaults.append(e.key)
        name, kind = cfg.provider_of(entry)
        if kind == "plain":
            f.plain.append(e.key)
        elif not name and "default" not in entry:
            f.no_provider.append(e.key)
    return f


def _toml_key(name: str) -> str:
    return name if NAME_RE.fullmatch(name) else json.dumps(name)


def config_template(keys, settings) -> str:
    """A starter fnox.toml listing each key, with no values, for a person to fill in.

    A key's ``# fnox: <provider>:<reference>`` hint in .env.example fills in
    its provider and reference. Required keys get ``if_missing = "error"`` so
    fnox (and ``fnox check``) fail loudly; optional ones ``"ignore"``.
    Writes nothing: the caller decides where the text goes.
    """
    app = " ".join(str(settings.get("SECRETS_APP") or "this app").split())
    lines = [
        f"# fnox config for {app}, started by Sane from .env.example.",
        "# It says where each secret lives and never holds a value.",
        f"# Providers: {DOCS}/providers/overview.html",
        "#",
        "# Sane runs fnox with its daemon off and won't run a key that has a",
        "# sync cache or as_file, so leave [daemon], sync and as_file out.",
        "root = true",
        "",
        "# Pick where the values live, for example 1Password:",
        '# default_provider = "op"',
        "#",
        "# [providers.op]",
        '# type = "1password"',
        '# vault = "<vault name>"',
        "",
        "[secrets]",
    ]
    for e in keys:
        provider, _, reference = e.hint("fnox").partition(":")
        fields = []
        if provider.strip() and reference.strip():
            fields += [
                f"provider = {json.dumps(provider.strip())}",
                f"value = {json.dumps(reference.strip())}",
            ]
        fields.append('if_missing = "ignore"' if e.optional else 'if_missing = "error"')
        line = f"{_toml_key(e.key)} = {{ {', '.join(fields)} }}"
        if len(fields) == 1:
            line += '  # add provider = "...", value = "<where it lives>"'
        lines.append(line)
    profiles = profiles_of(settings)
    if profiles:
        lines += [
            "",
            f"# FNOX_PROFILE={','.join(profiles)}: put that profile's entries in this",
            "# file, not in a separate fnox.<profile>.toml (Sane loads this file by path):",
            f"# [profiles.{_toml_key(profiles[0])}.secrets]",
        ]
    return "\n".join(lines) + "\n"


class FnoxProvider:
    name = "fnox"
    api = 1
    # The config holds references or ciphertext; values stay in the backend.
    # check() flags the two ways a config can still put plain text on disk.
    writes_to_disk = False
    settings_keys = ("FNOX_CONFIG", "FNOX_PROFILE")

    def __init__(self, *, which=shutil.which, run=subprocess.run, environ=None):
        self._which = which
        self._run = run
        self._environ = environ

    # --- helpers ---------------------------------------------------------------------

    @property
    def environ(self):
        return os.environ if self._environ is None else self._environ

    @staticmethod
    def config_template(keys, settings) -> str:
        return config_template(keys, settings)

    def root(self, settings) -> Path:
        return Path(settings.get("SECRETS_ROOT") or ".")

    def path(self, settings) -> Path:
        """The fnox config Sane hands to fnox, always as an absolute path."""
        root = self.root(settings)
        name = settings.get("FNOX_CONFIG")
        if name:
            path = Path(name).expanduser()
            return (path if path.is_absolute() else root / path).absolute()
        for candidate in CONFIG_NAMES:
            if (root / candidate).is_file():
                return (root / candidate).absolute()
        return (root / CONFIG_NAMES[0]).absolute()

    def load(self, settings) -> Config:
        return Config.load(self.path(settings), profiles_of(settings), self.environ)

    def _base(self, fnox: str, settings) -> list[str]:
        """fnox and its global flags: this config only, no daemon, the profile."""
        # An explicit path makes fnox skip the directory search and the
        # fnox.local.toml override, where its sync cache lives.
        args = [fnox, "--config", str(self.path(settings)), "--no-daemon"]
        profiles = profiles_of(settings)
        if profiles:
            args += ["--profile", ",".join(profiles)]
        return args

    def _call(self, args: list[str], settings, stdin: str | None = None):
        return self._run(
            args,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            env={**self.environ, **DAEMON_OFF},
            cwd=str(self.root(settings)),
        )

    # --- interface version 1 ---------------------------------------------------------

    def references(self, keys, settings):
        path = self.path(settings)
        cfg = None
        if path.is_file():
            try:
                cfg = self.load(settings)
            except ConfigError:
                cfg = None
        refs = {}
        for e in keys:
            refs[e.key] = f"{path}#{e.key}"
            entry = cfg.secrets.get(e.key) if cfg else None
            if entry:
                name, kind = cfg.provider_of(entry)
                value = entry.get("value")
                # Only a reference type's value is a pointer; anything else
                # (ciphertext, plain text, a plugin's own format) stays out.
                if kind in REFERENCE_TYPES and isinstance(value, str) and value:
                    refs[e.key] = f"{name}:{value}"
        return refs

    def check(self, keys, settings):
        if not self._which("fnox"):
            return [f"the fnox CLI isn't on PATH ({DOCS}/guide/installation.html)"]
        path = self.path(settings)
        if not path.is_file():
            return [
                f"no fnox config at {path}; start one from .env.example "
                "(sane_secrets_fnox.config_template) or with: fnox init"
            ]
        try:
            cfg = self.load(settings)
        except ConfigError as exc:
            return [str(exc)]

        problems = []
        if cfg.daemon_on:
            problems.append(
                f"{cfg.daemon_on} turns fnox's daemon on ([daemon] enabled = true); "
                "Sane runs fnox with it off, so remove it (it holds values in a "
                "background process between commands)"
            )
        f = _findings(cfg, keys)
        if f.synced:
            problems.append(
                f"fnox sync cache for {', '.join(f.synced)}: an encrypted copy of the "
                "values that fnox reads instead of the backend; Sane won't run these "
                "keys until their sync entries are removed"
            )
        problems += self._local_caches(cfg, keys)
        problems += self._profile_problems(cfg)
        if f.missing:
            where = path.name + (f" (profile {','.join(cfg.profiles)})" if cfg.profiles else "")
            problems.append(f"not in {where}: {', '.join(f.missing)}")
        if f.as_file:
            problems.append(
                f"as_file is on for {', '.join(f.as_file)}: fnox would write the value "
                "to a temporary file; Sane keeps values off disk, so remove as_file"
            )
        if f.plain:
            problems.append(
                f"{', '.join(f.plain)} use the plain provider: the value sits "
                f"unencrypted in {path.name}; move it to a real backend"
            )
        if f.defaults:
            problems.append(
                f"{', '.join(f.defaults)} have a default in the fnox config: a value "
                "in plain text; remove it and keep the value in a backend"
            )
        if f.no_provider:
            problems.append(
                f"no provider for {', '.join(f.no_provider)}: give each a provider "
                "and value, or set default_provider"
            )
        if not problems:
            fnox = self._which("fnox")
            done = self._call([*self._base(fnox, settings), "--non-interactive", "check"], settings)
            # Its output stays unread here: fnox says it prints no values, but
            # Sane doesn't rely on that.
            if done.returncode != 0:
                problems.append(
                    f"fnox check failed for {path.name}; run it yourself to see why: "
                    f"fnox --config {path} check"
                )
        return problems

    def _local_caches(self, cfg: Config, keys) -> list[str]:
        """Sync caches in fnox.local.toml next to the config: values on disk."""
        wanted = {e.key for e in keys}
        problems = []
        for name in LOCAL_NAMES:
            local = cfg.path.parent / name
            if not local.is_file():
                continue
            try:
                data = _read_toml(local)
            except ConfigError as exc:
                problems.append(str(exc))
                continue
            tables = [_table(data, "secrets")]
            tables += [
                _table(p, "secrets")
                for p in _table(data, "profiles").values()
                if isinstance(p, dict)
            ]
            cached = sorted(
                {
                    k
                    for t in tables
                    for k, v in t.items()
                    if k in wanted and isinstance(v, dict) and v.get("sync")
                }
            )
            if cached:
                problems.append(
                    f"{local} holds a fnox sync cache for {', '.join(cached)}: an encrypted "
                    "copy of the values on disk; Sane doesn't read it, so delete those "
                    "sync entries"
                )
        return problems

    def _profile_problems(self, cfg: Config) -> list[str]:
        problems = []
        for profile in cfg.profiles:
            files = [
                cfg.path.parent / f"{prefix}fnox.{profile}.toml" for prefix in ("", ".", ".config/")
            ]
            found = [p for p in files if p.is_file()]
            for p in found:
                problems.append(
                    f"Sane loads {cfg.path.name} by path, so fnox doesn't read "
                    f"{p.relative_to(cfg.path.parent)}; "
                    f"move its tables into [profiles.{profile}] in {cfg.path.name}"
                )
            if not found and profile not in cfg.defined_profiles:
                problems.append(
                    f"FNOX_PROFILE names {profile}, but there's no [profiles.{profile}] "
                    f"in {cfg.path.name}"
                )
        return problems

    def launch(self, keys, settings, command):
        fnox = self._which("fnox")
        if not fnox:
            raise SystemExit("secrets: SECRETS_PROVIDER=fnox needs the fnox CLI on PATH")
        path = self.path(settings)
        if not path.is_file():
            raise SystemExit(f"secrets: SECRETS_PROVIDER=fnox but there's no {path}")
        try:
            cfg = self.load(settings)
        except ConfigError as exc:
            raise SystemExit(f"secrets: {exc}") from None
        f = _findings(cfg, keys)
        if f.refused:
            raise SystemExit(
                f"secrets: fnox would keep a copy on disk for {', '.join(f.refused)} "
                "(sync cache or as_file); see scripts/with-secrets.sh --check"
            )
        if f.missing:
            print(f"secrets: not in {path.name}: {', '.join(f.missing)}", file=sys.stderr)
        selected = [e.key for e in keys if e.key in cfg.secrets]
        if not selected:
            # Nothing to fetch; without --only, fnox would fetch every secret.
            return {}, list(command)
        # --only: fnox fetches just these (and what they depend on) and passes
        # just these to the command.
        wrapped = [*self._base(fnox, settings), "exec", "--only", ",".join(selected), "--"]
        return dict(DAEMON_OFF), [*wrapped, *command]

    def resolve(self, refs, settings):
        """Values, one `fnox get` each; the value comes back on stdout only."""
        fnox = self._which("fnox")
        path = self.path(settings)
        if not fnox or not path.is_file():
            return {}
        try:
            cfg = self.load(settings)
        except ConfigError:
            return {}
        values = {}
        for key in refs:
            entry = cfg.secrets.get(key)
            if entry is None or not NAME_RE.fullmatch(key):
                continue
            if entry.get("sync") or entry.get("as_file") is True:
                continue  # a cached copy, or a temp-file path instead of a value
            done = self._call([*self._base(fnox, settings), "get", key], settings)
            value = done.stdout.removesuffix("\n") if done.returncode == 0 else ""
            if value:
                values[key] = value
        return values

    def list(self, settings):
        """Names in the merged config, read from the files; no values."""
        path = self.path(settings)
        if not path.is_file():
            return []
        try:
            cfg = self.load(settings)
        except ConfigError:
            return []
        updated = path.stat().st_mtime
        return [{"name": name, "updated": updated} for name in cfg.secrets]

    def store(self, name, value, settings):
        """Set one key through fnox; the value reaches it on stdin, never as an argument."""
        if not NAME_RE.fullmatch(name):
            raise ValueError(f"{name!r} isn't a name fnox accepts")
        if not value or value != value.strip():
            # fnox trims whitespace around a value read from stdin.
            raise ValueError(
                f"fnox would change the value of {name} (it trims spaces and newlines "
                "read from stdin); store it with fnox set --from-file instead"
            )
        fnox = self._which("fnox")
        if not fnox:
            raise RuntimeError("the fnox CLI isn't on PATH")
        path = self.path(settings)
        if not path.is_file():
            raise RuntimeError(f"no fnox config at {path}")
        try:
            cfg = self.load(settings)
        except ConfigError as exc:
            raise RuntimeError(str(exc)) from None
        provider, kind = cfg.provider_of(cfg.secrets.get(name, {}))
        if not kind or kind == "plain":
            # With no provider, fnox set stores the value in plain text.
            raise RuntimeError(
                f"no backend for {name} in {path.name}: give it a provider or set "
                "default_provider first, so fnox doesn't write it in plain text"
            )
        done = self._call([*self._base(fnox, settings), "set", name], settings, stdin=value)
        if done.returncode != 0:
            raise RuntimeError(f"fnox couldn't set {name} with provider {provider}")
