from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sane_secrets_kit import make_canary

FAKE_BIN = Path(__file__).parent / "fake-bin"

# References only: what a real fnox.toml for 1Password holds. No values.
CONFIG = """root = true
default_provider = "op"

[providers.op]
type = "1password"
vault = "Engineering"

[secrets]
API_KEY = { value = "app/api-key", if_missing = "error" }
DATABASE_PASSWORD = { provider = "op", value = "app/db-password" }
OTHER = { value = "app/other" }

[profiles.production.secrets]
API_KEY = { value = "prod/api-key" }
"""


@pytest.fixture
def app(tmp_path, monkeypatch):
    """An app root with a fnox.toml, a fake fnox on PATH and an empty HOME."""
    root = tmp_path / "app"
    root.mkdir()
    (root / "fnox.toml").write_text(CONFIG)
    state = tmp_path / "fake-state"
    state.mkdir()
    canary = make_canary()
    (state / "values.json").write_text(
        json.dumps({"API_KEY": canary, "DATABASE_PASSWORD": canary + "-db", "OTHER": "x"})
    )
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PATH", f"{FAKE_BIN}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("SANE_FAKE_STATE", str(state))
    monkeypatch.setenv("HOME", str(home))
    for var in list(os.environ):
        if var.startswith("FNOX_") or var in ("XDG_CONFIG_HOME", "SANE_FAKE_FAIL"):
            monkeypatch.delenv(var, raising=False)
    return {"root": root, "state": state, "canary": canary, "home": home}


def calls(state: Path) -> list[dict]:
    path = state / "calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
