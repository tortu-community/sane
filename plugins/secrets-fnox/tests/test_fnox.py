"""The fnox provider, against a stand-in fnox CLI (no real backend anywhere)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib

import pytest

from sane_secrets_fnox import FnoxProvider, config_template, global_config
from sane_secrets_kit import Key, assert_conformant

from .conftest import calls

KEYS = [Key("API_KEY"), Key("DATABASE_PASSWORD"), Key("RESEND_API_KEY", optional=True)]


def settings(app, **extra):
    return {"SECRETS_ROOT": str(app["root"]), **extra}


def write(app, text, name="fnox.toml"):
    path = app["root"] / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def add_secret(app, line):
    """Append one line to [secrets] (the fixture's [secrets] is the last top-level table)."""
    text = (app["root"] / "fnox.toml").read_text()
    write(
        app,
        text.replace("[profiles.production.secrets]", f"{line}\n\n[profiles.production.secrets]"),
    )


def write_global(app, text):
    path = app["home"] / ".config" / "fnox" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# --- conformance -------------------------------------------------------------------------


def test_conformant(app):
    records = assert_conformant(
        FnoxProvider(),
        keys=KEYS,
        settings=settings(app),
        canary=app["canary"],
        watch=[app["root"], app["home"]],
        ignore=[app["state"]],
        store_name="API_KEY",
    )
    assert not records["launch"].spawned
    assert records["store"].spawned
    stored = [c for c in calls(app["state"]) if "set" in c["argv"]]
    assert stored[-1]["stdin"] == app["canary"]
    assert app["canary"] not in " ".join(stored[-1]["argv"])
    assert all(c["daemon"] == "off" and "--no-daemon" in c["argv"] for c in calls(app["state"]))


def test_conformant_with_a_profile(app):
    assert_conformant(
        FnoxProvider(),
        keys=KEYS,
        settings=settings(app, FNOX_PROFILE="production"),
        canary=app["canary"],
        watch=[app["root"], app["home"]],
        ignore=[app["state"]],
    )


# --- launch ------------------------------------------------------------------------------


def test_launch_wraps_the_command_with_fnox_exec(app):
    env, command = FnoxProvider().launch(
        keys=KEYS, settings=settings(app, FNOX_PROFILE="production"), command=["run", "it"]
    )
    assert env == {"FNOX_DAEMON": "off"}
    config = str((app["root"] / "fnox.toml").absolute())
    assert command[0].endswith("fnox")
    assert command[1:] == [
        "--config",
        config,
        "--no-daemon",
        "--profile",
        "production",
        "exec",
        "--only",
        "API_KEY,DATABASE_PASSWORD",
        "--",
        "run",
        "it",
    ]


def test_launch_hands_over_only_the_listed_keys(app):
    """Run the wrapped command through the stand-in, as the runner's exec would."""
    script = "import json, os; print(json.dumps(dict(os.environ)))"
    extra, command = FnoxProvider().launch(
        keys=KEYS, settings=settings(app), command=[sys.executable, "-c", script]
    )
    done = subprocess.run(
        command, env={**os.environ, **extra}, capture_output=True, text=True, check=True
    )
    child = json.loads(done.stdout)
    assert child["API_KEY"] == app["canary"]
    assert child["DATABASE_PASSWORD"] == app["canary"] + "-db"
    assert "OTHER" not in child
    assert child["FNOX_DAEMON"] == "off"


def test_launch_with_nothing_to_fetch_runs_the_command_as_is(app):
    env, command = FnoxProvider().launch(
        keys=[Key("RESEND_API_KEY", optional=True)], settings=settings(app), command=["x"]
    )
    assert (env, command) == ({}, ["x"])


def test_launch_names_missing_required_keys(app, capsys):
    FnoxProvider().launch(keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app), command=["x"])
    assert "not in fnox.toml: SECRET_KEY" in capsys.readouterr().err


