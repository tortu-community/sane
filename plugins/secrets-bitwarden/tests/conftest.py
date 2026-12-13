from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sane_secrets_kit import make_canary

FAKE_BIN = Path(__file__).parent / "fake-bin"
# A stand-in, shaped nothing like a real access token.
STANDIN_TOKEN = "standin-not-a-token"


@pytest.fixture
def app(tmp_path, monkeypatch):
    """An app root, a fake bws on PATH and a stand-in token in the environment."""
    root = tmp_path / "app"
    root.mkdir()
    state = tmp_path / "fake-state"
    state.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    canary = make_canary()
    (state / "values.json").write_text(
        json.dumps({"API_KEY": canary, "DATABASE_PASSWORD": canary + "-db", "EXTRA": "x"})
    )
    monkeypatch.setenv("PATH", f"{FAKE_BIN}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("SANE_FAKE_STATE", str(state))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("BWS_ACCESS_TOKEN", STANDIN_TOKEN)
    for var in ("BWS_SERVER_URL", "SANE_FAKE_FAIL", "SANE_FAKE_BAD_JSON"):
        monkeypatch.delenv(var, raising=False)
    return {"root": root, "state": state, "canary": canary, "home": home}


def calls(state: Path) -> list[dict]:
    path = state / "calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
