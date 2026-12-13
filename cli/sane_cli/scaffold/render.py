"""Template-tree renderer: Jinja2 StrictUndefined over packaged data (R1/R2).

Rules:
- Files with a ``.j2`` suffix are rendered with the scaffold context; the
  suffix is stripped. Unknown variables fail loudly (StrictUndefined).
- All other files are copied byte-identical (never scanned for delimiters).
- Path segments named ``dot.<rest>`` become ``.<rest>`` (packaging-inert
  dotfiles: ``dot.gitignore`` -> ``.gitignore``).
- Path segments may be templated (``{{app_name}}``-style directory names).
- Rendered ``*.sh`` files, and every file under a top-level ``bin/``, are
  marked executable.
"""

from __future__ import annotations

import importlib.resources
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jinja2

from sane_cli.errors import ScaffoldError

TEMPLATE_PACKAGE = "sane_cli"
TEMPLATE_SUFFIX = ".j2"
DOT_PREFIX = "dot."


class RenderError(ScaffoldError):
    """A template failed to render — Stage A failure, staging is discarded."""

    def __init__(self, template: str, message: str) -> None:
        super().__init__(
            "render",
            f"Template {template!r} failed to render: {message}",
            remedy="This is a sane-cli template bug — report it upstream.",
        )


def _environment() -> jinja2.Environment:
    # autoescape stays off: the templates are source files (Python, TypeScript,
    # TOML, Markdown, shell) written to disk, never HTML served to a browser,
    # and escaping would corrupt them (.semgrep/xss.yml).
    return jinja2.Environment(  # nosemgrep: sane-xss-jinja2-autoescape-off
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
        autoescape=False,
    )


def template_root(name: str):
    """The packaged template tree ``sane_cli/templates/<name>`` (importlib.resources)."""
    return importlib.resources.files(TEMPLATE_PACKAGE) / "templates" / name


def _iter_files(root, prefix: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    for entry in sorted(root.iterdir(), key=lambda e: e.name):
        if entry.is_dir():
            yield from _iter_files(entry, (*prefix, entry.name))
        else:
            yield (*prefix, entry.name), entry


def _dest_segment(segment: str, env: jinja2.Environment, context: dict[str, Any]) -> str:
    if segment.startswith(DOT_PREFIX):
        segment = "." + segment[len(DOT_PREFIX) :]
    if "{{" in segment:
        segment = env.from_string(segment).render(**context)
    return segment


def render_tree(tree_name: str, dest: Path, context: dict[str, Any]) -> list[Path]:
    """Render packaged template tree *tree_name* into *dest*; return written paths."""
    env = _environment()
    root = template_root(tree_name)
    dest_root = dest.resolve()
    written: list[Path] = []
    for rel_parts, entry in _iter_files(root):
        template_id = f"{tree_name}/{'/'.join(rel_parts)}"
        try:
            dest_parts = [_dest_segment(part, env, context) for part in rel_parts]
        except jinja2.TemplateError as exc:
            raise RenderError(template_id, f"path segment: {exc}") from exc

        is_template = dest_parts[-1].endswith(TEMPLATE_SUFFIX)
        if is_template:
            dest_parts[-1] = dest_parts[-1][: -len(TEMPLATE_SUFFIX)]
        target = dest.joinpath(*dest_parts)
        # A rendered path segment (e.g. {{app_name}}) must never escape *dest*:
        # '..' or an absolute segment would write outside the scaffold.
        if not target.resolve().is_relative_to(dest_root):
            raise RenderError(template_id, f"rendered path {target} escapes {dest}")
        target.parent.mkdir(parents=True, exist_ok=True)

        if is_template:
            source = entry.read_text(encoding="utf-8")
            try:
                rendered = env.from_string(source).render(**context)
            except jinja2.TemplateError as exc:
                raise RenderError(template_id, str(exc)) from exc
            target.write_text(rendered, encoding="utf-8")
        else:
            target.write_bytes(entry.read_bytes())

        if target.suffix == ".sh" or (len(dest_parts) > 1 and dest_parts[0] == "bin"):
            target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        written.append(target)
    return written
