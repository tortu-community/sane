"""The opt-in machine-wide install at the end of sane init (scaffold/cli_install.py)."""

from __future__ import annotations

import subprocess

import pytest

from sane_cli.pin import CliSource
from sane_cli.scaffold import cli_install

SOURCE = CliSource("https://github.com/tortu-community/sane", "cli/v2.0.0")


def _runner(returncode=0, stdout="", stderr="", raises=None):
    calls = []

    def run(args, **kwargs):
        calls.append((list(args), kwargs))
        if raises is not None:
            raise raises
        return subprocess.CompletedProcess(list(args), returncode, stdout, stderr)

    run.calls = calls
    return run


def test_cache_dir_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path))
    assert cli_install.uv_cache_dir(_runner(raises=AssertionError("not called"))) == tmp_path


def test_cache_dir_from_uv(monkeypatch, tmp_path):
    monkeypatch.delenv("UV_CACHE_DIR", raising=False)
    run = _runner(stdout=f"warning: something\n{tmp_path}\n")
    assert cli_install.uv_cache_dir(run) == tmp_path
    assert run.calls[0][0] == ["uv", "cache", "dir"]


@pytest.mark.parametrize(
    "run",
    [
        _runner(returncode=2),
        _runner(stdout="   \n"),
        _runner(raises=FileNotFoundError("uv")),
        _runner(raises=subprocess.TimeoutExpired("uv", 30)),
    ],
)
def test_cache_dir_unknown(monkeypatch, run):
    monkeypatch.delenv("UV_CACHE_DIR", raising=False)
    assert cli_install.uv_cache_dir(run) is None


def test_one_shot_means_running_from_uvs_cache(tmp_path):
    cache = tmp_path / "cache"
    assert cli_install.running_one_shot(cache, str(cache / "archive-v0" / "abc"))
    assert not cli_install.running_one_shot(cache, str(tmp_path / "tools" / "sane-cli"))
    assert not cli_install.running_one_shot(None, str(cache / "archive-v0" / "abc"))


def test_sane_on_path_ignores_one_shot_copies(tmp_path):
    cache = tmp_path / "cache"
    assert not cli_install.sane_on_path(cache, lambda name: None)
    assert not cli_install.sane_on_path(cache, lambda name: str(cache / "x" / "bin" / "sane"))
    assert cli_install.sane_on_path(cache, lambda name: str(tmp_path / "bin" / "sane"))


def test_should_offer_only_from_a_one_shot_run_without_another_sane(monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    monkeypatch.setenv("UV_CACHE_DIR", str(cache))
    one_shot = str(cache / "archive-v0" / "abc")
    nothing = lambda name: None  # noqa: E731
    installed = lambda name: str(tmp_path / ".local" / "bin" / "sane")  # noqa: E731
    assert cli_install.should_offer(which=nothing, prefix=one_shot)
    assert not cli_install.should_offer(which=installed, prefix=one_shot)
    assert not cli_install.should_offer(which=nothing, prefix=str(tmp_path / "venv"))


def test_install_runs_uv_tool_install_with_the_exact_source():
    run = _runner()
    assert cli_install.install(SOURCE, run) == (True, "")
    args, kwargs = run.calls[0]
    assert args == ["uv", "tool", "install", SOURCE.spec]
    assert kwargs["timeout"] == cli_install.INSTALL_TIMEOUT


@pytest.mark.parametrize(
    ("run", "detail"),
    [
        (_runner(returncode=1, stderr="resolving\nerror: no such tag\n"), "error: no such tag"),
        (_runner(returncode=1, stdout="only stdout"), "only stdout"),
        (_runner(returncode=3), "exit 3"),
        (_runner(raises=FileNotFoundError("uv not found")), "uv not found"),
    ],
)
def test_install_failure_reports_the_last_line(run, detail):
    assert cli_install.install(SOURCE, run) == (False, detail)


def test_install_command_matches_the_source():
    assert cli_install.install_command(SOURCE) == ["uv", "tool", "install", SOURCE.spec]
