"""CLI contract tests for init (T021) — installer/devserver/smoke stubbed."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from sane_cli.cli import app
from sane_cli.commands.init import resolve_scaffold_target
from sane_cli.errors import ScaffoldError
from sane_cli.scaffold.devserver import DevServerResult
from tests.conftest import combined_output

runner = CliRunner()


@pytest.fixture
def stubbed_phases(monkeypatch):
    """Stub every effectful phase; record which ran."""
    ran: list[str] = []
    monkeypatch.setattr(
        "sane_cli.scaffold.installer.preflight", lambda which=None: {"mkcert": False}
    )
    monkeypatch.setattr(
        "sane_cli.scaffold.installer.git_init",
        lambda target, ctx, runner=None: ran.append("git-init"),
    )
    monkeypatch.setattr(
        "sane_cli.scaffold.installer.uv_sync",
        lambda target, runner=None: ran.append("uv-sync"),
    )
    monkeypatch.setattr(
        "sane_cli.scaffold.installer.pnpm_install",
        lambda target, runner=None: ran.append("pnpm-install"),
    )
    monkeypatch.setattr(
        "sane_cli.scaffold.devserver.configure",
        lambda target, prefix, has_mkcert, runner=None: (
            ran.append("dev-server"),
            DevServerResult(https=False, notice="HTTP fallback for tests"),
        )[1],
    )
    monkeypatch.setattr(
        "sane_cli.scaffold.smoke.run_smoke",
        lambda target, prefix, **kwargs: ran.append("smoke"),
    )
    # The opt-in machine-wide install: never offered or run unless a test says so.
    monkeypatch.setattr("sane_cli.scaffold.cli_install.should_offer", lambda **kwargs: False)
    monkeypatch.setattr(
        "sane_cli.scaffold.cli_install.install",
        lambda source, runner=None: (ran.append(f"install {source.spec}"), (True, ""))[1],
    )
    return ran


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_non_interactive_success(stubbed_phases, workdir):
    result = runner.invoke(
        app,
        [
            "init",
            "demoapp",
            "--prefix",
            "demo",
            "--hostname",
            "demo.example.com",
            "--secrets",
            "env",
        ],
    )
    assert result.exit_code == 0, combined_output(result)
    target = workdir / "demoapp"
    assert (target / "backend" / "pyproject.toml").is_file()
    assert (target / ".specify" / "memory" / "constitution.md").is_file()
    assert (target / ".gitignore").is_file()
    assert stubbed_phases == ["git-init", "uv-sync", "pnpm-install", "dev-server", "smoke"]
    output = combined_output(result)
    assert "Scaffold complete" in output
    assert "demo.example.com" in output
    assert "bin/sane doctor" in output
    wrapper = target / "bin" / "sane"
    assert wrapper.is_file()
    assert wrapper.stat().st_mode & 0o111


def test_prompt_flow_with_defaults(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    # Directory name "demoapp" validates as a prefix -> offered as default (accept
    # with blank line), then the hostname answer, then the secrets choice (1 = a
    # .env file, then y to keep keys in plain text), Enter for no AI, and Enter
    # for each of the three generated keys.
    result = runner.invoke(app, ["init", "demoapp"], input="\ndemo.example.com\n1\ny\n\n\n\n\n")
    assert result.exit_code == 0, combined_output(result)
    assert "App prefix" in result.output
    assert "Production hostname" in result.output
    manifest = (workdir / "demoapp" / "backend" / "pyproject.toml").read_text()
    assert 'app_prefix = "demoapp"' in manifest


def test_prompt_invalid_value_reprompts_with_rule(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    result = runner.invoke(
        app,
        ["init", "demoapp"],
        input="BAD PREFIX\ndemo\nNOT A HOST\ndemo.example.com\n1\ny\n\n\n\n\n",
    )
    assert result.exit_code == 0, combined_output(result)
    assert "Invalid app prefix" in result.output
    assert "Invalid production hostname" in result.output


def test_non_tty_missing_option_is_usage_error(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "0")
    result = runner.invoke(app, ["init", "demoapp", "--prefix", "demo"])
    assert result.exit_code == 2
    assert "--hostname" in combined_output(result)
    assert not (workdir / "demoapp").exists()

    result = runner.invoke(app, ["init", "demoapp", "--hostname", "demo.example.com"])
    assert result.exit_code == 2
    assert "--prefix" in combined_output(result)


def test_invalid_option_values_are_usage_errors(stubbed_phases, workdir):
    result = runner.invoke(
        app, ["init", "demoapp", "--prefix", "NOPE", "--hostname", "demo.example.com"]
    )
    assert result.exit_code == 2
    assert not (workdir / "demoapp").exists()

    result = runner.invoke(app, ["init", "demoapp", "--prefix", "demo", "--hostname", "localhost"])
    assert result.exit_code == 2


def test_non_empty_target_refused_before_prompting(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    busy = workdir / "busy"
    busy.mkdir()
    (busy / "keep.txt").write_text("mine")
    result = runner.invoke(app, ["init", "busy"], input="demo\ndemo.example.com\n")
    assert result.exit_code == 1
    assert "App prefix" not in result.output  # refused before prompting
    assert (busy / "keep.txt").read_text() == "mine"


def test_staging_residue_refused_with_instructions(stubbed_phases, workdir):
    (workdir / ".demoapp.sane-staging-cafe").mkdir()
    result = runner.invoke(
        app,
        [
            "init",
            "demoapp",
            "--prefix",
            "demo",
            "--hostname",
            "demo.example.com",
            "--secrets",
            "env",
        ],
    )
    assert result.exit_code == 1
    assert "sane-staging" in combined_output(result)


def test_phase_failure_exits_1_and_leaves_empty_dir(stubbed_phases, workdir, monkeypatch):
    def failing_uv(target, runner=None):
        raise ScaffoldError("install-backend", "network down", remedy="reconnect")

    monkeypatch.setattr("sane_cli.scaffold.installer.uv_sync", failing_uv)
    result = runner.invoke(
        app,
        [
            "init",
            "demoapp",
            "--prefix",
            "demo",
            "--hostname",
            "demo.example.com",
            "--secrets",
            "env",
        ],
    )
    assert result.exit_code == 1
    output = combined_output(result)
    assert "install-backend" in output
    target = workdir / "demoapp"
    assert not target.exists() or list(target.iterdir()) == []
    assert list(workdir.glob(".demoapp.sane-staging-*")) == []


def test_preflight_failure_writes_nothing(workdir, monkeypatch):
    from sane_cli.errors import PreflightError

    def failing_preflight(which=None):
        raise PreflightError("Required tool(s) missing from PATH: pnpm.", remedy="install pnpm")

    monkeypatch.setattr("sane_cli.scaffold.installer.preflight", failing_preflight)
    result = runner.invoke(
        app,
        [
            "init",
            "demoapp",
            "--prefix",
            "demo",
            "--hostname",
            "demo.example.com",
            "--secrets",
            "env",
        ],
    )
    assert result.exit_code == 1
    assert "pnpm" in combined_output(result)
    assert not (workdir / "demoapp").exists()


@pytest.mark.parametrize(
    "bad_name",
    ["../../escaped", "/tmp/escaped", '$(touch "pwned")', 'demo"; import os', "a\nb"],
)
def test_bad_app_name_is_usage_error_and_writes_nothing(stubbed_phases, workdir, bad_name):
    """H5: --name feeds charter/<name>-definition.yaml and shell/Python/TS/TOML/YAML."""
    result = runner.invoke(
        app,
        ["init", "demoapp", "--name", bad_name, "--prefix", "demo"]
        + ["--hostname", "demo.example.com"],
    )
    assert result.exit_code == 2, combined_output(result)
    assert "Invalid app name" in combined_output(result)
    assert stubbed_phases == []
    assert list(workdir.iterdir()) == []
    assert not list(workdir.parent.rglob("escaped-definition.yaml"))


def test_bad_directory_basename_points_at_name_option(stubbed_phases, workdir):
    result = runner.invoke(
        app, ["init", "my$app", "--prefix", "demo", "--hostname", "demo.example.com"]
    )
    assert result.exit_code == 2
    assert "--name" in combined_output(result)
    assert not (workdir / "my$app").exists()


def test_hostname_is_normalized_to_lowercase(stubbed_phases, workdir):
    result = runner.invoke(
        app,
        [
            "init",
            "demoapp",
            "--prefix",
            "demo",
            "--hostname",
            "Demo.Example.COM",
            "--secrets",
            "env",
        ],
    )
    assert result.exit_code == 0
    manifest = (workdir / "demoapp" / "backend" / "pyproject.toml").read_text()
    assert 'production_hostname = "demo.example.com"' in manifest


def test_manifest_matches_context_after_success(stubbed_phases, workdir):
    from sane_cli import __version__
    from sane_cli import manifest as manifest_mod

    runner.invoke(
        app,
        [
            "init",
            "demoapp",
            "--prefix",
            "demo",
            "--hostname",
            "demo.example.com",
            "--secrets",
            "env",
        ],
    )
    loaded, errors, unknown = manifest_mod.load(workdir / "demoapp" / "backend" / "pyproject.toml")
    assert errors == [] and unknown == []
    assert loaded.sane_cli_version == __version__  # SC-008 provenance


# --- Monorepo-safe placement (roadmap sane-cli/#524) --------------------------


def test_resolve_scaffold_target_nests_websites_container_under_sane_slug():
    """A websites/<subdomain> container gets the sane/ app slug appended."""
    assert resolve_scaffold_target(Path("repo/websites/prime")) == Path("repo/websites/prime/sane")
    assert resolve_scaffold_target(Path("repo/websites/demo")) == Path("repo/websites/demo/sane")


def test_resolve_scaffold_target_leaves_standalone_and_nested_unchanged():
    """Standalone repos and already-slugged targets render at their own root."""
    assert resolve_scaffold_target(Path("myapp")) == Path("myapp")
    # Already nested one level below the container: parent is 'prime', not 'websites'.
    assert resolve_scaffold_target(Path("repo/websites/prime/sane")) == Path(
        "repo/websites/prime/sane"
    )
    assert resolve_scaffold_target(Path("repo/websites/prime/poc")) == Path(
        "repo/websites/prime/poc"
    )


def test_monorepo_container_target_lands_under_sane_slug_not_flattened(stubbed_phases, workdir):
    """`init <repo>/websites/prime` nests the tree at websites/prime/sane/ (#524).

    Regression guard for the strip-and-flatten that put careerforge's backend/
    frontend directly in websites/prime/ instead of websites/prime/sane/.
    """
    result = runner.invoke(
        app,
        [
            "init",
            "repo/websites/prime",
            "--name",
            "careerforge",
            "--prefix",
            "cf",
            "--hostname",
            "cf.example.com",
            "--secrets",
            "env",
        ],
    )
    assert result.exit_code == 0, combined_output(result)
    nested = workdir / "repo" / "websites" / "prime" / "sane"
    assert (nested / "backend" / "pyproject.toml").is_file()
    assert (nested / "frontend" / "package.json").is_file()
    # The flatten is gone: nothing lands directly in the container.
    assert not (workdir / "repo" / "websites" / "prime" / "backend").exists()
    # --name drives the app name in scaffolded files, not the container basename.
    notice = (nested / "NOTICE").read_text()
    assert "careerforge" in notice


def test_monorepo_container_allows_preexisting_stub_in_container(stubbed_phases, workdir):
    """websites/prime may already hold a README stub; only the sane/ slug must be free."""
    container = workdir / "repo" / "websites" / "prime"
    container.mkdir(parents=True)
    (container / "README.md").write_text("stub")
    result = runner.invoke(
        app,
        [
            "init",
            "repo/websites/prime",
            "--prefix",
            "cf",
            "--hostname",
            "cf.example.com",
            "--secrets",
            "env",
        ],
    )
    assert result.exit_code == 0, combined_output(result)
    assert (container / "sane" / "backend" / "pyproject.toml").is_file()
    assert (container / "README.md").read_text() == "stub"  # untouched


# --- secrets -----------------------------------------------------------------------


def _env_values(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.split(" #")[0].strip()
    return values


def test_non_interactive_writes_env_with_generated_keys(stubbed_phases, workdir):
    result = runner.invoke(
        app,
        [
            "init",
            "demoapp",
            "--prefix",
            "demo",
            "--hostname",
            "demo.example.com",
            "--secrets",
            "env",
        ],
    )
    assert result.exit_code == 0, combined_output(result)
    target = workdir / "demoapp"
    assert (target / ".env.example").is_file()
    env = target / ".env"
    assert env.stat().st_mode & 0o777 == 0o600
    values = _env_values(env)
    assert values["SECRETS_PROVIDER"] == "env"
    assert values["SECRETS_APP"] == "demo"
    assert len(values["SECRET_KEY"]) == 64
    assert len(values["CONNECTIONS_MASTER_KEY"]) == 44  # Fernet key, generated
    assert len(values["DEMO_SECRET_KEY"]) == 64
    # The template itself never gets a secret value.
    assert _env_values(target / ".env.example")["SECRET_KEY"] == ""


def test_smoke_gets_generated_keys_that_match_env(stubbed_phases, workdir, monkeypatch):
    """H1: the smoke boots the backend before .env exists, and sane-core needs
    SECRET_KEY at import: the smoke gets the generated keys, and .env the same."""
    seen: dict = {}

    def fake_smoke(target, prefix, **kwargs):
        assert not (target / ".env").exists()  # secrets setup comes later
        seen.update(kwargs.get("backend_env") or {})

    monkeypatch.setattr("sane_cli.scaffold.smoke.run_smoke", fake_smoke)
    result = runner.invoke(
        app,
        [
            "init",
            "demoapp",
            "--prefix",
            "demo",
            "--hostname",
            "demo.example.com",
            "--secrets",
            "env",
        ],
    )
    assert result.exit_code == 0, combined_output(result)
    assert len(seen["SECRET_KEY"]) == 64
    assert len(seen["DEMO_SECRET_KEY"]) == 64
    values = _env_values(workdir / "demoapp" / ".env")
    assert values["SECRET_KEY"] == seen["SECRET_KEY"]
    assert values["DEMO_SECRET_KEY"] == seen["DEMO_SECRET_KEY"]


def test_prompt_secrets_typed_value_is_kept_and_hidden(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    result = runner.invoke(
        app, ["init", "demoapp"], input="demo\ndemo.example.com\n1\ny\n\ntyped-app-key\n\n\n"
    )
    assert result.exit_code == 0, combined_output(result)
    assert "Where will this app's secrets live?" in combined_output(result)
    assert "typed-app-key" not in result.output
    values = _env_values(workdir / "demoapp" / ".env")
    assert values["DEMO_SECRET_KEY"] == "typed-app-key"
    assert len(values["SECRET_KEY"]) == 64


def test_onepassword_writes_switch_only(stubbed_phases, workdir):
    result = runner.invoke(
        app,
        [
            "init",
            "demoapp",
            "--prefix",
            "demo",
            "--hostname",
            "demo.example.com",
            "--secrets",
            "1password",
            "--op-vault",
            "vault123",
        ],
    )
    assert result.exit_code == 0, combined_output(result)
    values = _env_values(workdir / "demoapp" / ".env")
    assert values["SECRETS_PROVIDER"] == "1password"
    assert values["OP_VAULT"] == "vault123"
    assert values["SECRET_KEY"] == ""
    output = combined_output(result)
    assert "demo-dev-secret-key" in output
    assert "demo-dev-demo-secret-key" in output


def test_onepassword_without_vault_is_usage_error(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "0")
    result = runner.invoke(
        app,
        ["init", "demoapp", "--prefix", "demo", "--hostname", "demo.example.com"]
        + ["--secrets", "1password"],
    )
    assert result.exit_code == 2
    assert "--op-vault" in combined_output(result)
    assert not (workdir / "demoapp").exists()


def test_unknown_secrets_provider_is_usage_error(stubbed_phases, workdir):
    result = runner.invoke(
        app,
        ["init", "demoapp", "--prefix", "demo", "--hostname", "demo.example.com"]
        + ["--secrets", "vaultwarden"],
    )
    assert result.exit_code == 2
    assert not (workdir / "demoapp").exists()


def test_non_tty_without_secrets_stops_before_writing(stubbed_phases, workdir, monkeypatch):
    """A scripted run never falls back to .env: it stops and names both choices."""
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "0")
    result = runner.invoke(
        app, ["init", "demoapp", "--prefix", "demo", "--hostname", "demo.example.com"]
    )
    assert result.exit_code == 2
    output = combined_output(result)
    assert "--secrets 1password" in output
    assert "--secrets env" in output
    assert not (workdir / "demoapp").exists()


def test_secrets_env_flag_warns_about_plain_text(stubbed_phases, workdir):
    result = runner.invoke(
        app,
        ["init", "demoapp", "--prefix", "demo", "--hostname", "demo.example.com"]
        + ["--secrets", "env"],
    )
    assert result.exit_code == 0, combined_output(result)
    output = " ".join(combined_output(result).split())
    assert "Plain text on disk:" in output
    assert "isn't encrypted" in output
    assert "written to .env in plain text" in output


def test_prompt_has_no_default_and_env_needs_a_yes(stubbed_phases, workdir, monkeypatch):
    """Enter alone asks again; 1 shows the warning; no goes back to the choice."""
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    result = runner.invoke(
        app,
        ["init", "demoapp", "--prefix", "demo", "--hostname", "demo.example.com"]
        + ["--op-vault", "vault123"],
        input="\n1\nn\n2\n\ndev\nn\n",
    )
    assert result.exit_code == 0, combined_output(result)
    output = " ".join(combined_output(result).split())
    assert "Plain text on disk:" in output
    values = _env_values(workdir / "demoapp" / ".env")
    assert values["SECRETS_PROVIDER"] == "1password"


# --- the opt-in machine-wide sane command (installer / control surface split) ---

TTY_ENV_ANSWERS = "\ndemo.example.com\n1\ny\n\n\n\n\n"
INSTALL_QUESTION = "Install the sane command on this machine?"
NON_TTY_ARGS = ["init", "demoapp", "--prefix", "demo", "--hostname", "demo.example.com"]


def _installs(ran: list[str]) -> list[str]:
    return [step for step in ran if step.startswith("install ")]


def test_install_offered_on_a_one_shot_run_and_accepted(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    monkeypatch.setattr("sane_cli.scaffold.cli_install.should_offer", lambda **kwargs: True)
    result = runner.invoke(app, ["init", "demoapp"], input=TTY_ENV_ANSWERS + "y\n")
    assert result.exit_code == 0, combined_output(result)
    output = " ".join(combined_output(result).split())
    assert INSTALL_QUESTION in output
    assert "Installed the sane command" in output
    assert _installs(stubbed_phases) == [
        "install git+https://github.com/tortu-community/sane@cli/v2.0.0#subdirectory=cli"
    ]


def test_install_offer_defaults_to_no(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    monkeypatch.setattr("sane_cli.scaffold.cli_install.should_offer", lambda **kwargs: True)
    result = runner.invoke(app, ["init", "demoapp"], input=TTY_ENV_ANSWERS + "\n")
    assert result.exit_code == 0, combined_output(result)
    output = " ".join(combined_output(result).split())
    assert INSTALL_QUESTION in output
    assert "bin/sane works without it" in output
    assert _installs(stubbed_phases) == []


def test_install_not_offered_when_sane_is_already_around(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    result = runner.invoke(app, ["init", "demoapp"], input=TTY_ENV_ANSWERS)
    assert result.exit_code == 0, combined_output(result)
    assert INSTALL_QUESTION not in combined_output(result)
    assert _installs(stubbed_phases) == []


def test_no_install_cli_flag_skips_the_question(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    monkeypatch.setattr("sane_cli.scaffold.cli_install.should_offer", lambda **kwargs: True)
    result = runner.invoke(app, ["init", "demoapp", "--no-install-cli"], input=TTY_ENV_ANSWERS)
    assert result.exit_code == 0, combined_output(result)
    assert INSTALL_QUESTION not in combined_output(result)
    assert _installs(stubbed_phases) == []


def test_install_cli_flag_installs_without_asking(stubbed_phases, workdir):
    result = runner.invoke(app, [*NON_TTY_ARGS, "--secrets", "env", "--install-cli"])
    assert result.exit_code == 0, combined_output(result)
    assert INSTALL_QUESTION not in combined_output(result)
    assert len(_installs(stubbed_phases)) == 1


def test_failed_install_leaves_the_app_and_says_how_to_retry(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setattr(
        "sane_cli.scaffold.cli_install.install",
        lambda source, runner=None: (False, "network down [x]"),
    )
    result = runner.invoke(app, [*NON_TTY_ARGS, "--secrets", "env", "--install-cli"])
    assert result.exit_code == 0, combined_output(result)
    output = " ".join(combined_output(result).split())
    assert "Couldn't install the sane command: network down [x]" in output
    assert 'uv tool install "git+https://github.com/tortu-community/sane' in output
    assert (workdir / "demoapp" / "bin" / "sane").is_file()


# ---------------------------------------------------------------------------
# AI is opt-in (no AI unless chosen; local, Anthropic or OpenAI)
# ---------------------------------------------------------------------------

_BASE_ARGS = ["init", "demoapp", "--prefix", "demo", "--hostname", "demo.example.com"]


def _files(workdir):
    target = workdir / "demoapp"
    return (
        (target / "backend" / "pyproject.toml").read_text(),
        (target / ".env.example").read_text(),
        (target / ".env").read_text(),
    )


def test_no_ai_by_default(stubbed_phases, workdir):
    result = runner.invoke(app, [*_BASE_ARGS, "--secrets", "env"])
    assert result.exit_code == 0, combined_output(result)
    pyproject, example, _env = _files(workdir)
    assert '"sane-core==' in pyproject
    assert "sane-core[ai]" not in pyproject
    assert "SANE_MODEL_PROVIDER" not in example
    assert "AI: off" in combined_output(result)


def test_ai_local_by_flags(stubbed_phases, workdir):
    result = runner.invoke(
        app,
        [
            *_BASE_ARGS,
            "--secrets",
            "env",
            "--ai",
            "local",
            "--ai-url",
            "http://localhost:1234/v1/",
            "--ai-model",
            "qwen3-8b",
        ],
    )
    assert result.exit_code == 0, combined_output(result)
    pyproject, example, env = _files(workdir)
    assert '"sane-core[ai]==' in pyproject
    assert "SANE_MODEL_PROVIDER=local" in example
    assert "SANE_LOCAL_MODEL_URL=http://localhost:1234/v1\n" in env
    assert "SANE_MODEL_NAME=qwen3-8b" in env
    assert "https://sane.build/local-ai" in combined_output(result)


def test_ai_anthropic_prompt_keeps_the_key_hidden_and_in_the_secret_store(
    stubbed_phases, workdir, monkeypatch
):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    secret = "sk-ant-test-not-a-real-key"
    # secrets: --secrets env given; AI: 3 = Anthropic; then the walk: three
    # generated keys (Enter) and the API key.
    result = runner.invoke(
        app,
        [*_BASE_ARGS, "--secrets", "env"],
        input=f"3\n\n\n\n{secret}\n",
    )
    assert result.exit_code == 0, combined_output(result)
    pyproject, example, env = _files(workdir)
    assert '"sane-core[ai]==' in pyproject
    assert "SANE_MODEL_PROVIDER=anthropic" in example
    assert "ANTHROPIC_API_KEY=\n" in example
    assert f"ANTHROPIC_API_KEY={secret}" in env
    output = combined_output(result)
    assert secret not in output
    assert "billed per token" in output
    assert "Sign in with ChatGPT" in output


def test_ai_prompt_offers_the_local_guide(stubbed_phases, workdir, monkeypatch):
    monkeypatch.setenv("SANE_CLI_ASSUME_TTY", "1")
    # AI: 2 = local; Enter for the default address and model; three keys.
    result = runner.invoke(app, [*_BASE_ARGS, "--secrets", "env"], input="2\n\n\n\n\n\n\n")
    assert result.exit_code == 0, combined_output(result)
    assert "New to local AI? See how to set it up: https://sane.build/local-ai" in (
        combined_output(result)
    )
    _pyproject, _example, env = _files(workdir)
    assert "SANE_LOCAL_MODEL_URL=http://localhost:11434/v1" in env
    assert "SANE_MODEL_NAME=llama3.2" in env


def test_unknown_ai_choice_is_refused(stubbed_phases, workdir):
    result = runner.invoke(app, [*_BASE_ARGS, "--secrets", "env", "--ai", "gemini"])
    assert result.exit_code != 0
    assert "Unknown AI choice" in combined_output(result)


def test_ai_url_needs_ai_local(stubbed_phases, workdir):
    result = runner.invoke(
        app, [*_BASE_ARGS, "--secrets", "env", "--ai-url", "http://localhost:1234/v1"]
    )
    assert result.exit_code != 0
