"""The keeper provider, against a stand-in ksm CLI (no real client config anywhere)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sane_secrets_keeper import (
    KeeperProvider,
    escape,
    ini_locations,
    split_record,
    written_in_dotenv,
)
from sane_secrets_kit import Key, assert_conformant

from .conftest import UID, calls

KEYS = [Key("API_KEY"), Key("DATABASE_PASSWORD"), Key("RESEND_API_KEY", optional=True)]


def settings(app, **extra):
    return {"SECRETS_ROOT": str(app["root"]), "SECRETS_APP": "demo", "APP_ENV": "dev", **extra}


def provider(app, **kw):
    kw.setdefault("cwd", app["home"])
    return KeeperProvider(**kw)


def test_conformant(app):
    records = assert_conformant(
        provider(app),
        keys=KEYS,
        settings=settings(app),
        canary=app["canary"],
        watch=[app["root"], app["home"]],
        ignore=[app["state"]],
        expect_values=False,
    )
    assert records["check"].spawned
    assert records["launch"].spawned  # lists records to see which optional keys exist


def test_launch_hands_over_references_and_wraps_the_command(app):
    env, command = provider(app).launch(keys=KEYS, settings=settings(app), command=["run", "it"])
    assert env == {
        "API_KEY": "keeper://demo-dev-api-key/field/password",
        "DATABASE_PASSWORD": "keeper://demo-dev-database-password/field/password",
    }
    assert command == ["ksm", "exec", "--", "run", "it"]


def test_launch_keeps_an_optional_key_whose_record_exists(app):
    keys = [Key("SMTP_USER", optional=True, hints=[f"keeper: {UID}/field/login"])]
    env, _ = provider(app).launch(keys=keys, settings=settings(app), command=["x"])
    assert env == {"SMTP_USER": f"keeper://{UID}/field/login"}


def test_launch_without_optional_keys_lists_nothing(app):
    provider(app).launch(keys=KEYS[:2], settings=settings(app), command=["x"])
    assert not calls(app["state"])


def test_launch_when_listing_fails_leaves_optional_keys_out(app, monkeypatch, capsys):
    monkeypatch.setenv("SANE_FAKE_FAIL", "1")
    env, _ = provider(app).launch(keys=KEYS, settings=settings(app), command=["x"])
    assert set(env) == {"API_KEY", "DATABASE_PASSWORD"}
    assert "optional keys left out" in capsys.readouterr().err


def test_ksm_exec_swaps_the_references(app):
    script = (
        "import hashlib, json, os, sys; "
        "print(json.dumps([hashlib.sha256(os.environ['API_KEY'].encode()).hexdigest(), sys.argv[1:]]))"
    )
    env, command = provider(app).launch(
        keys=KEYS, settings=settings(app), command=[sys.executable, "-c", script, "two words"]
    )
    done = subprocess.run(
        command, capture_output=True, text=True, check=True, env={**os.environ, **env}
    )
    digest, argv = json.loads(done.stdout)
    assert digest == hashlib.sha256(app["canary"].encode()).hexdigest()
    assert argv == ["two words"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"settings": {"SECRETS_APP": ""}}, "SECRETS_APP"),
        ({"which": lambda _: None}, "ksm CLI"),
    ],
)
def test_launch_refuses_to_start_without_what_it_needs(app, change, message):
    p = provider(app, which=change.get("which", lambda _: "/usr/bin/ksm"))
    with pytest.raises(SystemExit, match=message):
        p.launch(keys=KEYS, settings=settings(app, **change.get("settings", {})), command=["x"])


def test_hints_name_the_record_and_field(app):
    keys = [
        Key("A", hints=[f"keeper: {UID}/field/login"]),
        Key("B", hints=[f"keeper: {UID}"]),
        Key("C", hints=[f"keeper: keeper://{UID}/custom_field/code"]),
        Key("D", hints=["keeper: Shared SMTP \\[prod\\]/field/password"]),
    ]
    refs = provider(app).references(keys=keys, settings=settings(app))
    assert refs == {
        "A": f"keeper://{UID}/field/login",
        "B": f"keeper://{UID}/field/password",
        "C": f"keeper://{UID}/custom_field/code",
        "D": "keeper://Shared SMTP \\[prod\\]/field/password",
    }
    assert provider(app).check(keys=keys, settings=settings(app)) == []


def test_references_without_the_naming_settings(app):
    keys = [Key("API_KEY"), Key("B", hints=[f"keeper: {UID}"])]
    refs = provider(app).references(keys=keys, settings=settings(app, APP_ENV=""))
    assert refs == {"API_KEY": "", "B": f"keeper://{UID}/field/password"}
    # Only hinted keys: the naming settings aren't needed.
    assert provider(app).check(keys=keys[1:], settings=settings(app, APP_ENV="")) == []


def test_default_titles_are_escaped(app):
    refs = provider(app).references(
        keys=[Key("API_KEY")], settings=settings(app, SECRETS_APP="a/b")
    )
    assert refs == {"API_KEY": "keeper://a\\/b-dev-api-key/field/password"}


def test_check_ready(app):
    assert provider(app).check(keys=KEYS, settings=settings(app)) == []
    assert calls(app["state"])[-1] == {"argv": ["secret", "list", "--json"], "config": True}


def test_check_needs_the_naming_settings(app):
    problems = provider(app).check(keys=KEYS, settings=settings(app, SECRETS_APP="", APP_ENV=""))
    assert problems == [
        "SECRETS_PROVIDER=keeper needs SECRETS_APP in .env (records are named <SECRETS_APP>-<APP_ENV>-<key>)",
        "SECRETS_PROVIDER=keeper needs APP_ENV in .env (records are named <SECRETS_APP>-<APP_ENV>-<key>)",
    ]
    assert not calls(app["state"])


def test_check_flags_sign_in_written_in_dotenv(app):
    (app["root"] / ".env").write_text("KSM_CONFIG=standin-not-a-config\nKSM_TOKEN=standin\n")
    problems = provider(app).check(keys=KEYS, settings=settings(app))
    assert problems == [
        "KSM_CONFIG, KSM_TOKEN written in .env: delete it there and set it in the calling "
        "environment (your shell, the service unit, a CI secret)"
    ]


def test_check_needs_ksm(app):
    problems = provider(app, which=lambda _: None).check(keys=KEYS, settings=settings(app))
    assert len(problems) == 1
    assert problems[0].startswith("the ksm CLI isn't on PATH")


def test_check_flags_a_client_config_inside_the_app(app):
    (app["root"] / "keeper.ini").write_text("stand-in")
    problems = provider(app).check(keys=KEYS, settings=settings(app))
    assert len(problems) == 1
    assert "inside the app folder" in problems[0]


@pytest.mark.skipif(os.name != "posix", reason="file modes")
def test_check_flags_a_readable_client_config(app):
    ini = app["home"] / ".config" / "ksm" / "keeper.ini"
    ini.parent.mkdir(parents=True)
    ini.write_text("stand-in")
    ini.chmod(0o644)
    problems = provider(app).check(keys=KEYS, settings=settings(app))
    assert problems == [
        f"the Keeper client config {ini.resolve()} is readable by others: chmod 600"
    ]
    ini.chmod(0o600)
    assert provider(app).check(keys=KEYS, settings=settings(app)) == []


def test_check_flags_a_lone_one_time_token(app, monkeypatch):
    monkeypatch.delenv("KSM_CONFIG")
    monkeypatch.setenv("KSM_TOKEN", "standin")
    problems = provider(app).check(keys=KEYS, settings=settings(app))
    assert len(problems) == 1
    assert problems[0].startswith("KSM_TOKEN is a one-time token")


def test_a_one_time_token_beside_a_config_is_fine(app, monkeypatch):
    monkeypatch.setenv("KSM_TOKEN", "standin")
    assert provider(app).check(keys=KEYS, settings=settings(app)) == []


def test_check_when_ksm_cant_list(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_FAIL", "1")
    problems = provider(app).check(keys=KEYS, settings=settings(app))
    assert problems[0].startswith("ksm couldn't list records")


@pytest.mark.parametrize(
    "run",
    [
        lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout='{"not": "a list"}'),
        lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout="not json"),
        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("ksm", 60)),
        lambda *a, **kw: (_ for _ in ()).throw(OSError("gone")),
    ],
)
def test_odd_listings_read_as_failures(app, run):
    assert "couldn't list" in provider(app, run=run).check(keys=KEYS, settings=settings(app))[0]


def test_check_names_missing_records_for_required_keys_only(app):
    keys = [*KEYS, Key("SECRET_KEY"), Key("SENTRY_DSN", optional=True)]
    problems = provider(app).check(keys=keys, settings=settings(app))
    assert problems == ["no Keeper record shared with this client: demo-dev-secret-key"]


def test_check_flags_duplicate_titles(app):
    records = [*app["records"], {"uid": "uid-2", "title": "demo-dev-api-key", "fields": {}}]
    (app["state"] / "records.json").write_text(json.dumps(records))
    problems = provider(app).check(keys=KEYS, settings=settings(app))
    assert problems == [
        "more than one record titled demo-dev-api-key: rename one, or pin the key to a record "
        "UID with a # keeper: hint"
    ]


def test_check_reports_no_values(app):
    problems = provider(app).check(keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app))
    assert app["canary"] not in " ".join(problems)


def test_read_only():
    p = KeeperProvider()
    for member in ("store", "retire", "resolve", "list"):
        assert not hasattr(p, member)


def test_split_record_and_escape():
    assert split_record("abc/field/password") == ("abc", "field/password")
    assert split_record("a\\/b \\[x\\]/field/p") == ("a/b [x]", "field/p")
    assert split_record("trailing\\") == ("trailing\\", "")
    assert split_record("only") == ("only", "")
    assert escape("a/b [x] \\") == "a\\/b \\[x\\] \\\\"


def test_ini_locations(tmp_path):
    places = ini_locations({"HOME": "/h", "KSM_INI_DIR": "/k"}, tmp_path)
    assert places == [
        tmp_path / "keeper.ini",
        Path("/k/keeper.ini"),
        Path("/h/keeper.ini"),
        Path("/h/.config/ksm/keeper.ini"),
        Path("/h/.keeper/keeper.ini"),
        Path("/etc/ksm/keeper.ini"),
    ]


def test_written_in_dotenv(tmp_path):
    assert written_in_dotenv(None, {"A"}) == []
    assert written_in_dotenv(str(tmp_path), {"A"}) == []
    (tmp_path / ".env").write_text("# A=commented\nA=\nB=1\nnoequals\nA=v\nA=w\n")
    assert written_in_dotenv(str(tmp_path), {"A"}) == ["A"]


def test_defaults_read_the_real_environment():
    assert KeeperProvider().environ is os.environ
