"""The google provider, against a stand-in gcloud (no Google account anywhere)."""

from __future__ import annotations

import shutil

import pytest

from sane_secrets_google import GoogleProvider, _secret_id, _why
from sane_secrets_kit import Key, assert_conformant

from .conftest import FAKE_BIN, calls, secrets

KEYS = [
    Key("API_KEY"),
    Key("DATABASE_PASSWORD"),
    Key("AUTH_GOOGLE_ID", hints=["gsm: shared-oauth-id"]),
    Key("RESEND_API_KEY", optional=True),
]


def settings(app, **extra):
    base = {"SECRETS_ROOT": str(app["root"]), "SECRETS_APP": "demo", "APP_ENV": "dev"}
    return {**base, "GSM_PROJECT": "demo-project", **extra}


def argvs(app, *words):
    return [c["argv"] for c in calls(app["state"]) if c["argv"][: len(words)] == list(words)]


def test_conformant(app):
    records = assert_conformant(
        GoogleProvider(),
        keys=KEYS,
        settings=settings(app),
        canary=app["canary"],
        watch=[app["root"], app["home"]],
        ignore=[app["state"]],
        store_name="API_KEY",
    )
    assert records["store"].spawned
    added = [c for c in calls(app["state"]) if c["argv"][:3] == ["secrets", "versions", "add"]]
    assert added[-1]["stdin"] == app["canary"]
    assert app["canary"] not in " ".join(added[-1]["argv"])
    # Every call is told the project and never prompts.
    assert all(argv[-1] == "--project=demo-project" for argv in records["launch"].argv)
    assert all(env["CLOUDSDK_CORE_DISABLE_PROMPTS"] == "1" for env in records["launch"].env)


def test_launch_fetches_each_key_and_skips_a_missing_optional_one(app):
    env, command = GoogleProvider().launch(keys=KEYS, settings=settings(app), command=["run", "it"])
    assert command == ["run", "it"]
    assert env == {
        "API_KEY": app["canary"],
        "DATABASE_PASSWORD": app["canary"] + "-db",
        "AUTH_GOOGLE_ID": app["canary"] + "-oauth",
    }
    accessed = [a[4] for a in argvs(app, "secrets", "versions", "access")]
    assert accessed == [
        "--secret=demo-dev-api-key",
        "--secret=demo-dev-database-password",
        "--secret=shared-oauth-id",
        "--secret=demo-dev-resend-api-key",
    ]


def test_launch_without_gsm_project_leaves_the_project_to_gcloud(app):
    s = settings(app)
    del s["GSM_PROJECT"]
    GoogleProvider().launch(keys=KEYS[:1], settings=s, command=["x"])
    assert not any(a.startswith("--project") for a in argvs(app, "secrets")[-1])


def test_launch_stops_on_a_missing_required_secret(app):
    with pytest.raises(SystemExit, match=r"demo-dev-secret-key \(not found\)"):
        GoogleProvider().launch(
            keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app), command=["x"]
        )


