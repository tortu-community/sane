"""The infisical provider, against a stand-in infisical CLI (no real token anywhere)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import pytest

from sane_secrets_infisical import InfisicalProvider, env_slug, written_in_dotenv
from sane_secrets_kit import Key, assert_conformant

from .conftest import calls

KEYS = [Key("API_KEY"), Key("DATABASE_PASSWORD"), Key("RESEND_API_KEY", optional=True)]
PROJECT = "project-standin"
WHERE = ["--env=dev", f"--projectId={PROJECT}", "--path=/"]


def settings(app, **extra):
    return {
        "SECRETS_ROOT": str(app["root"]),
        "SECRETS_APP": "demo",
        "APP_ENV": "dev",
        "INFISICAL_PROJECT_ID": PROJECT,
        **extra,
    }


def test_conformant(app):
    records = assert_conformant(
        InfisicalProvider(),
        keys=KEYS,
        settings=settings(app),
        canary=app["canary"],
        watch=[app["root"], app["home"]],
        ignore=[app["state"]],
    )
    assert not records["launch"].spawned


def test_read_only():
    # Writes wait until `infisical secrets set --file` is checked against a real CLI.
    assert not hasattr(InfisicalProvider(), "store")


def test_launch_wraps_the_command_in_infisical_run(app):
    env, command = InfisicalProvider().launch(
        keys=KEYS, settings=settings(app), command=["uvicorn", "app:main"]
    )
    assert env == {}
    assert command == ["infisical", "run", *WHERE, "--silent", "--", "uvicorn", "app:main"]


def test_launch_runs_the_command_with_the_values(app):
    script = (
        "import hashlib, json, os, sys; "
        "print(json.dumps([hashlib.sha256(os.environ['API_KEY'].encode()).hexdigest(), sys.argv[1:]]))"
    )
    awkward = ["it's", "two words", "$HOME"]
    _, command = InfisicalProvider().launch(
        keys=KEYS, settings=settings(app), command=[sys.executable, "-c", script, *awkward]
    )
    done = subprocess.run(command, capture_output=True, text=True, check=True)
    digest, argv = json.loads(done.stdout)
    assert digest == hashlib.sha256(app["canary"].encode()).hexdigest()
    assert argv == awkward


def test_launch_settings(app):
    extra = {
        "INFISICAL_ENV": "staging",
        "INFISICAL_PATH": "/apps/demo",
        "INFISICAL_DOMAIN": "https://secrets.example",
    }
    _, command = InfisicalProvider().launch(
        keys=KEYS, settings=settings(app, **extra), command=["x"]
    )
    assert command[2:6] == [
        "--env=staging",
        f"--projectId={PROJECT}",
        "--path=/apps/demo",
        "--domain=https://secrets.example",
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"settings": {"INFISICAL_PROJECT_ID": ""}}, "INFISICAL_PROJECT_ID"),
        ({"which": lambda _: None}, "infisical CLI"),
    ],
)
def test_launch_refuses_to_start_without_what_it_needs(app, change, message):
    provider = InfisicalProvider(which=change.get("which", lambda _: "/usr/bin/infisical"))
    with pytest.raises(SystemExit, match=message):
        provider.launch(
            keys=KEYS, settings=settings(app, **change.get("settings", {})), command=["x"]
        )


@pytest.mark.parametrize(
    ("app_env", "override", "slug"),
    [("dev", "", "dev"), ("prod", "", "prod"), ("production", "", "prod"), ("", "", "dev"),
     ("qa", "", "qa"), ("prod", "production", "production")],
)  # fmt: skip
def test_env_slug(app_env, override, slug):
    assert env_slug({"APP_ENV": app_env, "INFISICAL_ENV": override}) == slug


def test_check_ready(app):
    assert InfisicalProvider().check(keys=KEYS, settings=settings(app)) == []
    assert calls(app["state"])[-1]["argv"] == ["secrets", *WHERE, "--output", "json", "--silent"]


def test_check_needs_a_project(app):
    problems = InfisicalProvider().check(keys=KEYS, settings=settings(app, INFISICAL_PROJECT_ID=""))
    assert problems == [
        "SECRETS_PROVIDER=infisical needs INFISICAL_PROJECT_ID in .env "
        "(the project to read; it's in the project's settings)"
    ]
    assert not calls(app["state"])


def test_check_needs_infisical(app):
    problems = InfisicalProvider(which=lambda _: None).check(keys=KEYS, settings=settings(app))
    assert problems == ["the infisical CLI isn't on PATH (https://infisical.com/docs/cli/overview)"]


def test_check_flags_sign_in_written_in_dotenv(app):
    (app["root"] / ".env").write_text(
        "INFISICAL_TOKEN=standin-not-a-token\nINFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET=standin\n"
    )
    problems = InfisicalProvider().check(keys=KEYS, settings=settings(app))
    assert problems == [
        "INFISICAL_TOKEN, INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET written in .env: delete it "
        "there and set it in the calling environment (your shell, the service unit, a CI secret)"
    ]


def test_check_flags_a_domain_that_isnt_a_url(app):
    problems = InfisicalProvider().check(keys=KEYS, settings=settings(app, INFISICAL_DOMAIN="eu"))
    assert problems == ["INFISICAL_DOMAIN should be a URL, like https://eu.infisical.com: eu"]


def test_check_flags_names_infisical_wont_inject(app):
    keys = [Key("PATH"), Key("XDG_DATA"), Key("bad-name")]
    problems = InfisicalProvider().check(keys=keys, settings=settings(app))
    assert problems == [
        "not usable as variable names: bad-name",
        "infisical run never injects these names: PATH, XDG_DATA",
    ]


def test_check_when_signed_out(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_FAIL", "1")
    monkeypatch.delenv("INFISICAL_TOKEN")
    problems = InfisicalProvider().check(keys=KEYS, settings=settings(app))
    assert len(problems) == 1
    assert problems[0].startswith("infisical couldn't list dev:/: sign in with `infisical login`")


def test_check_when_the_token_is_refused(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_FAIL", "1")
    problems = InfisicalProvider().check(keys=KEYS, settings=settings(app))
    assert problems == [
        "infisical couldn't list dev:/: is INFISICAL_TOKEN valid, and can its identity read "
        "that environment?"
    ]


def test_check_names_missing_required_keys_only(app):
    keys = [*KEYS, Key("SECRET_KEY"), Key("SENTRY_DSN", optional=True)]
    problems = InfisicalProvider().check(keys=keys, settings=settings(app, INFISICAL_PATH="/api/"))
    assert problems == ["not in Infisical dev:/api/: SECRET_KEY"]
    assert app["canary"] not in " ".join(problems)


@pytest.mark.parametrize(
    "run",
    [
        lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout='{"not": "a list"}'),
        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("infisical", 60)),
        lambda *a, **kw: (_ for _ in ()).throw(OSError("gone")),
    ],
)
def test_odd_listings_read_as_failures(app, run):
    provider = InfisicalProvider(run=run)
    assert "couldn't list" in provider.check(keys=KEYS, settings=settings(app))[0]
    assert provider.resolve({"API_KEY": ""}, settings(app)) == {}


def test_bad_output_reads_as_a_failure(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_BAD_JSON", "1")
    assert InfisicalProvider().list(settings(app)) == []


def test_references(app):
    provider = InfisicalProvider()
    refs = provider.references(keys=KEYS[:1], settings=settings(app))
    assert refs == {"API_KEY": f"infisical://{PROJECT}/dev/API_KEY"}
    refs = provider.references(
        keys=KEYS[:1], settings=settings(app, INFISICAL_PROJECT_ID="", INFISICAL_PATH="/api/")
    )
    assert refs == {"API_KEY": "infisical://<INFISICAL_PROJECT_ID>/dev/api/API_KEY"}


def test_resolve_and_list(app):
    provider = InfisicalProvider()
    refs = provider.references(keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app))
    assert provider.resolve(refs, settings(app)) == {
        "API_KEY": app["canary"],
        "DATABASE_PASSWORD": app["canary"] + "-db",
    }
    items = provider.list(settings(app))
    assert items == [{"name": "API_KEY"}, {"name": "DATABASE_PASSWORD"}, {"name": "EXTRA"}]
    assert provider.list(settings(app, INFISICAL_PROJECT_ID="")) == []


def test_written_in_dotenv(tmp_path):
    assert written_in_dotenv(None, {"A"}) == []
    assert written_in_dotenv(str(tmp_path), {"A"}) == []
    (tmp_path / ".env").write_text("# A=commented\nA=\nB=1\nnoequals\nA=v\nA=w\n")
    assert written_in_dotenv(str(tmp_path), {"A"}) == ["A"]
