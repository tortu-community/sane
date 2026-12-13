"""Unit tests for the set-hostname rewrite engine (T-set-hostname): pure logic,
no CLI, no real git (git status/commit go through the injectable ``fake_runner``
already used by installer tests, per conftest.FakeRunner).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import typer

from sane_cli import manifest as manifest_mod
from sane_cli.commands import set_hostname as sh
from sane_cli.errors import DirtyWorkingTreeError, MissingLandingSpotError, SaneCliError
from sane_cli.scaffold.context import PIN_CONTEXT
from sane_cli.scaffold.render import render_tree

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


@pytest.fixture
def scaffolded(tmp_path) -> Path:
    dest = tmp_path / "demo-app"
    render_tree("app", dest, CONTEXT)
    return dest


# --- landing spots ---------------------------------------------------------------


def test_rewrite_landing_spots_replaces_every_known_file(scaffolded):
    results = sh._rewrite_landing_spots(scaffolded, "demo.example.com", "new.example.org")
    touched = {r.relative_path for r in results}
    assert touched == {
        ".env.example",
        "deploy/docker-compose.prod.yml",
        "backend/app/config.py",
        "frontend/app/page.tsx",
        "README.md",
    }
    for spot in sh.LANDING_SPOTS:
        if not (scaffolded / spot.relative_path).is_file():
            continue  # config/* only exists in apps scaffolded before sane-cli 0.1.0
        text = (scaffolded / spot.relative_path).read_text(encoding="utf-8")
        assert "demo.example.com" not in text
        assert "new.example.org" in text


def test_missing_required_landing_spot_raises(tmp_path):
    root = tmp_path / "bare"
    root.mkdir()
    with pytest.raises(MissingLandingSpotError):
        sh._rewrite_landing_spots(root, "demo.example.com", "new.example.org")


def test_optional_landing_spot_missing_is_skipped(scaffolded):
    (scaffolded / "README.md").unlink()
    results = sh._rewrite_landing_spots(scaffolded, "demo.example.com", "new.example.org")
    touched = {r.relative_path for r in results}
    assert "README.md" not in touched
    assert ".env.example" in touched


def test_legacy_config_env_example_is_still_rewritten(scaffolded):
    """Apps scaffolded before sane-cli 0.1.0 keep the template in config/."""
    legacy = scaffolded / "config" / "env.example"
    legacy.parent.mkdir()
    (scaffolded / ".env.example").rename(legacy)
    results = sh._rewrite_landing_spots(scaffolded, "demo.example.com", "new.example.org")
    assert "config/env.example" in {r.relative_path for r in results}
    assert "new.example.org" in legacy.read_text(encoding="utf-8")


def test_docker_compose_all_three_occurrences_rewritten(scaffolded):
    sh._rewrite_landing_spots(scaffolded, "demo.example.com", "new.example.org")
    text = (scaffolded / "deploy" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert text.count("new.example.org") == 3
    assert "demo.example.com" not in text


# --- manifest ----------------------------------------------------------------------


def test_rewrite_manifest_updates_only_production_hostname(scaffolded):
    pyproject = scaffolded / "backend" / "pyproject.toml"
    loaded, errors, _ = manifest_mod.load(pyproject)
    assert errors == []
    sh._rewrite_manifest(pyproject, loaded, "new.example.org")
    reloaded, errors, _ = manifest_mod.load(pyproject)
    assert errors == []
    assert reloaded.production_hostname == "new.example.org"
    assert reloaded.app_prefix == loaded.app_prefix
    assert reloaded.sane_core_version == loaded.sane_core_version
    assert reloaded.sane_cli_version == loaded.sane_cli_version
    assert reloaded.scaffolded_at == loaded.scaffolded_at


def test_rewrite_manifest_preserves_unrelated_toml_content(scaffolded):
    pyproject = scaffolded / "backend" / "pyproject.toml"
    loaded, _, _ = manifest_mod.load(pyproject)
    sh._rewrite_manifest(pyproject, loaded, "new.example.org")
    text = pyproject.read_text(encoding="utf-8")
    assert 'name = "demo-backend"' in text
    assert "sane-core" in text


# --- .env (flag/prompt-gated) ------------------------------------------------------


def test_maybe_rewrite_env_absent_is_noop(scaffolded):
    result = sh._maybe_rewrite_env(
        scaffolded, "demo.example.com", "new.example.org", include_env=False, interactive=False
    )
    assert result is None


def test_maybe_rewrite_env_flag_gated_rewrites(scaffolded):
    env_path = scaffolded / ".env"
    env_path.write_text("DEMO_PRODUCTION_HOSTNAME=demo.example.com\n", encoding="utf-8")
    result = sh._maybe_rewrite_env(
        scaffolded, "demo.example.com", "new.example.org", include_env=True, interactive=False
    )
    assert result is not None
    assert env_path.read_text(encoding="utf-8") == "DEMO_PRODUCTION_HOSTNAME=new.example.org\n"


def test_maybe_rewrite_env_non_interactive_without_flag_is_left_untouched(scaffolded):
    env_path = scaffolded / ".env"
    env_path.write_text("DEMO_PRODUCTION_HOSTNAME=demo.example.com\n", encoding="utf-8")
    result = sh._maybe_rewrite_env(
        scaffolded, "demo.example.com", "new.example.org", include_env=False, interactive=False
    )
    assert result is None
    assert env_path.read_text(encoding="utf-8") == "DEMO_PRODUCTION_HOSTNAME=demo.example.com\n"


def test_maybe_rewrite_env_interactive_prompt_declined(scaffolded, monkeypatch):
    env_path = scaffolded / ".env"
    env_path.write_text("DEMO_PRODUCTION_HOSTNAME=demo.example.com\n", encoding="utf-8")
    monkeypatch.setattr(typer, "confirm", lambda *a, **k: False)
    result = sh._maybe_rewrite_env(
        scaffolded, "demo.example.com", "new.example.org", include_env=False, interactive=True
    )
    assert result is None
    assert "demo.example.com" in env_path.read_text(encoding="utf-8")


def test_maybe_rewrite_env_interactive_prompt_accepted(scaffolded, monkeypatch):
    env_path = scaffolded / ".env"
    env_path.write_text("DEMO_PRODUCTION_HOSTNAME=demo.example.com\n", encoding="utf-8")
    monkeypatch.setattr(typer, "confirm", lambda *a, **k: True)
    result = sh._maybe_rewrite_env(
        scaffolded, "demo.example.com", "new.example.org", include_env=False, interactive=True
    )
    assert result is not None
    assert "new.example.org" in env_path.read_text(encoding="utf-8")


# --- git (status / commit), injected fake_runner ------------------------------------


def test_clean_tree_passes(fake_runner, tmp_path):
    sh._ensure_clean_tree(tmp_path, runner=fake_runner)
    assert fake_runner.calls == [["git", "status", "--porcelain"]]


def test_dirty_tree_raises(fake_runner, tmp_path):
    fake_runner.queue("git status", stdout=" M backend/app/main.py\n")
    with pytest.raises(DirtyWorkingTreeError):
        sh._ensure_clean_tree(tmp_path, runner=fake_runner)


def test_git_status_failure_raises_sane_cli_error(fake_runner, tmp_path):
    fake_runner.queue("git status", returncode=128, stderr="fatal: not a git repository")
    with pytest.raises(SaneCliError):
        sh._ensure_clean_tree(tmp_path, runner=fake_runner)


def test_commit_happy_path(fake_runner, tmp_path):
    sh._commit(tmp_path, "old.example.com", "new.example.com", runner=fake_runner)
    joined = [" ".join(call[:2]) for call in fake_runner.calls]
    assert joined == ["git add", "git commit"]
    assert "old.example.com -> new.example.com" in fake_runner.calls[-1][-1]


def test_commit_retries_with_identity(fake_runner, tmp_path):
    fake_runner.queue("git commit", returncode=1, stderr="who are you?")
    sh._commit(tmp_path, "old.example.com", "new.example.com", runner=fake_runner)
    last = fake_runner.calls[-1]
    assert "user.name=sane-cli" in last


def test_commit_add_failure_raises(fake_runner, tmp_path):
    fake_runner.queue("git add", returncode=1, stderr="nope")
    with pytest.raises(SaneCliError):
        sh._commit(tmp_path, "old.example.com", "new.example.com", runner=fake_runner)


def test_commit_failure_after_retry_raises(fake_runner, tmp_path):
    fake_runner.queue("git commit", returncode=1, stderr="who are you?")
    fake_runner.queue("git -c", returncode=1, stderr="still no")
    with pytest.raises(SaneCliError):
        sh._commit(tmp_path, "old.example.com", "new.example.com", runner=fake_runner)


# --- hostname validation -------------------------------------------------------------


def test_validate_new_hostname_rejects_bad_value():
    with pytest.raises(typer.BadParameter):
        sh._validate_new_hostname("NOT A HOST")


def test_validate_new_hostname_normalizes_case():
    assert sh._validate_new_hostname("New.Example.ORG") == "new.example.org"
