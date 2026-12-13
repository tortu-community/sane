"""Golden-file scaffold tests (T020): full-tree comparison vs committed fixtures.

Render with a fixed context (frozen timestamp/versions) and compare paths +
contents against tests/golden/fixtures/demo-app. Regenerate the fixtures
deliberately when templates change (see the module docstring in
sane_cli/scaffold/render.py) — a diff here is a contract change.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sane_cli import __version__
from sane_cli import manifest as manifest_mod
from sane_cli.pin import SANE_CORE_PIN
from sane_cli.scaffold.context import PIN_CONTEXT
from sane_cli.scaffold.render import render_tree

FIXTURES = Path(__file__).parent / "fixtures" / "demo-app"

CONTEXT = {
    "app_name": "demo-app",
    "app_prefix": "demo",
    "production_hostname": "demo.example.com",
    "env_prefix": "DEMO",
    "dev_hostname": "demo.localhost",
    "sane_core_version": "1.0.0",
    "sane_cli_version": "2.0.0",
    "scaffolded_at": "2026-07-03T12:00:00+00:00",
    "sane_cli_spec": "git+https://github.com/tortu-community/sane@cli/v2.0.0#subdirectory=cli",
    **PIN_CONTEXT,
}


@pytest.fixture(scope="module")
def rendered(tmp_path_factory) -> Path:
    dest = tmp_path_factory.mktemp("golden-render") / "demo-app"
    render_tree("app", dest, CONTEXT)
    render_tree("speckit", dest / ".specify", CONTEXT)
    return dest


def _relative_files(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()}


def test_rendered_tree_matches_fixture_paths(rendered):
    assert _relative_files(rendered) == _relative_files(FIXTURES)


def test_rendered_files_match_fixture_contents(rendered):
    mismatches = []
    for fixture_file in FIXTURES.rglob("*"):
        if not fixture_file.is_file():
            continue
        relative = fixture_file.relative_to(FIXTURES)
        if (rendered / relative).read_bytes() != fixture_file.read_bytes():
            mismatches.append(str(relative))
    assert mismatches == []


def test_canonical_s0002_tree_present(rendered):
    for required in (
        "backend/app",
        "backend/alembic/versions",
        "backend/tests",
        "backend/pyproject.toml",
        "frontend/app",
        "frontend/components",
        "frontend/package.json",
        ".env.example",
        "deploy",
        "scripts/with-secrets.sh",
        "scripts/secrets/run.py",
        "bin/sane",
        "docs",
        ".specify",
        "CHANGELOG.md",
        "README.md",
        "LICENSE",
    ):
        assert (rendered / required).exists(), f"missing {required}"


def test_manifest_five_field_shape(rendered):
    """SC-008: the manifest round-trips with exactly the five valid fields."""
    loaded, errors, unknown = manifest_mod.load(rendered / "backend" / "pyproject.toml")
    assert errors == []
    assert unknown == []
    assert loaded.to_dict() == {
        "sane_core_version": CONTEXT["sane_core_version"],
        "app_prefix": "demo",
        "production_hostname": "demo.example.com",
        "sane_cli_version": CONTEXT["sane_cli_version"],
        "scaffolded_at": "2026-07-03T12:00:00+00:00",
    }


def test_template_pin_matches_cli_pin():
    """The frozen golden context tracks pin.py + the CLI version."""
    assert CONTEXT["sane_core_version"] == SANE_CORE_PIN
    assert CONTEXT["sane_cli_version"] == __version__


def test_apache_license_and_notice(rendered):
    license_text = (rendered / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text.splitlines()[1] or license_text.lstrip().startswith(
        "Apache License"
    )
    assert "Version 2.0" in license_text
    notice = (rendered / "NOTICE").read_text(encoding="utf-8")
    assert "demo-app" in notice
    assert "A Sane Build" in notice


def test_app_constitution_installed(rendered):
    constitution = (rendered / ".specify" / "memory" / "constitution.md").read_text(
        encoding="utf-8"
    )
    assert "Sane App Constitution" in constitution
    # It must agree with the LICENSE the scaffold writes.
    assert "Apache License 2.0" in constitution
    assert "MIT" not in constitution


# H6: scaffolded apps are other people's projects; nothing from the maintainers'
# private governance, portfolio or org names may ride along.
_PRIVATE_MARKERS = (
    "Doug",
    "Daulton",
    "78V",
    "78 Ventures",
    "78.ventures",
    "tortu-brain",
    "Genbu",
    "Tortu-Apps",
    "Tortu-Tools",
    "Tortu-Sane",
    "Triage",
    "sane-dev/",
)


@pytest.mark.parametrize(
    "relative", [".specify/memory/constitution.md", "charter/demo-app-definition.yaml"]
)
def test_governance_files_carry_no_private_references(rendered, relative):
    text = (rendered / relative).read_text(encoding="utf-8")
    found = [marker for marker in _PRIVATE_MARKERS if marker.lower() in text.lower()]
    assert found == [], f"{relative} mentions {found}"


def test_gitignore_materialized_and_tailored(rendered):
    gitignore = (rendered / ".gitignore").read_text(encoding="utf-8")
    for entry in ("node_modules/", ".venv/", ".env", ".dev-certs/", ".next/"):
        assert entry in gitignore
    assert "verify-reports" in gitignore  # the do-not-ignore note


def test_migration_snapshot_present_and_linear(rendered):
    versions = rendered / "backend" / "alembic" / "versions"
    files = sorted(path.name for path in versions.glob("*.py"))
    assert files == [
        "20260419_1546_6412c203e301_initial_auth_schema.py",
        "20260419_2032_9b15aedb2b5b_add_registered_apps_table.py",
        "20260419_2227_3f3b48989332_add_themes_table.py",
    ]
    themes = (versions / files[2]).read_text(encoding="utf-8")
    assert "down_revision: str | Sequence[str] | None = '9b15aedb2b5b'" in themes


def test_frontend_landing_page_has_stable_prefix_marker(rendered):
    page = (rendered / "frontend" / "app" / "page.tsx").read_text(encoding="utf-8")
    assert 'data-sane-prefix="demo"' in page
    assert "A Sane Build" in page


def test_dev_compose_has_durable_named_volume_and_absolute_url(rendered):
    """Persistence standard: the dev-compose mounts a named volume at the absolute
    /data mount and sets an ABSOLUTE (four-slash) DATABASE_URL — never relative."""
    compose = (rendered / "deploy" / "docker-compose.dev.yml").read_text(encoding="utf-8")
    # named-volume mount at /data, declared under a top-level volumes: block.
    assert "- demo_db:/data" in compose
    assert "\nvolumes:\n" in compose
    assert "name: demo_db" in compose
    # absolute DATABASE_URL under the mount; the relative form is gone.
    assert "DEMO_DATABASE_URL: sqlite+aiosqlite:////data/demo.db" in compose
    assert "sqlite+aiosqlite:///./" not in compose


def _backend_environment(compose: str) -> dict[str, str]:
    """The backend service's map-form ``environment:`` block as {key: value}."""
    env: dict[str, str] = {}
    lines = compose.splitlines()
    start = lines.index("  backend:")
    in_env = False
    for line in lines[start + 1 :]:
        if line.startswith("  ") and not line.startswith("   "):
            break  # next service
        if line == "    environment:":
            in_env = True
            continue
        if in_env:
            if not line.startswith("      "):
                break
            key, _, value = line.strip().partition(": ")
            env[key] = value
    return env


