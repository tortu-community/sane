from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sane_secrets_kit import make_canary

FAKE_BIN = Path(__file__).parent / "fake-bin"


@pytest.fixture
def app(tmp_path, monkeypatch):
    """An app root, a stand-in gcloud first on PATH and stand-in secrets."""
    root = tmp_path / "app"
    root.mkdir()
    state = tmp_path / "fake-state"
    state.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    canary = make_canary()
    secrets = {
        "demo-dev-api-key": {
            "created": "2026-12-01T00:00:00Z",
            "versions": [
                {"value": "old-" + canary, "state": "ENABLED"},
                {"value": canary, "state": "ENABLED"},
            ],
        },
        "demo-dev-database-password": {
            "created": "2026-12-02T00:00:00Z",
            "versions": [{"value": canary + "-db", "state": "ENABLED"}],
        },
        "shared-oauth-id": {
            "created": "2026-12-03T00:00:00Z",
            "versions": [{"value": canary + "-oauth", "state": "ENABLED"}],
        },
        "other-prod-api-key": {"created": "2026-12-04T00:00:00Z", "versions": []},
    }
    (state / "secrets.json").write_text(json.dumps(secrets))
    monkeypatch.setenv("PATH", f"{FAKE_BIN}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("SANE_FAKE_STATE", str(state))
    # Keep any real gcloud configuration out of reach.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(home / "gcloud"))
    for var in (
        "SANE_FAKE_FAIL",
        "SANE_FAKE_DENY",
        "SANE_FAKE_NO_ACCOUNT",
        "SANE_FAKE_NO_PROJECT",
        "SANE_FAKE_STUCK",
        "CLOUDSDK_CORE_PROJECT",
        "CLOUDSDK_AUTH_ACCESS_TOKEN_FILE",
    ):
        monkeypatch.delenv(var, raising=False)
    return {"root": root, "state": state, "canary": canary, "home": home}


def calls(state: Path) -> list[dict]:
    path = state / "calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def secrets(state: Path) -> dict:
    return json.loads((state / "secrets.json").read_text())
