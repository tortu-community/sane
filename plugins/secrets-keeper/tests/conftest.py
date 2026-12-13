from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sane_secrets_kit import make_canary

FAKE_BIN = Path(__file__).parent / "fake-bin"
# A stand-in, shaped nothing like a real client configuration.
STANDIN_CONFIG = "standin-not-a-config"
UID = "StandInRecordUid000001"


@pytest.fixture
def app(tmp_path, monkeypatch):
    """An app root, a fake ksm on PATH and a stand-in KSM_CONFIG in the environment."""
    root = tmp_path / "app"
    root.mkdir()
    state = tmp_path / "fake-state"
    state.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    canary = make_canary()
    records = [
        {"uid": "uid-api", "title": "demo-dev-api-key", "fields": {"password": canary}},
        {
            "uid": "uid-db",
            "title": "demo-dev-database-password",
            "fields": {"password": canary + "-db"},
        },
        {"uid": UID, "title": "Shared SMTP [prod]", "fields": {"password": "x", "login": "mailer"}},
    ]
    (state / "records.json").write_text(json.dumps(records))
    monkeypatch.setenv("PATH", f"{FAKE_BIN}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("SANE_FAKE_STATE", str(state))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KSM_CONFIG", STANDIN_CONFIG)
    for var in ("KSM_TOKEN", "KSM_CONFIG_BASE64_1", "KSM_INI_DIR"):
        monkeypatch.delenv(var, raising=False)
    for var in ("SANE_FAKE_FAIL", "SANE_FAKE_BAD_JSON"):
        monkeypatch.delenv(var, raising=False)
    return {"root": root, "state": state, "canary": canary, "home": home, "records": records}


def calls(state: Path) -> list[dict]:
    path = state / "calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
