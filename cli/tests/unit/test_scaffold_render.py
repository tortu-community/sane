"""Renderer tests: .j2 render, byte-copy, dot.* rename, StrictUndefined (T009)."""

from __future__ import annotations

import os

import pytest

from sane_cli.scaffold import render
from sane_cli.scaffold.context import PIN_CONTEXT
from sane_cli.scaffold.render import RenderError, render_tree

CONTEXT = {
    "app_name": "demoapp",
    "app_prefix": "demo",
    "production_hostname": "demo.example.com",
    "env_prefix": "DEMO",
    "dev_hostname": "demo.localhost",
    "sane_core_version": "0.1.0",
    "sane_cli_version": "0.1.0",
    "scaffolded_at": "2026-07-03T12:00:00+00:00",
    "sane_cli_spec": "git+https://github.com/tortu-community/sane@cli/v2.0.0#subdirectory=cli",
    **PIN_CONTEXT,
}


@pytest.fixture
def fake_templates(tmp_path, monkeypatch):
    """Point the renderer at a temp template tree."""
    root = tmp_path / "faketpl" / "app"
    root.mkdir(parents=True)
    monkeypatch.setattr(render, "template_root", lambda name: tmp_path / "faketpl" / name)
    return root


def test_j2_files_rendered_with_context(fake_templates, tmp_path):
    (fake_templates / "hello.txt.j2").write_text("prefix={{ app_prefix }}", encoding="utf-8")
    dest = tmp_path / "out"
    render_tree("app", dest, CONTEXT)
    assert (dest / "hello.txt").read_text(encoding="utf-8") == "prefix=demo"
    assert not (dest / "hello.txt.j2").exists()


def test_non_j2_files_copied_byte_identical(fake_templates, tmp_path):
    payload = b"raw {{ not_a_variable }} \x00\xff bytes"
    (fake_templates / "binary.dat").write_bytes(payload)
    dest = tmp_path / "out"
    render_tree("app", dest, CONTEXT)
    assert (dest / "binary.dat").read_bytes() == payload


def test_dot_prefix_renames(fake_templates, tmp_path):
    (fake_templates / "dot.gitignore").write_text("node_modules/\n", encoding="utf-8")
    (fake_templates / "dot.specify").mkdir()
    (fake_templates / "dot.specify" / "x.md").write_text("x", encoding="utf-8")
    dest = tmp_path / "out"
    render_tree("app", dest, CONTEXT)
    assert (dest / ".gitignore").is_file()
    assert (dest / ".specify" / "x.md").is_file()


def test_templated_path_segments(fake_templates, tmp_path):
    nested = fake_templates / "{{ app_prefix }}-dir"
    nested.mkdir()
    (nested / "{{ app_name }}.txt.j2").write_text("hi {{ app_prefix }}", encoding="utf-8")
    dest = tmp_path / "out"
    render_tree("app", dest, CONTEXT)
    assert (dest / "demo-dir" / "demoapp.txt").read_text(encoding="utf-8") == "hi demo"


def test_unknown_variable_fails_loudly(fake_templates, tmp_path):
    (fake_templates / "bad.txt.j2").write_text("{{ no_such_variable }}", encoding="utf-8")
    with pytest.raises(RenderError) as excinfo:
        render_tree("app", tmp_path / "out", CONTEXT)
    assert "bad.txt.j2" in str(excinfo.value)


@pytest.mark.parametrize("bad_name", ["../../escaped", "/abs/escaped"])
def test_rendered_path_may_not_escape_dest(fake_templates, tmp_path, bad_name):
    """H5: a templated path segment must never write outside the destination."""
    (fake_templates / "{{app_name}}-definition.yaml.j2").write_text("x", encoding="utf-8")
    dest = tmp_path / "work" / "out"
    with pytest.raises(RenderError, match="escapes"):
        render_tree("app", dest, {**CONTEXT, "app_name": bad_name})
    assert not list(tmp_path.rglob("escaped-definition.yaml"))


def test_sh_files_marked_executable(fake_templates, tmp_path):
    (fake_templates / "run.sh.j2").write_text(
        "#!/bin/bash\necho {{ app_prefix }}\n", encoding="utf-8"
    )
    dest = tmp_path / "out"
    render_tree("app", dest, CONTEXT)
    assert os.access(dest / "run.sh", os.X_OK)


def test_packaged_app_tree_renders_completely(tmp_path):
    """The real shipped template set renders with the standard context."""
    dest = tmp_path / "rendered"
    written = render_tree("app", dest, CONTEXT)
    assert written  # non-empty
    manifest_text = (dest / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    assert 'app_prefix = "demo"' in manifest_text
    assert "sane-core==0.1.0" in manifest_text
    assert (dest / ".gitignore").is_file()
    assert (dest / "LICENSE").read_text(encoding="utf-8").lstrip().startswith("Apache License")
    page = (dest / "frontend" / "app" / "page.tsx").read_text(encoding="utf-8")
    assert 'data-sane-prefix="demo"' in page


def test_packaged_speckit_tree_renders(tmp_path):
    dest = tmp_path / "spec"
    render_tree("speckit", dest, CONTEXT)
    assert (dest / "memory" / "constitution.md").is_file()
    assert (dest / "extensions.yml").is_file()
    assert (dest / "templates" / "spec-template.md").is_file()
