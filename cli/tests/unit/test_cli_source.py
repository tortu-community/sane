"""Where sane-cli came from (pin.sane_cli_source): the source bin/sane runs."""

from __future__ import annotations

import importlib.metadata
import json

import pytest

from sane_cli import pin
from sane_cli.pin import CliSource, sane_cli_source

COMMIT = "99d656da13d4c80e4594ffc57fae01c8754db7a2"
TAG_SPEC = "git+https://github.com/tortu-community/sane@cli/v2.0.0#subdirectory=cli"


def _direct_url(**overrides) -> str:
    data = {
        "url": "https://github.com/tortu-community/sane",
        "vcs_info": {"vcs": "git", "commit_id": COMMIT},
        "subdirectory": "cli",
    }
    data.update(overrides)
    return json.dumps(data)


def test_git_install_pins_the_recorded_commit():
    source = sane_cli_source("2.0.0", _direct_url())
    assert source == CliSource("https://github.com/tortu-community/sane", COMMIT)
    assert source.spec == f"git+https://github.com/tortu-community/sane@{COMMIT}#subdirectory=cli"


def test_a_fork_keeps_its_own_url():
    source = sane_cli_source("2.0.0", _direct_url(url="https://github.com/someone/sane"))
    assert source.git_url == "https://github.com/someone/sane"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        "[]",
        json.dumps({"url": "file:///home/user/sane/cli", "dir_info": {"editable": True}}),
        _direct_url(vcs_info={"vcs": "hg", "commit_id": COMMIT}),
        _direct_url(vcs_info={"vcs": "git", "commit_id": "main"}),
        _direct_url(vcs_info="git"),
        _direct_url(url='https://github.com/x/sane"; rm -rf ~; "'),
        _direct_url(url="ssh://git@github.com/tortu-community/sane"),
        _direct_url(url=None),
        _direct_url(subdirectory="core/backend"),
    ],
)
def test_anything_else_falls_back_to_the_cli_tag(raw):
    assert sane_cli_source("2.0.0", raw).spec == TAG_SPEC


def test_reads_the_installed_metadata(monkeypatch):
    class Dist:
        def read_text(self, name):
            assert name == "direct_url.json"
            return _direct_url()

    monkeypatch.setattr(importlib.metadata, "distribution", lambda name: Dist())
    assert sane_cli_source("2.0.0").ref == COMMIT


def test_no_installed_metadata_falls_back(monkeypatch):
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "distribution", missing)
    assert pin._installed_direct_url() is None
    assert sane_cli_source("2.0.0").spec == TAG_SPEC