def test_launch_without_fnox_or_config(app):
    with pytest.raises(SystemExit, match="fnox CLI"):
        FnoxProvider(which=lambda _: None).launch(keys=KEYS, settings=settings(app), command=["x"])
    with pytest.raises(SystemExit, match="no "):
        FnoxProvider().launch(
            keys=KEYS, settings=settings(app, FNOX_CONFIG="none.toml"), command=["x"]
        )


def test_launch_with_a_broken_config(app):
    write(app, "API_KEY = = 'not toml'\n")
    with pytest.raises(SystemExit, match="isn't valid TOML"):
        FnoxProvider().launch(keys=KEYS, settings=settings(app), command=["x"])


@pytest.mark.parametrize(
    "line",
    [
        'SECRET_KEY = { value = "app/s", sync = { provider = "sync-age", value = "YWdl" } }',
        'SECRET_KEY = { value = "app/s", as_file = true }',
    ],
)
def test_launch_refuses_a_copy_on_disk(app, line):
    add_secret(app, line)
    with pytest.raises(SystemExit, match="SECRET_KEY"):
        FnoxProvider().launch(
            keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app), command=["x"]
        )


# --- check -------------------------------------------------------------------------------


def test_check_ready_runs_fnox_check_quietly(app):
    assert FnoxProvider().check(keys=KEYS, settings=settings(app)) == []
    (call,) = calls(app["state"])
    assert call["argv"][-2:] == ["--non-interactive", "check"]
    assert "--no-daemon" in call["argv"]
    assert call["daemon"] == "off"
    assert call["cwd"] == str(app["root"])


def test_check_without_fnox(app):
    problems = FnoxProvider(which=lambda _: None).check(keys=KEYS, settings=settings(app))
    assert problems == ["the fnox CLI isn't on PATH (https://fnox.jdx.dev/guide/installation.html)"]


def test_check_without_a_config(app):
    problems = FnoxProvider().check(keys=KEYS, settings=settings(app, FNOX_CONFIG="none.toml"))
    assert "no fnox config" in problems[0]


def test_check_with_a_broken_config_hides_the_line(app):
    write(app, f'API_KEY = "{app["canary"]}" "\n')
    (problem,) = FnoxProvider().check(keys=KEYS, settings=settings(app))
    assert "isn't valid TOML" in problem
    assert app["canary"] not in problem


def test_check_flags_the_daemon(app):
    write(app, CONFIG_WITH_DAEMON)
    problems = FnoxProvider().check(keys=KEYS, settings=settings(app))
    assert any("daemon on" in p for p in problems)
    assert not calls(app["state"])


CONFIG_WITH_DAEMON = (
    '[daemon]\nenabled = true\n\n[secrets]\nAPI_KEY = { provider = "op", value = "a" }\n'
    'DATABASE_PASSWORD = { provider = "op", value = "b" }\n\n[providers.op]\ntype = "1password"\n'
)


def test_check_flags_the_daemon_in_the_global_config(app):
    glob = write_global(app, "[daemon]\nenabled = true\n")
    problems = FnoxProvider().check(keys=KEYS, settings=settings(app))
    assert any(str(glob) in p and "daemon on" in p for p in problems)


def test_a_later_file_can_turn_the_daemon_off(app):
    write_global(app, "[daemon]\nenabled = true\n")
    text = (app["root"] / "fnox.toml").read_text()
    write(app, text + "\n[daemon]\nenabled = false\n")
    assert FnoxProvider().check(keys=KEYS, settings=settings(app)) == []


def test_check_flags_a_sync_cache(app):
    add_secret(
        app, 'SECRET_KEY = { value = "app/s", sync = { provider = "sync-age", value = "YWdl" } }'
    )
    problems = FnoxProvider().check(keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app))
    assert problems[0].startswith("fnox sync cache for SECRET_KEY")


