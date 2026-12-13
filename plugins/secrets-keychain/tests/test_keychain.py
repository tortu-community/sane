"""The keychain provider, against an in-memory keyring backend (never the real keychain)."""

from __future__ import annotations

import sys

import keyring
import pytest
from keyring.backends import chainer, fail, null
from keyring.errors import KeyringError

from sane_secrets_keychain import MISSING_KEYRING, KeychainProvider
from sane_secrets_kit import Key, assert_conformant

from .conftest import MemoryKeyring

KEYS = [
    Key("API_KEY"),
    Key("DATABASE_PASSWORD"),
    Key("AUTH_GOOGLE_ID", hints=["keychain: shared/google-oauth-id"]),
    Key("RESEND_API_KEY", optional=True),
]


def settings(app, **extra):
    return {"SECRETS_ROOT": str(app["root"]), "SECRETS_APP": "demo", "APP_ENV": "dev", **extra}


class BrokenKeyring(MemoryKeyring):
    def get_password(self, service, username):
        raise KeyringError("locked")

    def set_password(self, service, username, password):
        raise KeyringError("locked")


class EmptyChainer(chainer.ChainerBackend):
    backends = ()


class FileKeyring(MemoryKeyring):
    pass


FileKeyring.__module__ = "keyrings.alt.file"


def test_conformant_and_runs_nothing(app):
    records = assert_conformant(
        KeychainProvider(),
        keys=KEYS,
        settings=settings(app),
        canary=app["canary"],
        watch=[app["root"], app["home"]],
        store_name="API_KEY",
    )
    assert set(records) == {"references", "check", "launch", "resolve", "store"}
    assert not any(r.spawned for r in records.values())
    assert app["backend"].entries[("sane/demo/dev", "API_KEY")] == app["canary"]


def test_no_list_or_retire():
    assert not hasattr(KeychainProvider, "list")
    assert not hasattr(KeychainProvider, "retire")


def test_launch(app):
    env, command = KeychainProvider().launch(
        keys=KEYS, settings=settings(app), command=["run", "it"]
    )
    assert command == ["run", "it"]
    assert env == {
        "API_KEY": app["canary"],
        "DATABASE_PASSWORD": app["canary"] + "-db",
        "AUTH_GOOGLE_ID": app["canary"] + "-oauth",
    }


def test_launch_stops_on_a_missing_required_entry(app):
    with pytest.raises(SystemExit, match="not in the keychain: sane/demo/dev/SECRET_KEY"):
        KeychainProvider().launch(
            keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app), command=["x"]
        )


def test_a_hint_without_a_service_keeps_the_default_one(app):
    app["backend"].entries[("sane/demo/dev", "OTHER")] = "v"
    keys = [Key("API_KEY", hints=["keychain: OTHER"])]
    env, _ = KeychainProvider().launch(keys=keys, settings=settings(app), command=["x"])
    assert env == {"API_KEY": "v"}


def test_fully_hinted_keys_need_no_app_or_env(app):
    s = settings(app, SECRETS_APP="", APP_ENV="")
    env, _ = KeychainProvider().launch(keys=[KEYS[2]], settings=s, command=["x"])
    assert env == {"AUTH_GOOGLE_ID": app["canary"] + "-oauth"}


def test_check_ready(app):
    assert KeychainProvider().check(keys=KEYS, settings=settings(app)) == []


def test_check_needs_the_app_and_env(app):
    s = settings(app, APP_ENV="")
    assert KeychainProvider().check(keys=KEYS, settings=s) == [
        "SECRETS_PROVIDER=keychain needs APP_ENV in .env"
    ]
    with pytest.raises(SystemExit, match="needs APP_ENV"):
        KeychainProvider().launch(keys=KEYS, settings=s, command=["x"])
    assert set(KeychainProvider().references(keys=KEYS, settings=s).values()) == {""}


def test_check_names_missing_entries(app):
    keys = [*KEYS, Key("SECRET_KEY"), Key("X", hints=["keychain: shared/x"])]
    assert KeychainProvider().check(keys=keys, settings=settings(app)) == [
        "not in the keychain (service sane/demo/dev): SECRET_KEY",
        "not in the keychain (service shared): x",
    ]


