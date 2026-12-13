"""Secrets setup (scaffold/secrets.py) and the scaffold's own secrets runner."""

from __future__ import annotations

import base64
import importlib.util
import sys
from pathlib import Path

import pytest

from sane_cli.scaffold import secrets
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


@pytest.fixture
def scaffolded(tmp_path) -> Path:
    dest = tmp_path / "demo-app"
    render_tree("app", dest, CONTEXT)
    return dest


def test_template_secrets_are_the_empty_keys(scaffolded):
    template = secrets.parse_template((scaffolded / ".env.example").read_text())
    assert [e.key for e in secrets.secret_keys(template)] == [
        "DEMO_SECRET_KEY",
        "SECRET_KEY",
        "CONNECTIONS_MASTER_KEY",
    ]
    by_key = {e.key: e for e in template}
    assert by_key["SANE_HUB_URL"].setting and by_key["SANE_HUB_URL"].optional
    assert by_key["DATABASE_URL"].setting
    assert by_key["OP_VAULT"].setting


def test_generate_keys_makes_hex_signing_keys_and_a_fernet_key(scaffolded):
    keys = secrets.generate_keys(scaffolded)
    assert set(keys) == {"DEMO_SECRET_KEY", "SECRET_KEY", "CONNECTIONS_MASTER_KEY"}
    assert len(keys["SECRET_KEY"]) == 64
    int(keys["SECRET_KEY"], 16)
    # A Fernet key: 32 random bytes, urlsafe base64 (sane-core checks this at startup).
    assert len(base64.urlsafe_b64decode(keys["CONNECTIONS_MASTER_KEY"])) == 32


def test_validate_provider_accepts_numbers_and_names():
    assert secrets.validate_provider("1") == "env"
    assert secrets.validate_provider("2") == "1password"
    assert secrets.validate_provider("1Password") == "1password"
    with pytest.raises(ValueError):
        secrets.validate_provider("vaultwarden")


def test_item_name_follows_the_standard():
    entry = secrets.TemplateKey("SECRET_KEY", "", False, False, "")
    assert secrets.item_name("demo", "prod", entry) == ("demo-prod-secret-key", "credential")
    hinted = secrets.TemplateKey("AUTH_GOOGLE_ID", "", False, False, "google-oauth/username")
    assert secrets.item_name("demo", "dev", hinted) == ("demo-dev-google-oauth", "username")


def test_render_env_keeps_comments_and_fills_values():
    text = "# comment\nSECRETS_PROVIDER=env\nSECRET_KEY=\nURL=x   # setting\n"
    out = secrets.render_env(text, {"SECRETS_PROVIDER": "1password", "SECRET_KEY": "abc"})
    assert out == "# comment\nSECRETS_PROVIDER=1password\nSECRET_KEY=abc\nURL=x   # setting\n"


def test_onepassword_setup_reports_missing_items(scaffolded, monkeypatch):
    monkeypatch.setattr("typer.confirm", lambda *args, **kwargs: True)
    monkeypatch.setattr("typer.prompt", lambda text, default=None, **kwargs: default or "")
    notices = secrets.setup(
        scaffolded,
        "1password",
        app="demo",
        interactive=True,
        op_vault="vault123",
        which=lambda name: "/usr/bin/op",
        list_items=lambda vault: {"demo-dev-secret-key"},
    )
    assert any("demo-dev-demo-secret-key" in n for n in notices)
    assert not any(n.startswith("Not in the vault yet: demo-dev-secret-key") for n in notices)
    env = (scaffolded / ".env").read_text()
    assert "SECRETS_PROVIDER=1password" in env
    assert "OP_VAULT=vault123" in env


# --- the scaffold's scripts/secrets/run.py -------------------------------------------


def _load_runner(scaffolded: Path):
    path = scaffolded / "scripts" / "secrets" / "run.py"
    spec = importlib.util.spec_from_file_location("scaffold_secrets_run", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up while defining
    spec.loader.exec_module(module)
    return module


def test_runner_only_treats_empty_keys_as_secrets(scaffolded):
    run = _load_runner(scaffolded)
    template = run.parse(scaffolded / ".env.example")
    assert [e.key for e in run.secrets(template)] == [
        "DEMO_SECRET_KEY",
        "SECRET_KEY",
        "CONNECTIONS_MASTER_KEY",
    ]


def test_runner_env_provider_uses_template_defaults(scaffolded):
    run = _load_runner(scaffolded)
    (scaffolded / ".env").write_text("SECRETS_PROVIDER=env\nSECRET_KEY=abc\n")
    env, command = run.build(scaffolded, ["echo", "hi"], {})
    assert command == ["echo", "hi"]
    assert env["SECRET_KEY"] == "abc"
    assert env["DATABASE_URL"] == "sqlite+aiosqlite:////data/demo.db"
    assert env["DEMO_DEV_HOSTNAME"] == "demo.localhost"
