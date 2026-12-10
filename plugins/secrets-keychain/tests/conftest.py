from __future__ import annotations

import keyring
import keyring.core
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from sane_secrets_kit import make_canary


class MemoryKeyring(KeyringBackend):
    """A keychain that lives in a dict for one test. Never the real one."""

    priority = 1

    def __init__(self):
        super().__init__()
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.entries.get((service, username))

    def set_password(self, service, username, password):
        self.entries[(service, username)] = password

    def delete_password(self, service, username):
        if self.entries.pop((service, username), None) is None:
            raise PasswordDeleteError(username)


@pytest.fixture
def app(tmp_path, monkeypatch):
    """An app root and an in-memory keychain installed with keyring.set_keyring."""
    root = tmp_path / "app"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("PYTHON_KEYRING_BACKEND", raising=False)
    # Put back whatever backend keyring had once the test is done.
    monkeypatch.setattr(keyring.core, "_keyring_backend", keyring.core._keyring_backend)
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    canary = make_canary()
    backend.entries.update(
        {
            ("sane/demo/dev", "API_KEY"): canary,
            ("sane/demo/dev", "DATABASE_PASSWORD"): canary + "-db",
            ("shared", "google-oauth-id"): canary + "-oauth",
        }
    )
    return {"root": root, "home": home, "canary": canary, "backend": backend}