@pytest.mark.parametrize("name", ["docker-compose.dev.yml", "docker-compose.prod.yml"])
def test_compose_passes_every_env_example_key_to_the_backend(rendered, name):
    """H2: compose only hands a container the keys under `environment:`, so every
    key the app reads from .env.example is listed; required secrets fail loudly."""
    from sane_cli.scaffold import secrets as secrets_mod

    template = secrets_mod.parse_template((rendered / ".env.example").read_text())
    env = _backend_environment((rendered / "deploy" / name).read_text())
    app_keys = [e for e in template if e.key not in secrets_mod.SETTINGS]
    assert app_keys, "template lists no app keys"
    for entry in app_keys:
        assert entry.key in env, f"{entry.key} not passed to the backend in {name}"
        if not entry.setting:
            marker = ":-" if entry.optional else ":?"
            assert env[entry.key].startswith("${" + entry.key + marker), (entry.key, name)
    # The runner's own switches stay on the host.
    assert not set(secrets_mod.SETTINGS) & set(env)
    # Both database URLs point at the durable /data mount.
    assert env["DATABASE_URL"] == "sqlite+aiosqlite:////data/demo.db"
    assert env["DEMO_DATABASE_URL"] == "sqlite+aiosqlite:////data/demo.db"


def test_prod_compose_mounts_durable_named_volume(rendered):
    """H2: prod keeps the SQLite database on a named volume across redeploys."""
    compose = (rendered / "deploy" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "- demo_db:/data" in compose
    assert "\nvolumes:\n" in compose
    assert "name: demo_db" in compose


def test_pyproject_carries_persistence_descriptor(rendered):
    """Persistence standard: the manifest carries a [tool.sane.persistence] block."""
    pyproject = (rendered / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.sane.persistence]" in pyproject
    assert 'mode = "durable-volume"' in pyproject
    assert 'mount = "/data"' in pyproject
    assert 'url_env = "DEMO_DATABASE_URL"' in pyproject


def test_env_example_and_config_default_to_absolute_url(rendered):
    """The absolute /data path is mirrored in env.example and config.py."""
    env_example = (rendered / ".env.example").read_text(encoding="utf-8")
    assert "sqlite+aiosqlite:////data/demo.db" in env_example
    assert "sqlite+aiosqlite:///./" not in env_example
    config = (rendered / "backend" / "app" / "config.py").read_text(encoding="utf-8")
    assert "sqlite+aiosqlite:////data/demo.db" in config
    assert "sqlite+aiosqlite:///./" not in config