def test_check_flags_a_sync_cache_in_fnox_local_toml(app):
    write(
        app,
        "[secrets]\nAPI_KEY = { sync = { provider = 'sync-age', value = 'YWdl' } }\n"
        "UNRELATED = { sync = { provider = 'sync-age', value = 'YWdl' } }\n"
        "[profiles.production.secrets]\nDATABASE_PASSWORD = { sync = { provider = 'a', value = 'b' } }\n",
        name="fnox.local.toml",
    )
    write(app, "not = = toml", name=".fnox.local.toml")
    problems = FnoxProvider().check(keys=KEYS, settings=settings(app))
    assert any("fnox.local.toml holds" in p and "API_KEY, DATABASE_PASSWORD" in p for p in problems)
    assert not any("UNRELATED" in p for p in problems)
    assert any(".fnox.local.toml isn't valid TOML" in p for p in problems)


def test_a_local_file_without_a_cache_is_fine(app):
    write(app, "[secrets]\nAPI_KEY = { value = 'mine' }\n", name="fnox.local.toml")
    assert FnoxProvider().check(keys=KEYS, settings=settings(app)) == []


def test_check_flags_a_profile_file(app):
    write(app, "[secrets]\n", name=".config/fnox.staging.toml")
    problems = FnoxProvider().check(keys=KEYS, settings=settings(app, FNOX_PROFILE="staging"))
    assert problems == [
        "Sane loads fnox.toml by path, so fnox doesn't read .config/fnox.staging.toml; "
        "move its tables into [profiles.staging] in fnox.toml"
    ]


def test_check_flags_an_unknown_profile(app):
    problems = FnoxProvider().check(keys=KEYS, settings=settings(app, FNOX_PROFILE="nope,default"))
    assert problems == ["FNOX_PROFILE names nope, but there's no [profiles.nope] in fnox.toml"]


def test_check_names_missing_keys_without_running_fnox(app):
    problems = FnoxProvider().check(
        keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app, FNOX_PROFILE="production")
    )
    assert problems == ["not in fnox.toml (profile production): SECRET_KEY"]
    assert not calls(app["state"])


def test_check_flags_as_file(app):
    add_secret(app, 'SECRET_KEY = { value = "app/s", as_file = true }')
    problems = FnoxProvider().check(keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app))
    assert problems[0].startswith("as_file is on for SECRET_KEY")


def test_check_flags_plain_text(app):
    text = (app["root"] / "fnox.toml").read_text()
    text = text.replace("[secrets]", '[providers.p]\ntype = "plain"\n\n[secrets]')
    write(app, text)
    add_secret(app, 'SECRET_KEY = { provider = "p", value = "plain" }')
    add_secret(app, 'TOKEN = { default = "plain" }')
    keys = [*KEYS, Key("SECRET_KEY"), Key("TOKEN")]
    problems = FnoxProvider().check(keys=keys, settings=settings(app))
    assert "SECRET_KEY use the plain provider" in problems[0]
    assert "TOKEN have a default" in problems[1]
    assert not any('plain"' in p for p in problems)


def test_check_flags_a_key_with_no_provider(app):
    write(
        app,
        "[providers.a]\ntype = 'age'\n[providers.b]\ntype = 'age'\n"
        "[secrets]\nAPI_KEY = {}\nDATABASE_PASSWORD = { provider = 'a', value = 'YWdl' }\n",
    )
    problems = FnoxProvider().check(keys=KEYS, settings=settings(app))
    assert problems == [
        "no provider for API_KEY: give each a provider and value, or set default_provider"
    ]


def test_the_only_provider_counts_as_the_default(app):
    write(app, "[providers.a]\ntype = 'age'\n[secrets]\nAPI_KEY = {}\nDATABASE_PASSWORD = {}\n")
    assert FnoxProvider().check(keys=KEYS, settings=settings(app)) == []


def test_check_never_relays_fnox_output(app, monkeypatch):
    monkeypatch.setenv("SANE_FAKE_FAIL", "1")
    (problem,) = FnoxProvider().check(keys=KEYS, settings=settings(app))
    assert problem.startswith("fnox check failed for fnox.toml")
    assert app["canary"] not in problem