@pytest.mark.parametrize("backend", [fail.Keyring(), null.Keyring(), EmptyChainer()])
def test_check_without_a_usable_backend(app, backend):
    keyring.set_keyring(backend)
    problems = KeychainProvider().check(keys=KEYS, settings=settings(app))
    assert len(problems) == 1
    assert "no usable OS keychain" in problems[0]
    assert "not a server" in problems[0]
    with pytest.raises(SystemExit, match="no usable OS keychain"):
        KeychainProvider().launch(keys=KEYS, settings=settings(app), command=["x"])


def test_check_flags_a_file_backend(app):
    keyring.set_keyring(FileKeyring())
    problems = KeychainProvider().check(keys=KEYS, settings=settings(app))
    assert problems == [
        "keyring is using keyrings.alt.file.FileKeyring, which keeps values in a file, "
        "not the OS keychain; uninstall keyrings.alt or set PYTHON_KEYRING_BACKEND"
    ]


def test_check_when_keyring_cant_pick_a_backend(app, monkeypatch):
    def broken():
        raise RuntimeError("bad config")

    monkeypatch.setattr(keyring, "get_keyring", broken)
    assert KeychainProvider().check(keys=KEYS, settings=settings(app)) == [
        "keyring couldn't pick a backend (RuntimeError)"
    ]


def test_a_locked_keychain(app):
    keyring.set_keyring(BrokenKeyring())
    problems = KeychainProvider().check(keys=KEYS, settings=settings(app))
    assert problems == ["couldn't read the keychain (KeyringError); is it unlocked?"]
    with pytest.raises(SystemExit, match=r"couldn't read the keychain \(KeyringError\)"):
        KeychainProvider().launch(keys=KEYS, settings=settings(app), command=["x"])
    with pytest.raises(RuntimeError, match=r"couldn't store API_KEY in the keychain"):
        KeychainProvider().store("API_KEY", "v", settings(app))


def test_without_keyring(app, monkeypatch):
    for name in [m for m in sys.modules if m == "keyring" or m.startswith("keyring.")]:
        monkeypatch.setitem(sys.modules, name, None)
    provider = KeychainProvider()
    assert provider.check(keys=KEYS, settings=settings(app)) == [MISSING_KEYRING]
    with pytest.raises(SystemExit, match="keyring library isn't installed"):
        provider.launch(keys=KEYS, settings=settings(app), command=["x"])
    with pytest.raises(RuntimeError, match="keyring library"):
        provider.resolve({"API_KEY": "keychain:sane/demo/dev/API_KEY"}, settings(app))
    with pytest.raises(RuntimeError, match="keyring library"):
        provider.store("API_KEY", "v", settings(app))
    # references() needs no keyring at all.
    assert provider.references(keys=KEYS[:1], settings=settings(app)) == {
        "API_KEY": "keychain:sane/demo/dev/API_KEY"
    }


def test_references_and_resolve(app):
    provider = KeychainProvider()
    refs = provider.references(keys=KEYS, settings=settings(app))
    assert refs["AUTH_GOOGLE_ID"] == "keychain:shared/google-oauth-id"
    values = provider.resolve({**refs, "OTHER": "op://elsewhere"}, settings(app))
    assert values == {
        "API_KEY": app["canary"],
        "DATABASE_PASSWORD": app["canary"] + "-db",
        "AUTH_GOOGLE_ID": app["canary"] + "-oauth",
    }


def test_store_replaces_in_place(app):
    provider = KeychainProvider()
    provider.store("API_KEY", "new", settings(app))
    provider.store("shared/google-oauth-id", "new-oauth", settings(app))
    assert app["backend"].entries[("sane/demo/dev", "API_KEY")] == "new"
    assert app["backend"].entries[("shared", "google-oauth-id")] == "new-oauth"


def test_store_needs_a_service(app):
    with pytest.raises(RuntimeError, match="SECRETS_APP and APP_ENV"):
        KeychainProvider().store("API_KEY", "v", settings(app, SECRETS_APP=""))
