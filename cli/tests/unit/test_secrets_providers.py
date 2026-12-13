"""The secrets runner's provider interface (version 1) and its plugin pin gate."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from sane_cli.scaffold.context import PIN_CONTEXT
from sane_cli.scaffold.render import render_tree

CONTEXT = {
    "app_name": "demo-app",
    "app_prefix": "demo",
    "production_hostname": "demo.example.com",
    "env_prefix": "DEMO",
    "dev_hostname": "demo.localhost",
    "sane_core_version": "1.0.0",
    "sane_cli_version": "1.0.0",
    "scaffolded_at": "2026-07-03T12:00:00+00:00",
    "sane_cli_spec": "git+https://github.com/tortu-community/sane@cli/v2.0.0#subdirectory=cli",
    **PIN_CONTEXT,
}

PLUGIN = """
class Provider:
    name = "{name}"
    api = {api}
    writes_to_disk = False
    settings_keys = ("FAKE_PLACE",)

    def references(self, keys, settings):
        return {{e.key: settings.get("FAKE_PLACE", "") + "/" + e.key for e in keys}}

    def check(self, keys, settings):
        return [] if settings.get("FAKE_PLACE") else ["FAKE_PLACE is empty"]

    def launch(self, keys, settings, command):
        assert settings["SECRETS_ROOT"]
        return {{e.key: "from-plugin" for e in keys}}, ["wrap", "--", *command]

    def store(self, name, value, settings):
        pass