# --- merging the config ------------------------------------------------------------------


def test_imports_are_read(app):
    shared = app["root"] / "shared"
    shared.mkdir()
    (shared / "base.toml").write_text(
        "import = '../fnox.toml'\n[secrets]\nSECRET_KEY = { value = 'app/s' }\n"
    )
    text = (app["root"] / "fnox.toml").read_text()
    write(app, 'import = ["./shared/base.toml"]\n' + text)
    keys = [*KEYS, Key("SECRET_KEY")]
    assert FnoxProvider().check(keys=keys, settings=settings(app)) == []


def test_a_missing_import(app):
    write(app, 'import = "gone.toml"\n')
    assert FnoxProvider().check(keys=KEYS, settings=settings(app)) == [
        "fnox.toml imports gone.toml, which isn't there"
    ]


def test_profiles_inherit_and_set_their_own_provider(app):
    write(
        app,
        """[providers.op]
type = "1password"
[providers.aws]
type = "aws-sm"
[secrets]
API_KEY = { provider = "op", value = "a" }
[profiles.base.secrets]
DATABASE_PASSWORD = { value = "db" }
[profiles.prod]
inherits = ["base", "prod"]
default_provider = "aws"
[profiles.prod.secrets]
SECRET_KEY = { value = "s" }
[profiles.junk]
""".replace("[profiles.junk]", "[profiles]\njunk = 1"),
    )
    provider = FnoxProvider()
    refs = provider.references(
        keys=[*KEYS, Key("SECRET_KEY")], settings=settings(app, FNOX_PROFILE="prod")
    )
    assert refs["API_KEY"] == "op:a"
    assert refs["DATABASE_PASSWORD"] == "aws:db"
    assert refs["SECRET_KEY"] == "aws:s"


def test_profiles_merge_across_files(app):
    write_global(
        app,
        "[providers.op]\ntype = '1password'\nmerge = true\n"
        "[profiles.production.secrets]\nDATABASE_PASSWORD = { provider = 'op', value = 'g' }\n"
        "[profiles.production]\ninherits = []\n",
    )
    refs = FnoxProvider().references(keys=KEYS, settings=settings(app, FNOX_PROFILE="production"))
    assert refs == {
        "API_KEY": "op:prod/api-key",
        "DATABASE_PASSWORD": "op:g",
        "RESEND_API_KEY": f"{app['root'] / 'fnox.toml'}#RESEND_API_KEY",
    }


def test_a_provider_can_merge_into_the_global_one(app):
    write_global(app, "[providers.op]\ntype = '1password'\n")
    text = (app["root"] / "fnox.toml").read_text()
    write(app, text.replace('type = "1password"', "merge = true"))
    assert (
        FnoxProvider().references(keys=KEYS, settings=settings(app))["API_KEY"] == "op:app/api-key"
    )


def test_an_unreadable_config(app):
    (app["root"] / "fnox.toml").write_bytes(b"\xff\xfe not utf-8")
    assert FnoxProvider().check(keys=KEYS, settings=settings(app)) == [
        f"can't read {app['root'] / 'fnox.toml'} (UnicodeDecodeError)"
    ]


def test_no_defaults_drops_the_top_level_secrets(app, monkeypatch):
    monkeypatch.setenv("FNOX_NO_DEFAULTS", "1")
    problems = FnoxProvider().check(keys=KEYS, settings=settings(app, FNOX_PROFILE="production"))
    assert problems == ["not in fnox.toml (profile production): DATABASE_PASSWORD"]


# --- references, resolve, list, store ----------------------------------------------------


def test_references(app):
    provider = FnoxProvider()
    refs = provider.references(keys=KEYS, settings=settings(app))
    config = app["root"] / "fnox.toml"
    assert refs == {
        "API_KEY": "op:app/api-key",
        "DATABASE_PASSWORD": "op:app/db-password",
        "RESEND_API_KEY": f"{config}#RESEND_API_KEY",
    }