def test_launch_names_a_denied_secret(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_DENY", "demo-dev-api-key")
    with pytest.raises(SystemExit, match=r"demo-dev-api-key \(permission denied\)"):
        GoogleProvider().launch(keys=KEYS, settings=settings(app), command=["x"])


def test_launch_and_check_need_the_app_and_env(app):
    s = settings(app, SECRETS_APP="")
    assert GoogleProvider().check(keys=KEYS, settings=s) == [
        "SECRETS_PROVIDER=google needs SECRETS_APP in .env"
    ]
    with pytest.raises(SystemExit, match="needs SECRETS_APP"):
        GoogleProvider().launch(keys=KEYS, settings=s, command=["x"])
    assert set(GoogleProvider().references(keys=KEYS, settings=s).values()) == {""}


def test_hinted_keys_need_no_app_or_env(app):
    keys = [KEYS[2]]
    s = settings(app, SECRETS_APP="", APP_ENV="")
    env, _ = GoogleProvider().launch(keys=keys, settings=s, command=["x"])
    assert env == {"AUTH_GOOGLE_ID": app["canary"] + "-oauth"}


def test_check_ready(app):
    assert GoogleProvider().check(keys=KEYS, settings=settings(app)) == []
    # The optional key is never read by check().
    assert not [a for a in argvs(app, "secrets", "versions", "access") if "resend" in a[4]]


def test_check_without_gcloud(app):
    provider = GoogleProvider(which=lambda _: None)
    problems = provider.check(keys=KEYS, settings=settings(app))
    assert problems == ["the gcloud CLI isn't on PATH (https://cloud.google.com/sdk/docs/install)"]
    with pytest.raises(SystemExit, match="gcloud CLI"):
        provider.launch(keys=KEYS, settings=settings(app), command=["x"])


def test_check_without_an_active_account(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_NO_ACCOUNT", "1")
    problems = GoogleProvider().check(keys=KEYS, settings=settings(app))
    assert len(problems) == 1
    assert "no active account" in problems[0]
    assert "gcloud auth login" in problems[0]


def test_check_when_auth_list_fails(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_FAIL", "auth")
    assert "no active account" in GoogleProvider().check(keys=KEYS, settings=settings(app))[0]


def test_an_access_token_file_counts_as_signed_in(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_NO_ACCOUNT", "1")
    monkeypatch.setenv("CLOUDSDK_AUTH_ACCESS_TOKEN_FILE", "/stand-in/token")
    assert GoogleProvider().check(keys=KEYS, settings=settings(app)) == []
    assert not argvs(app, "auth")


def test_check_uses_gclouds_own_project(app):
    s = settings(app)
    del s["GSM_PROJECT"]
    assert GoogleProvider().check(keys=KEYS, settings=s) == []
    assert argvs(app, "config", "get-value", "project")


def test_check_without_any_project(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_NO_PROJECT", "1")
    s = settings(app, GSM_PROJECT="")
    problems = GoogleProvider().check(keys=KEYS, settings=s)
    assert problems == [
        "no Google Cloud project: set GSM_PROJECT in .env "
        "(or CLOUDSDK_CORE_PROJECT, or gcloud config set project)"
    ]


def test_check_names_missing_secrets(app):
    problems = GoogleProvider().check(keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app))
    assert problems == ["not in Secret Manager (demo-project): demo-dev-secret-key"]


def test_check_names_unreadable_secrets(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_DENY", "demo-dev-api-key")
    problems = GoogleProvider().check(keys=KEYS, settings=settings(app))
    assert problems == [
        "can't read demo-dev-api-key in Secret Manager (demo-project): "
        "the account needs roles/secretmanager.secretAccessor"
    ]


def test_check_reports_other_read_failures(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_FAIL", "access")
    problems = GoogleProvider().check(keys=KEYS[:1], settings=settings(app))
    assert problems == ["couldn't read demo-dev-api-key from Secret Manager (demo-project)"]


def test_references(app):
    refs = GoogleProvider().references(keys=KEYS, settings=settings(app))
    assert refs["API_KEY"] == "projects/demo-project/secrets/demo-dev-api-key/versions/latest"
    assert refs["AUTH_GOOGLE_ID"].endswith("/secrets/shared-oauth-id/versions/latest")
    s = settings(app, GSM_PROJECT="")
    assert GoogleProvider().references(keys=KEYS[:1], settings=s) == {
        "API_KEY": "secrets/demo-dev-api-key/versions/latest"
    }


def test_resolve(app):
    provider = GoogleProvider()
    refs = provider.references(keys=KEYS, settings=settings(app))
    values = provider.resolve({**refs, "EMPTY": ""}, settings(app))
    assert values == {
        "API_KEY": app["canary"],
        "DATABASE_PASSWORD": app["canary"] + "-db",
        "AUTH_GOOGLE_ID": app["canary"] + "-oauth",
    }


def test_list_shows_only_this_apps_names_and_dates(app):
    items = GoogleProvider().list(settings(app))
    assert items == [
        {"name": "demo-dev-api-key", "created": "2026-12-01T00:00:00Z"},
        {"name": "demo-dev-database-password", "created": "2026-12-02T00:00:00Z"},
    ]
    everything = GoogleProvider().list(settings(app, SECRETS_APP=""))
    assert len(everything) == 4
    assert app["canary"] not in repr(everything)


def test_list_failure(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_FAIL", "list")
    with pytest.raises(RuntimeError, match="couldn't list"):
        GoogleProvider().list(settings(app))


def test_store_creates_a_missing_secret(app):
    GoogleProvider().store("SECRET_KEY", "stand-in-value", settings(app))
    created = argvs(app, "secrets", "create")[-1]
    assert created[:4] == [
        "secrets",
        "create",
        "demo-dev-secret-key",
        "--replication-policy=automatic",
    ]
    assert "--data-file=-" in created
    stored = secrets(app["state"])["demo-dev-secret-key"]["versions"]
    assert stored == [{"value": "stand-in-value", "state": "ENABLED"}]


def test_store_takes_a_secret_id_as_is(app):
    GoogleProvider().store("shared-oauth-id", "new", settings(app))
    assert secrets(app["state"])["shared-oauth-id"]["versions"][-1]["value"] == "new"


def test_store_refuses_a_bad_secret_id(app):
    with pytest.raises(ValueError, match="valid Secret Manager secret ID"):
        GoogleProvider().store("not/valid", "v", settings(app))
    assert not calls(app["state"])


def test_store_failure(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_FAIL", "--data-file=-")
    with pytest.raises(RuntimeError, match="couldn't store demo-dev-api-key"):
        GoogleProvider().store("API_KEY", "v", settings(app))


def test_retire_disables_all_but_the_newest_enabled_version(app):
    provider = GoogleProvider()
    provider.store("API_KEY", "newest", settings(app))
    assert provider.retire("API_KEY", settings(app)) == ["2", "1"]
    states = [v["state"] for v in secrets(app["state"])["demo-dev-api-key"]["versions"]]
    assert states == ["DISABLED", "DISABLED", "ENABLED"]
    # Nothing is ever destroyed or deleted.
    assert not [c for c in calls(app["state"]) if "destroy" in c["argv"] or "delete" in c["argv"]]
    assert provider.retire("API_KEY", settings(app)) == []


def test_retire_failures(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_STUCK", "1")
    with pytest.raises(RuntimeError, match=r"version\(s\) 1 of demo-dev-api-key"):
        GoogleProvider().retire("API_KEY", settings(app))
    monkeypatch.setenv("SANE_FAKE_FAIL", "list")
    with pytest.raises(RuntimeError, match="couldn't list the versions"):
        GoogleProvider().retire("API_KEY", settings(app))


@pytest.mark.parametrize(
    ("stderr", "why"),
    [
        ("ERROR: (gcloud.secrets.versions.access) PERMISSION_DENIED: no", "permission denied"),
        ("ERROR: [403] Forbidden", "permission denied"),
        ("ERROR: (gcloud.secrets.versions.access) NOT_FOUND: Secret [x]", "not found"),
        ("ERROR: something else", ""),
    ],
)
def test_why(stderr, why):
    assert _why(stderr) == why


def test_secret_id():
    assert _secret_id("projects/1/secrets/abc") == "abc"
    assert _secret_id("projects/p/secrets/abc/versions/latest") == "abc"
    assert _secret_id("plain") == "plain"


def test_the_stand_in_is_the_gcloud_on_path(app):
    assert shutil.which("gcloud") == str(FAKE_BIN / "gcloud")