"""


@pytest.fixture
def app(tmp_path) -> Path:
    dest = tmp_path / "demo-app"
    render_tree("app", dest, CONTEXT)
    return dest


@pytest.fixture
def run(app, monkeypatch):
    # The runner puts a plugin's folder on sys.path; keep that inside each test.
    monkeypatch.setattr(sys, "path", list(sys.path))
    path = app / "scripts" / "secrets" / "run.py"
    spec = importlib.util.spec_from_file_location(f"runner_{uuid.uuid4().hex}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def install(where: Path, name: str, version: str = "0.1.0", api: int = 1, dist: str = "") -> str:
    """A minimal installed distribution with a sane.secrets entry point."""
    module = f"fakeprov_{uuid.uuid4().hex[:8]}"
    dist = dist or f"sane-secrets-{name}"
    where.mkdir(parents=True, exist_ok=True)
    (where / f"{module}.py").write_text(PLUGIN.format(name=name, api=api))
    info = where / f"{dist.replace('-', '_')}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {dist}\nVersion: {version}\n")
    (info / "entry_points.txt").write_text(f"[sane.secrets]\n{name} = {module}:Provider\n")
    return module


def pin(app: Path, **pins: str) -> None:
    pyproject = app / "backend" / "pyproject.toml"
    lines = "".join(f'{k} = "{v}"\n' for k, v in pins.items())
    pyproject.write_text(pyproject.read_text() + f"\n[tool.sane.secrets]\n{lines}")


def use(app: Path, provider: str, extra: str = "") -> None:
    (app / ".env").write_text(f"SECRETS_PROVIDER={provider}\n{extra}")


def test_a_pinned_plugin_runs(app, run):
    install(app / ".sane" / "secrets", "fake")
    pin(app, fake="0.1.0")
    use(app, "fake", "FAKE_PLACE=vault\n")
    env, command = run.build(app, ["serve"], {})
    assert command == ["wrap", "--", "serve"]
    assert env["SECRET_KEY"] == "from-plugin"
    assert env["FAKE_PLACE"] == "vault"
    assert "SECRETS_ROOT" not in env
    provider, problems = run.check(app, {})
    assert problems == []
    assert provider.origin == "plugin sane-secrets-fake 0.1.0"
    assert provider.supports("store") and not provider.supports("resolve")


def test_the_provider_setting_is_not_a_secret(app, run):
    (app / ".env.example").write_text((app / ".env.example").read_text() + "FAKE_PLACE=\n")
    install(app / ".sane" / "secrets", "fake")
    pin(app, fake="0.1.0")
    use(app, "fake")
    provider, settings, keys, _ = run.plan(app, {"FAKE_PLACE": "from-env"})
    assert "FAKE_PLACE" not in [e.key for e in keys]
    assert settings["FAKE_PLACE"] == "from-env"
    assert run.check(app, {})[1] == ["FAKE_PLACE is empty"]


def test_installed_is_not_switched_on(app, run):
    install(app / ".sane" / "secrets", "fake")
    use(app, "fake")
    with pytest.raises(SystemExit, match="installed but not switched on"):
        run.build(app, ["serve"], {})


def test_pinned_but_missing(app, run):
    pin(app, fake="0.1.0")
    use(app, "fake")
    with pytest.raises(SystemExit, match="no plugin named fake is installed"):
        run.build(app, ["serve"], {})


def test_pinned_to_another_version(app, run):
    install(app / ".sane" / "secrets", "fake", version="0.2.0")
    pin(app, fake="0.1.0")
    use(app, "fake")
    with pytest.raises(SystemExit, match="installed is 0.2.0"):
        run.build(app, ["serve"], {})


def test_a_loose_pin_is_refused(app, run):
    pin(app, fake=">=0.1")
    use(app, "fake")
    with pytest.raises(SystemExit, match="pin an exact version"):
        run.build(app, ["serve"], {})


def test_a_newer_interface_is_refused(app, run):
    install(app / ".sane" / "secrets", "fake", api=2)
    pin(app, fake="0.1.0")
    use(app, "fake")
    with pytest.raises(SystemExit, match="interface 2"):
        run.build(app, ["serve"], {})


def test_search_path_order(app, run, tmp_path):
    extra = tmp_path / "elsewhere"
    install(extra, "fake")
    pin(app, fake="0.1.0")
    use(app, "fake", "FAKE_PLACE=v\n")
    paths = run.search_path(app, {"SANE_SECRETS_PATH": str(extra)})
    assert paths[0] == str(extra)
    assert paths[1] == str(app / ".sane" / "secrets")
    env, _ = run.build(app, ["serve"], {"SANE_SECRETS_PATH": str(extra)})
    assert env["SECRET_KEY"] == "from-plugin"


def test_a_venv_plugin_is_found(app, run):
    install(app / "backend" / ".venv" / "lib" / "python3.12" / "site-packages", "fake")
    pin(app, fake="0.1.0")
    use(app, "fake", "FAKE_PLACE=v\n")
    assert run.build(app, ["serve"], {})[1] == ["wrap", "--", "serve"]


def test_unknown_provider_lists_modules_and_pins(app, run):
    pin(app, other="1.0.0")
    use(app, "nope")
    with pytest.raises(SystemExit, match=r"known: 1password, env, other"):
        run.build(app, ["serve"], {})


def test_builtin_modules_have_the_interface(app, run):
    env_provider = run.load_provider("env", app, {})
    assert env_provider.writes_to_disk is True
    assert env_provider.origin == "module providers/env.py"
    keys = run.secrets(run.parse(app / ".env.example"))
    assert env_provider.check(keys, {})[0].startswith("empty in .env:")
    assert set(env_provider.references(keys, {}).values()) == {".env"}

    op = run.load_provider("1password", app, {})
    assert op.writes_to_disk is False and op.name == "1password"
    settings = {"SECRETS_APP": "demo", "APP_ENV": "prod", "OP_VAULT": "v1"}
    assert op.references(keys, settings)["SECRET_KEY"] == "op://v1/demo-prod-secret-key/credential"
    assert op.references(keys, {})["SECRET_KEY"] == ""
    assert op.check(keys, {})[0] == "SECRETS_PROVIDER=1password needs SECRETS_APP in .env"


def test_onepassword_check(app, run):
    op = run.load_provider("1password", app, {}).impl
    keys = run.secrets(run.parse(app / ".env.example"))
    settings = {"SECRETS_APP": "demo", "APP_ENV": "prod", "OP_VAULT": "v1"}
    assert op.check(keys, settings, which=lambda _: None) == ["the op CLI isn't on PATH"]

    def broken(_vault):
        raise subprocess.CalledProcessError(1, "op")

    assert "signed in" in op.check(keys, settings, list_items=broken, which=lambda _: "op")[0]
    have = {"demo-prod-secret-key"}
    problems = op.check(keys, settings, list_items=lambda _: have, which=lambda _: "op")
    assert problems == [
        "not in the vault: demo-prod-demo-secret-key, demo-prod-connections-master-key"
    ]


def test_a_legacy_prepare_only_module_still_works(app, run):
    (app / "scripts" / "secrets" / "providers" / "legacy.py").write_text(
        "def prepare(keys, settings, command):\n    return {'X': '1'}, command\n"
    )
    use(app, "legacy")
    env, command = run.build(app, ["serve"], {})
    assert env["X"] == "1" and command == ["serve"]
    provider = run.load_provider("legacy", app, {})
    assert provider.writes_to_disk is None and provider.check([], {}) == []
    assert not provider.supports("check")


def test_check_command_line(app):
    use(app, "env")
    script = app / "scripts" / "secrets" / "run.py"
    done = subprocess.run(
        [sys.executable, "-I", str(script), str(app), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    assert "secrets: provider env (module providers/env.py)" in done.stdout
    assert "plain text on disk: yes" in done.stdout
    assert "problem: empty in .env:" in done.stderr


def test_hint_reads_a_provider_prefix(run, tmp_path):
    (tmp_path / ".env.example").write_text("API_KEY=   # optional; bws: 1234-abcd\n")
    (entry,) = run.parse(tmp_path / ".env.example")
    assert entry.hint("bws") == "1234-abcd"
    assert entry.hint("gsm") == ""