def test_references_never_show_ciphertext_or_plain_values(app):
    write(
        app,
        "[providers.a]\ntype = 'age'\n[providers.p]\ntype = 'plain'\n"
        "[secrets]\nAPI_KEY = { provider = 'a', value = 'YWdl' }\n"
        "DATABASE_PASSWORD = { provider = 'p', value = 'plain-value' }\n",
    )
    refs = FnoxProvider().references(keys=KEYS, settings=settings(app))
    assert all(v.endswith(f"fnox.toml#{k}") for k, v in refs.items())


def test_references_without_a_usable_config(app):
    provider = FnoxProvider()
    refs = provider.references(keys=KEYS, settings=settings(app, FNOX_CONFIG="none.toml"))
    assert refs["API_KEY"].endswith("none.toml#API_KEY")
    write(app, "= broken")
    assert provider.references(keys=KEYS, settings=settings(app))["API_KEY"].endswith("#API_KEY")


def test_resolve(app):
    add_secret(app, 'SYNCED = { value = "s", sync = { provider = "a", value = "b" } }')
    add_secret(app, 'FILED = { value = "f", as_file = true }')
    refs = {k: "" for k in ("API_KEY", "OTHER", "SYNCED", "FILED", "NOT_THERE")}
    values = FnoxProvider().resolve(refs, settings(app))
    assert values == {"API_KEY": app["canary"], "OTHER": "x"}
    asked = [c["argv"][-1] for c in calls(app["state"])]
    assert asked == ["API_KEY", "OTHER"]


def test_resolve_when_it_cannot(app, monkeypatch):
    refs = {"API_KEY": ""}
    assert FnoxProvider(which=lambda _: None).resolve(refs, settings(app)) == {}
    assert FnoxProvider().resolve(refs, settings(app, FNOX_CONFIG="none.toml")) == {}
    monkeypatch.setenv("SANE_FAKE_FAIL", "1")
    assert FnoxProvider().resolve(refs, settings(app)) == {}
    write(app, "= broken")
    assert FnoxProvider().resolve(refs, settings(app)) == {}


def test_list(app):
    provider = FnoxProvider()
    assert [i["name"] for i in provider.list(settings(app))] == [
        "API_KEY",
        "DATABASE_PASSWORD",
        "OTHER",
    ]
    assert provider.list(settings(app, FNOX_CONFIG="none.toml")) == []
    write(app, "= broken")
    assert provider.list(settings(app)) == []
    assert not calls(app["state"])


def test_store_writes_through_stdin(app):
    FnoxProvider().store("NEW_KEY", "new-value", settings(app, FNOX_PROFILE="production"))
    (call,) = calls(app["state"])
    assert call["argv"][-2:] == ["set", "NEW_KEY"]
    assert "--profile" in call["argv"]
    assert call["stdin"] == "new-value"
    assert json.loads((app["state"] / "values.json").read_text())["NEW_KEY"] == "new-value"


@pytest.mark.parametrize(
    ("name", "value", "error"),
    [
        ("--global", "v", "isn't a name"),
        ("KEY", " padded ", "trims"),
        ("KEY", "", "trims"),
    ],
)
def test_store_refuses_what_fnox_would_mangle(app, name, value, error):
    with pytest.raises(ValueError, match=error):
        FnoxProvider().store(name, value, settings(app))
    assert not calls(app["state"])


def test_store_refuses_plain_text(app):
    write(app, "[providers.p]\ntype = 'plain'\n[secrets]\nAPI_KEY = {}\n")
    with pytest.raises(RuntimeError, match="plain text"):
        FnoxProvider().store("API_KEY", "v", settings(app))
    write(app, "[providers.a]\ntype = 'age'\n[providers.b]\ntype = 'age'\n")
    with pytest.raises(RuntimeError, match="no backend for API_KEY"):
        FnoxProvider().store("API_KEY", "v", settings(app))
    assert not calls(app["state"])


