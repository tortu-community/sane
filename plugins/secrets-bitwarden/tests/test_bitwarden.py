"""The bitwarden provider, against a stand-in bws CLI (no real token anywhere)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import pytest

from sane_secrets_bitwarden import BitwardenProvider, written_in_dotenv
from sane_secrets_kit import Key, assert_conformant

from .conftest import calls

KEYS = [Key("API_KEY"), Key("DATABASE_PASSWORD"), Key("RESEND_API_KEY", optional=True)]
PROJECT = "project-standin"


def settings(app, **extra):
    return {
        "SECRETS_ROOT": str(app["root"]),
        "SECRETS_APP": "demo",
        "APP_ENV": "dev",
        "BWS_PROJECT_ID": PROJECT,
        **extra,
    }


def test_conformant(app):
    records = assert_conformant(
        BitwardenProvider(),
        keys=KEYS,
        settings=settings(app),
        canary=app["canary"],
        watch=[app["root"], app["home"]],
        ignore=[app["state"]],
    )
    assert records["check"].spawned
    assert not records["launch"].spawned
    assert "store" not in records


def test_launch_wraps_the_command_in_bws_run(app):
    env, command = BitwardenProvider(posix=True).launch(
        keys=KEYS, settings=settings(app), command=["uvicorn", "app:main", "--port", "8000"]
    )
    assert env == {}
    assert command == [
        "bws", "run", "--project-id", PROJECT, "--",
        "exec", "uvicorn", "app:main", "--port", "8000",
    ]  # fmt: skip


def test_launch_quotes_arguments_for_the_shell_bws_uses(app):
    awkward = ["it's", "two words", "$HOME", "a;b", ""]
    script = (
        "import hashlib, json, os, sys; "
        "print(json.dumps([hashlib.sha256(os.environ['API_KEY'].encode()).hexdigest(), sys.argv[1:]]))"
    )
    _, command = BitwardenProvider(posix=True).launch(
        keys=KEYS, settings=settings(app), command=[sys.executable, "-c", script, *awkward]
    )
    done = subprocess.run(command, capture_output=True, text=True, check=True)
    digest, argv = json.loads(done.stdout)
    assert digest == hashlib.sha256(app["canary"].encode()).hexdigest()
    assert argv == awkward
    assert app["canary"] not in " ".join(calls(app["state"])[-1]["argv"])


def test_launch_on_windows_leaves_arguments_alone(app):
    _, command = BitwardenProvider(posix=False).launch(
        keys=KEYS, settings=settings(app), command=["app.exe", "two words"]
    )
    assert command[-2:] == ["app.exe", "two words"]
    assert "exec" not in command


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"settings": {"BWS_PROJECT_ID": ""}}, "BWS_PROJECT_ID"),
        ({"which": lambda _: None}, "bws CLI"),
        ({"environ": {}}, "BWS_ACCESS_TOKEN"),
    ],
)
def test_launch_refuses_to_start_without_what_it_needs(app, change, message):
    provider = BitwardenProvider(
        which=change.get("which", lambda _: "/usr/bin/bws"), environ=change.get("environ")
    )
    with pytest.raises(SystemExit, match=message):
        provider.launch(
            keys=KEYS, settings=settings(app, **change.get("settings", {})), command=["x"]
        )


def test_check_ready(app):
    assert BitwardenProvider().check(keys=KEYS, settings=settings(app)) == []
    listed = calls(app["state"])[-1]
    assert listed["argv"] == ["secret", "list", PROJECT, "--output", "json"]
    assert listed["token"] is True


def test_check_passes_the_server_url(app):
    BitwardenProvider().check(
        keys=KEYS, settings=settings(app, BWS_SERVER_URL="https://vault.example")
    )
    assert calls(app["state"])[-1]["server"] == "https://vault.example"


def test_check_needs_a_project(app):
    problems = BitwardenProvider().check(keys=KEYS, settings=settings(app, BWS_PROJECT_ID=""))
    assert problems == [
        "SECRETS_PROVIDER=bitwarden needs BWS_PROJECT_ID in .env (the Secrets Manager project to read)"
    ]
    assert not calls(app["state"])


def test_check_needs_the_token_in_the_environment(app, monkeypatch):
    monkeypatch.delenv("BWS_ACCESS_TOKEN")
    problems = BitwardenProvider().check(keys=KEYS, settings=settings(app))
    assert len(problems) == 1
    assert "BWS_ACCESS_TOKEN isn't set in the calling environment" in problems[0]


def test_check_flags_a_token_written_in_dotenv(app):
    (app["root"] / ".env").write_text(
        "SECRETS_PROVIDER=bitwarden\nexport BWS_ACCESS_TOKEN='standin-not-a-token'  # oops\n"
    )
    problems = BitwardenProvider().check(keys=KEYS, settings=settings(app))
    assert len(problems) == 1
    assert "BWS_ACCESS_TOKEN is written in .env" in problems[0]
    assert "standin-not-a-token" not in problems[0]


def test_check_needs_bws(app):
    problems = BitwardenProvider(which=lambda _: None).check(keys=KEYS, settings=settings(app))
    assert problems == [
        "the bws CLI isn't on PATH (https://bitwarden.com/help/secrets-manager-cli/)"
    ]


def test_check_flags_keys_that_cant_be_variables(app):
    problems = BitwardenProvider().check(keys=[Key("my-key")], settings=settings(app))
    assert problems == ["not usable as variable names: my-key"]


def test_check_when_bws_cant_list(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_FAIL", "1")
    problems = BitwardenProvider().check(keys=KEYS, settings=settings(app))
    assert problems[0].startswith(f"bws couldn't list project {PROJECT}")


def test_check_names_missing_required_keys_only(app):
    keys = [*KEYS, Key("SECRET_KEY"), Key("SENTRY_DSN", optional=True)]
    problems = BitwardenProvider().check(keys=keys, settings=settings(app))
    assert problems == ["not in the Bitwarden project: SECRET_KEY"]


def test_check_reports_names_never_values(app):
    problems = BitwardenProvider().check(keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app))
    assert app["canary"] not in " ".join(problems)


def test_check_pinned_secret_id(app):
    keys = [
        Key("API_KEY", hints=["bws: id-API_KEY"]),
        Key("DATABASE_PASSWORD", hints=["bws: id-EXTRA"]),
        Key("SECRET_KEY", hints=["bws: id-gone"]),
        Key("SENTRY_DSN", optional=True, hints=["bws: id-gone-too"]),
    ]
    problems = BitwardenProvider().check(keys=keys, settings=settings(app))
    assert problems == [
        "secret id-EXTRA is named EXTRA in Bitwarden, so bws run sets EXTRA, not "
        "DATABASE_PASSWORD: rename one",
        "not in the Bitwarden project: SECRET_KEY (secret id-gone)",
    ]


def test_check_flags_duplicate_names(app):
    dupe = {"id": "id-dupe", "key": "API_KEY", "value": "x"}
    (app["state"] / "extra.json").write_text(json.dumps([dupe]))
    problems = BitwardenProvider().check(keys=KEYS, settings=settings(app))
    assert problems == [
        "more than one secret named API_KEY in the project; bws run refuses duplicate names"
    ]


def test_bad_output_reads_as_a_failure(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_BAD_JSON", "1")
    provider = BitwardenProvider()
    assert "couldn't list" in provider.check(keys=KEYS, settings=settings(app))[0]
    assert provider.list(settings(app)) == []


@pytest.mark.parametrize(
    "run",
    [
        lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout='{"not": "a list"}'),
        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("bws", 60)),
        lambda *a, **kw: (_ for _ in ()).throw(OSError("gone")),
    ],
)
def test_odd_listings_read_as_failures(app, run):
    provider = BitwardenProvider(run=run)
    assert "couldn't list" in provider.check(keys=KEYS, settings=settings(app))[0]
    assert provider.resolve({"API_KEY": "bws://p/API_KEY"}, settings(app)) == {}


def test_references(app):
    keys = [Key("API_KEY"), Key("DATABASE_PASSWORD", hints=["bws: id-EXTRA"])]
    provider = BitwardenProvider()
    assert provider.references(keys=keys, settings=settings(app)) == {
        "API_KEY": f"bws://{PROJECT}/API_KEY",
        "DATABASE_PASSWORD": f"bws://{PROJECT}/id/id-EXTRA",
    }
    unset = provider.references(keys=keys, settings=settings(app, BWS_PROJECT_ID=""))
    assert unset["API_KEY"] == "bws://<BWS_PROJECT_ID>/API_KEY"


def test_resolve_by_name_and_by_id(app):
    provider = BitwardenProvider()
    refs = {
        "API_KEY": f"bws://{PROJECT}/API_KEY",
        "DATABASE_PASSWORD": f"bws://{PROJECT}/id/id-EXTRA",
        "id": f"bws://{PROJECT}/id",
    }
    assert provider.resolve(refs, settings(app)) == {
        "API_KEY": app["canary"],
        "DATABASE_PASSWORD": "x",
    }
    assert provider.resolve(refs, settings(app, BWS_PROJECT_ID="")) == {}


def test_list_gives_names_and_dates_only(app):
    items = BitwardenProvider().list(settings(app))
    assert [i["name"] for i in items] == ["API_KEY", "DATABASE_PASSWORD", "EXTRA"]
    assert items[0]["updated"] == "2026-12-02T00:00:00Z"
    assert app["canary"] not in repr(items)


def test_no_store_or_retire():
    provider = BitwardenProvider()
    assert not hasattr(provider, "store")
    assert not hasattr(provider, "retire")


def test_written_in_dotenv(tmp_path):
    assert written_in_dotenv(None, {"A"}) == []
    assert written_in_dotenv(str(tmp_path), {"A"}) == []
    (tmp_path / ".env").write_text('# A=commented\nA=\nB=1\nA=""\nnoequals\nA=v\nA=w\n')
    assert written_in_dotenv(str(tmp_path), {"A"}) == ["A"]
