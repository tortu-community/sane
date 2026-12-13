"""The sane-core version this sane-cli release scaffolds (research R2/R6).

The scaffold template set — including the foundational Alembic migration
snapshot — targets exactly this sane-core release. Bumped once per
sane-cli release as part of the "bump the pin" task; never mutated at
runtime (Constitution III / FR-003).

sane-core lives in the Sane monorepo: each release is tagged
``core/v<X.Y.Z>`` and the installable package sits under ``core/backend``.

The same module says where sane-cli itself comes from (:func:`sane_cli_source`),
so an app's ``bin/sane`` and the opt-in install at the end of ``sane init``
run the very sane-cli that made the app.
"""

from __future__ import annotations

import importlib.metadata
import json
import re
from dataclasses import dataclass

SANE_CORE_PIN = "1.0.0"

SANE_CORE_REPO = "tortu-community/sane"
SANE_CORE_GIT_URL = "https://github.com/tortu-community/sane"
#: Monorepo tags are per component; sane-core's are ``core/v<X.Y.Z>``.
SANE_CORE_TAG_PREFIX = "core/v"
#: Where the sane-core package lives inside the monorepo.
SANE_CORE_SUBDIR = "core/backend"


def sane_core_tag(version: str) -> str:
    """The git tag of sane-core *version* (``1.2.3`` -> ``core/v1.2.3``)."""
    return f"{SANE_CORE_TAG_PREFIX}{version}"


def version_from_tag(tag: object) -> str | None:
    """The version in a sane-core tag, or None for any other component's tag.

    ``core/v1.2.3`` -> ``1.2.3``; ``cli/v2.0.0``, ``v1.2.3`` -> None.
    """
    tag = str(tag or "")
    if not tag.startswith(SANE_CORE_TAG_PREFIX):
        return None
    return tag[len(SANE_CORE_TAG_PREFIX) :]


def sane_core_pip_spec(version: str) -> str:
    """A PEP 508 requirement installing sane-core *version* from the monorepo."""
    return (
        f"sane-core @ git+{SANE_CORE_GIT_URL}@{sane_core_tag(version)}"
        f"#subdirectory={SANE_CORE_SUBDIR}"
    )


#: sane-cli's own tags are ``cli/v<X.Y.Z>``; the package sits under ``cli``.
SANE_CLI_DIST = "sane-cli"
SANE_CLI_TAG_PREFIX = "cli/v"
SANE_CLI_SUBDIR = "cli"

# What may come out of direct_url.json and land in bin/sane, a shell script:
# a full commit id, and a plain https URL with no quoting characters in it.
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_GIT_URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+(?::[0-9]+)?(?:/[A-Za-z0-9._~-]+)+$")


@dataclass(frozen=True)
class CliSource:
    """A git source for sane-cli: the repo URL and the tag or commit to use."""

    git_url: str
    ref: str

    @property
    def spec(self) -> str:
        """The uv/pip source string (``git+<url>@<ref>#subdirectory=cli``)."""
        return f"git+{self.git_url}@{self.ref}#subdirectory={SANE_CLI_SUBDIR}"


def _installed_direct_url() -> str | None:
    """sane-cli's PEP 610 ``direct_url.json``, if this install recorded one."""
    try:
        return importlib.metadata.distribution(SANE_CLI_DIST).read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        return None


def sane_cli_source(version: str, direct_url: str | None = None) -> CliSource:
    """Where this sane-cli came from, as a source that installs the same code.

    A git install (``uvx --from git+...``, ``uv tool install git+...``,
    ``pipx install git+...``) records the exact commit in ``direct_url.json``
    (PEP 610), and that commit is used. Anything else (a local checkout, a
    wheel) falls back to the ``cli/v<version>`` tag in the Sane monorepo.
    """
    raw = direct_url if direct_url is not None else _installed_direct_url()
    fallback = CliSource(SANE_CORE_GIT_URL, f"{SANE_CLI_TAG_PREFIX}{version}")
    if not raw:
        return fallback
    try:
        data = json.loads(raw)
    except ValueError:
        return fallback
    if not isinstance(data, dict):
        return fallback
    vcs = data.get("vcs_info")
    url = data.get("url")
    if not isinstance(vcs, dict) or not isinstance(url, str):
        return fallback
    commit = vcs.get("commit_id")
    if (
        vcs.get("vcs") != "git"
        or not isinstance(commit, str)
        or not _COMMIT_RE.fullmatch(commit)
        or not _GIT_URL_RE.fullmatch(url)
        or data.get("subdirectory") != SANE_CLI_SUBDIR
    ):
        return fallback
    return CliSource(url, commit)