def test_store_when_it_cannot(app, monkeypatch):
    with pytest.raises(RuntimeError, match="fnox CLI"):
        FnoxProvider(which=lambda _: None).store("API_KEY", "v", settings(app))
    with pytest.raises(RuntimeError, match="no fnox config"):
        FnoxProvider().store("API_KEY", "v", settings(app, FNOX_CONFIG="none.toml"))
    monkeypatch.setenv("SANE_FAKE_FAIL", "1")
    with pytest.raises(RuntimeError, match="couldn't set API_KEY with provider op"):
        FnoxProvider().store("API_KEY", "v", settings(app))
    write(app, "= broken")
    with pytest.raises(RuntimeError, match="isn't valid TOML"):
        FnoxProvider().store("API_KEY", "v", settings(app))


# --- paths, template ---------------------------------------------------------------------


def test_config_path(app, tmp_path):
    provider = FnoxProvider()
    other = tmp_path / "elsewhere.toml"
    assert provider.path({"FNOX_CONFIG": str(other)}) == other
    assert provider.path(settings(app, FNOX_CONFIG="cfg/f.toml")) == app["root"] / "cfg/f.toml"
    (app["root"] / "fnox.toml").rename(app["root"] / ".fnox.toml")
    assert provider.path(settings(app)) == app["root"] / ".fnox.toml"
    (app["root"] / ".fnox.toml").unlink()
    assert provider.path(settings(app)) == app["root"] / "fnox.toml"


@pytest.mark.parametrize(
    ("environ", "platform", "tail"),
    [
        ({"FNOX_CONFIG_DIR": "/c", "HOME": "/h"}, "linux", "/c/config.toml"),
        ({"FNOX_CONFIG_DIR": "rel", "XDG_CONFIG_HOME": "/x"}, "linux", "/x/fnox/config.toml"),
        ({"XDG_CONFIG_HOME": "rel", "HOME": "/h"}, "linux", "/h/.config/fnox/config.toml"),
        ({"HOME": "/h", "USERPROFILE": "/u"}, "win32", "/u/AppData/Local/fnox/config.toml"),
    ],
)
def test_global_config_location(monkeypatch, environ, platform, tail):
    monkeypatch.setattr(sys, "platform", platform)
    assert global_config(environ).as_posix() == tail


def test_config_template_lists_each_key_without_values():
    keys = [
        Key("API_KEY", hints=["fnox: op:op://Engineering/api/credential"]),
        Key("DATABASE_PASSWORD"),
        Key("RESEND_API_KEY", optional=True),
        Key("odd-name"),
    ]
    text = config_template(keys, {"SECRETS_APP": "demo\napp", "FNOX_PROFILE": "production"})
    data = tomllib.loads(text)
    assert data["root"] is True
    assert data["secrets"] == {
        "API_KEY": {
            "provider": "op",
            "value": "op://Engineering/api/credential",
            "if_missing": "error",
        },
        "DATABASE_PASSWORD": {"if_missing": "error"},
        "RESEND_API_KEY": {"if_missing": "ignore"},
        "odd-name": {"if_missing": "error"},
    }
    assert "for demo app," in text
    assert "# [profiles.production.secrets]" in text
    assert FnoxProvider.config_template(keys, {}) == config_template(keys, {})
    assert "profiles" not in config_template(keys, {})


def test_the_template_is_a_config_check_reads(app):
    keys = [Key("API_KEY", hints=["fnox: op:app/api-key"])]
    template = config_template(keys, {})
    write(
        app,
        template.replace('# default_provider = "op"', "").replace(
            '# [providers.op]\n# type = "1password"', '[providers.op]\ntype = "1password"'
        ),
    )
    assert FnoxProvider().check(keys=keys, settings=settings(app)) == []
