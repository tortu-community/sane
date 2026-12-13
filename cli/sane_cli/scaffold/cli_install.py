"""The opt-in last step of ``sane init``: install the ``sane`` command for the machine.

``sane init`` is meant to run once, straight from the repo, with nothing left
installed afterwards (``uvx --from "git+...#subdirectory=cli" sane init``).
Day to day, each app's ``bin/sane`` runs the sane-cli that made it. Some
people still want a ``sane`` command on their PATH, so the installer offers it
at the end, default no, and only when it would add something: the run is a
one-shot uvx run and no other ``sane`` is on the PATH.

The prior art is the installer-then-control-surface split of the Laravel
installer and ``artisan``, ``django-admin startproject`` and ``manage.py``,
and ``create-next-app`` and the project's own ``next``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from sane_cli.pin import CliSource
from sane_cli.scaffold.installer import Runner, default_runner

#: How long the install may take before it's abandoned (a clone plus a build).
INSTALL_TIMEOUT = 600

EXPLANATION = (
    "Day to day, [bold]bin/sane[/bold] in the app runs its own version of the sane "
    "command (doctor, upgrade, set-hostname, new-plugin), so nothing else needs "
    "installing. If you'd like a [bold]sane[/bold] command for your whole machine "
    "too, it can be installed now with uv tool install."
)
QUESTION = "Install the sane command on this machine?"


def uv_cache_dir(runner: Runner = default_runner) -> Path | None:
    """uv's cache folder, where uvx keeps one-shot environments; None if unknown."""
    configured = os.environ.get("UV_CACHE_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    try:
        result = runner(["uv", "cache", "dir"], timeout=30)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if getattr(result, "returncode", 1) != 0:
        return None
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    if not lines:
        return None
    return Path(lines[-1]).expanduser().resolve()


def _inside(path: Path, folder: Path | None) -> bool:
    return folder is not None and path.resolve().is_relative_to(folder)


def running_one_shot(cache_dir: Path | None, prefix: str = sys.prefix) -> bool:
    """True when this sane-cli runs from a uvx one-shot environment (uv's cache)."""
    return _inside(Path(prefix), cache_dir)


def sane_on_path(cache_dir: Path | None, which: Callable[[str], str | None] = shutil.which) -> bool:
    """True when a lasting ``sane`` command is on the PATH (not a uvx one-shot)."""
    found = which("sane")
    return found is not None and not _inside(Path(found), cache_dir)


def should_offer(
    *,
    runner: Runner = default_runner,
    which: Callable[[str], str | None] = shutil.which,
    prefix: str = sys.prefix,
) -> bool:
    """Offer the install only from a one-shot run, with no other ``sane`` around."""
    cache_dir = uv_cache_dir(runner)
    return running_one_shot(cache_dir, prefix) and not sane_on_path(cache_dir, which)


def install_command(source: CliSource) -> list[str]:
    """The command that installs this exact sane-cli for the machine."""
    return ["uv", "tool", "install", source.spec]


def install(source: CliSource, runner: Runner = default_runner) -> tuple[bool, str]:
    """Run the install. Returns (ok, detail); a failure never undoes the app."""
    args = install_command(source)
    try:
        result = runner(args, timeout=INSTALL_TIMEOUT)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return False, str(exc)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        return False, detail[-1] if detail else f"exit {result.returncode}"
    return True, ""
