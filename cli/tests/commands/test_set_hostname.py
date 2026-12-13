"""CLI tests for set-hostname: guarded rename against a real tmp scaffold + git repo.

The fixture renders the actual app template tree (render_tree) and puts it under
real git — the command's clean-tree guard and one-commit contract are exercised
end-to-end, not faked.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from sane_cli import manifest as manifest_mod
from sane_cli.cli import app
from sane_cli.scaffold.context import PIN_CONTEXT
from sane_cli.scaffold.render import render_tree
from tests.conftest import combined_output

runner = CliRunner()

CONTEXT = {
    "app_name": "demo-app",
    "app_prefix": "demo",
    "production_hostname": "demo.example.com",
    "env_prefix": "DEMO",
    "dev_hostname": "demo.localhost",
    "sane_core_version": "1.0.0",
    "sane_cli_version": "1.0.0",
    "scaffolded_at": "2026-07-03T12:00:00+00:00",
    "sane_cli_spec": "git+https://github.com/tortu-community/sane@cli/v2.0.0#subdirectory=cli",
    **PIN_CONTEXT,
}


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.fixture
def scaffolded_repo(tmp_path, monkeypatch) -> Path:
    """A rendered app template under real git with one clean starter commit."""
    dest = tmp_path / "demo-app"
    render_tree("app", dest, CONTEXT)
    _git(dest, "init", "-q")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "-m", "scaffold")
    monkeypatch.chdir(dest)
    # CliRunner stdin is not a tty; make that explicit so no prompt is attempted.
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "0")
    return dest


def test_rename_keeps_persistence_and_plugin_sub_tables(scaffolded_repo):
    """H4: set-hostname used to replace [tool.sane] wholesale, wiping the
    scaffold's [tool.sane.persistence] and any [tool.sane.plugins] pins."""
    pyproject = scaffolded_repo / "backend" / "pyproject.toml"
    with pyproject.open("a", encoding="utf-8") as handle:
        handle.write('\n[tool.sane.plugins]\nwidget = "1.2.3"\n')
    _git(scaffolded_repo, "commit", "-qam", "pin a plugin")

    result = runner.invoke(app, ["set-hostname", "new.example.org"])
    assert result.exit_code == 0, combined_output(result)

    descriptor = manifest_mod.read_persistence(pyproject)
    assert descriptor is not None
    assert (descriptor.mode, descriptor.mount, descriptor.url_env) == (
        "durable-volume",
        "/data",
        "DEMO_DATABASE_URL",
    )
    text = pyproject.read_text(encoding="utf-8")
    assert '[tool.sane.plugins]\nwidget = "1.2.3"' in text
    loaded, errors, _ = manifest_mod.load(pyproject)
    assert errors == []
    assert loaded.production_hostname == "new.example.org"


def test_happy_rename_rewrites_commits_and_prints_checklist(scaffolded_repo):
    result = runner.invoke(app, ["set-hostname", "new.example.org"])
    assert result.exit_code == 0, combined_output(result)

    # Manifest carries the new hostname; the other four fields survive.
    loaded, errors, _ = manifest_mod.load(scaffolded_repo / "backend" / "pyproject.toml")
    assert errors == []
    assert loaded.production_hostname == "new.example.org"
    assert loaded.app_prefix == "demo"

    # Files actually rewritten on disk.
    for rel in (".env.example", "deploy/docker-compose.prod.yml"):
        text = (scaffolded_repo / rel).read_text(encoding="utf-8")
        assert "demo.example.com" not in text, rel
        assert "new.example.org" in text, rel

    # Checklist printed: every operator concern named.
    output = combined_output(result)
    assert "Operator checklist" in output
    for concern in ("DNS", "TLS", "Reverse proxy", "OAuth", "manifest"):
        assert concern in output

    # Exactly one new commit, with the contracted message; tree left clean.
    log = _git(scaffolded_repo, "log", "--format=%s").stdout.splitlines()
    assert log[0] == (
        "chore(identity): production hostname demo.example.com -> new.example.org "
        "(sane set-hostname)"
    )
    assert log[1:] == ["scaffold"]
    assert _git(scaffolded_repo, "status", "--porcelain").stdout.strip() == ""


def test_invalid_hostname_is_a_usage_error(scaffolded_repo):
    result = runner.invoke(app, ["set-hostname", "NOT A HOST"])
    assert result.exit_code == 2
    assert "RFC-1123" in combined_output(result)
    # Nothing touched.
    loaded, _, _ = manifest_mod.load(scaffolded_repo / "backend" / "pyproject.toml")
    assert loaded.production_hostname == "demo.example.com"


def test_dirty_tree_is_refused_before_any_rewrite(scaffolded_repo):
    (scaffolded_repo / "README.md").write_text("dirty", encoding="utf-8")
    result = runner.invoke(app, ["set-hostname", "new.example.org"])
    assert result.exit_code == 1
    assert "Dirty working tree" in combined_output(result)
    loaded, _, _ = manifest_mod.load(scaffolded_repo / "backend" / "pyproject.toml")
    assert loaded.production_hostname == "demo.example.com"


def test_same_hostname_is_refused(scaffolded_repo):
    result = runner.invoke(app, ["set-hostname", "demo.example.com"])
    assert result.exit_code == 1
    assert "nothing to rename" in combined_output(result)


def test_outside_an_app_exits_one(tmp_path, monkeypatch):
    empty = tmp_path / "not-an-app"
    empty.mkdir()
    monkeypatch.chdir(empty)
    result = runner.invoke(app, ["set-hostname", "new.example.org"])
    assert result.exit_code == 1
    assert "No Sane app found" in combined_output(result)


def test_no_commit_rewrites_but_leaves_tree_dirty(scaffolded_repo):
    result = runner.invoke(app, ["set-hostname", "new.example.org", "--no-commit"])
    assert result.exit_code == 0, combined_output(result)
    assert "no (--no-commit)" in combined_output(result)
    log = _git(scaffolded_repo, "log", "--format=%s").stdout.splitlines()
    assert log == ["scaffold"]
    assert _git(scaffolded_repo, "status", "--porcelain").stdout.strip() != ""
    loaded, _, _ = manifest_mod.load(scaffolded_repo / "backend" / "pyproject.toml")
    assert loaded.production_hostname == "new.example.org"


def test_live_env_untouched_without_flag_and_rewritten_with_it(scaffolded_repo):
    env_path = scaffolded_repo / ".env"
    env_path.write_text("DEMO_PRODUCTION_HOSTNAME=demo.example.com\n", encoding="utf-8")
    # .env is gitignored in the scaffold, so the tree is still clean.
    result = runner.invoke(app, ["set-hostname", "mid.example.org"])
    assert result.exit_code == 0, combined_output(result)
    assert "demo.example.com" in env_path.read_text(encoding="utf-8")
    assert "--include-env" in combined_output(result)

    # Catch the .env up to the current hostname, then rename again WITH the flag.
    env_path.write_text("DEMO_PRODUCTION_HOSTNAME=mid.example.org\n", encoding="utf-8")
    result = runner.invoke(app, ["set-hostname", "new.example.org", "--include-env"])
    assert result.exit_code == 0, combined_output(result)
    text = env_path.read_text(encoding="utf-8")
    assert text == "DEMO_PRODUCTION_HOSTNAME=new.example.org\n"
