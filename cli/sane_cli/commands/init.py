"""``sane init <app>`` — scaffold a new Sane app (US1, contracts/cli-surface.md).

Three prompts (prefix, hostname, where secrets live), a seven-step checklist,
all-or-nothing execution: any failure leaves the target directory absent or
empty (FR-014/015). Once the scaffold stands, .env is written for the chosen
secrets provider and each secret is walked through (scaffold/secrets.py).

``sane init`` doubles as Sane's installer: run once through uvx, it leaves
nothing installed, and the app's ``bin/sane`` is the day-to-day command. The
last step offers to install ``sane`` for the machine (scaffold/cli_install.py).
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

import typer
from rich.markup import escape
from rich.panel import Panel

from sane_cli import __version__
from sane_cli import manifest as manifest_mod
from sane_cli.console import print_sane_cli_error, stdout
from sane_cli.errors import SaneCliError, ScaffoldError
from sane_cli.pin import sane_cli_source
from sane_cli.scaffold import ai as ai_mod
from sane_cli.scaffold import cli_install, devserver, installer, render, smoke
from sane_cli.scaffold import context as context_mod
from sane_cli.scaffold import secrets as secrets_mod
from sane_cli.scaffold.transaction import Phase, ScaffoldTransaction, check_target

PHASES = (
    "Validating inputs",
    "Preflight checks",
    "Rendering project + git init & first commit",
    "Installing backend deps (uv sync)",
    "Installing frontend deps (pnpm install)",
    "Configuring dev server",
    "Verifying hello-world boot",
)

# Monorepo-safe placement (roadmap sane-cli/#524, unblocks #537).
# A ``websites/<subdomain>/`` directory is a *deployment container*, never an
# app root: ``prime`` is the root domain, ``demo`` the demo subdomain, etc.
# Scaffolding the canonical tree straight into it flattens the app — backend/,
# frontend/, config/, ... become siblings of the container instead of living
# under an app-variant slug, which is how careerforge's scaffold landed wrong.
# The fleet standard (helm, orca) nests the sane-scaffolded app one level
# deeper, at ``websites/<subdomain>/sane/{backend,frontend,...}``.
WEBSITES_CONTAINER = "websites"
MONOREPO_APP_SLUG = "sane"


def resolve_scaffold_target(app_path: Path, slug: str = MONOREPO_APP_SLUG) -> Path:
    """Return where the canonical tree should actually be rendered.

    Monorepo-safe: when APP points at a ``websites/<subdomain>`` deployment
    container, nest the scaffold under ``<slug>/`` so it lands at
    ``websites/<subdomain>/<slug>/{backend,frontend,...}`` (the helm/orca
    shape) rather than flattening the app into the container. Standalone and
    already-nested targets (e.g. ``websites/prime/sane`` directly) are returned
    unchanged, so both invocation forms converge on the same correct layout.
    """
    if app_path.parent.name == WEBSITES_CONTAINER:
        return app_path / slug
    return app_path


def _stdin_is_tty() -> bool:
    """TTY detection with a test override (SANE_CLI_ASSUME_TTY)."""
    override = os.environ.get("SANE_CLI_ASSUME_TTY")
    if override is not None:
        return override == "1"
    return sys.stdin.isatty()


def _step(number: int, label: str) -> None:
    stdout.print(f"[bold cyan]{number}/7[/bold cyan] {label}")


def _prompt_prefix(app_name: str) -> str:
    default = app_name if manifest_mod.is_valid_prefix(app_name) else None
    while True:
        value = typer.prompt(
            "App prefix (used for env vars and dev URL: <prefix>.localhost)",
            default=default,
        )
        try:
            return context_mod.validate_prefix(value)
        except ValueError as exc:
            stdout.print(f"[yellow]{exc}[/yellow]")


def _prompt_hostname() -> str:
    while True:
        value = typer.prompt("Production hostname (e.g., myapp.example.com)")
        try:
            return context_mod.validate_hostname(value)
        except ValueError as exc:
            stdout.print(f"[yellow]{exc}[/yellow]")


def _collect_inputs(app_name: str, prefix: str | None, hostname: str | None) -> tuple[str, str]:
    """Prompt/validate per the interactive vs non-interactive rules."""
    interactive = _stdin_is_tty()
    if not interactive:
        if prefix is None:
            raise typer.BadParameter(
                "--prefix is required when stdin is not a TTY", param_hint="--prefix"
            )
        if hostname is None:
            raise typer.BadParameter(
                "--hostname is required when stdin is not a TTY", param_hint="--hostname"
            )
    if prefix is not None:
        try:
            prefix = context_mod.validate_prefix(prefix)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--prefix") from exc
    else:
        prefix = _prompt_prefix(app_name)
    if hostname is not None:
        try:
            hostname = context_mod.validate_hostname(hostname)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--hostname") from exc
    else:
        hostname = _prompt_hostname()
    return prefix, hostname


def _collect_ai(ai: str | None, ai_url: str | None, ai_model: str | None) -> ai_mod.AiChoice:
    """AI is opt-in: --ai, else a prompt on a terminal, else none.

    A scripted run without --ai gets no AI, the same as pressing Enter.
    """
    if ai is not None:
        try:
            return ai_mod.from_flags(ai, ai_url, ai_model)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--ai") from exc
    if ai_url or ai_model:
        raise typer.BadParameter("--ai-url and --ai-model go with --ai local", param_hint="--ai")
    if _stdin_is_tty():
        return ai_mod.prompt_choice()
    return ai_mod.AiChoice()


def _collect_secrets(provider: str | None, op_vault: str | None) -> str:
    """Where secrets live: --secrets, else a prompt on a TTY, else stop.

    A scripted run never falls back to a .env file: plain text on disk has to
    be asked for, with --secrets env, and the warning is shown either way.
    """
    if provider is not None:
        try:
            provider = secrets_mod.validate_provider(provider)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--secrets") from exc
        if provider == "env":
            secrets_mod.warn_plain_env()
    elif _stdin_is_tty():
        provider = secrets_mod.prompt_provider()
    else:
        raise typer.BadParameter(
            "sane init needs to know where this app's secrets live, and there's no "
            "terminal to ask. Pass --secrets 1password --op-vault <vault id>, or "
            "--secrets env to keep the keys in plain text in a git-ignored .env file.",
            param_hint="--secrets",
        )
    if provider == "1password" and not op_vault and not _stdin_is_tty():
        raise typer.BadParameter(
            "--op-vault is required with --secrets 1password when stdin is not a TTY",
            param_hint="--op-vault",
        )
    return provider


def _render_stage(staging: Path, ctx: dict) -> None:
    """Stage A: pure render of the full tree + manifest self-check."""
    render.render_tree("app", staging, ctx)
    render.render_tree("speckit", staging / ".specify", ctx)
    # Manifest self-check: the rendered [tool.sane] must load and match the context.
    loaded, errors, _ = manifest_mod.load(staging / "backend" / "pyproject.toml")
    if loaded is None:
        problems = "; ".join(str(e) for e in errors)
        raise ScaffoldError(
            "render",
            f"rendered manifest failed validation: {problems}",
            remedy="This is a sane-cli template bug — report it upstream.",
        )
    expected = {
        "sane_core_version": ctx["sane_core_version"],
        "app_prefix": ctx["app_prefix"],
        "production_hostname": ctx["production_hostname"],
        "sane_cli_version": ctx["sane_cli_version"],
        "scaffolded_at": ctx["scaffolded_at"],
    }
    if loaded.to_dict() != expected:
        raise ScaffoldError(
            "render",
            "rendered manifest does not match the scaffold context",
            remedy="This is a sane-cli template bug — report it upstream.",
        )


def init_command(
    app: str = typer.Argument(..., help="Target directory (must not exist, or exist empty)."),
    prefix: str | None = typer.Option(
        None, "--prefix", help="App prefix; skips the prefix prompt (non-interactive / CI)."
    ),
    hostname: str | None = typer.Option(
        None, "--hostname", help="Production hostname; skips the hostname prompt."
    ),
    name: str | None = typer.Option(
        None,
        "--name",
        help=(
            "App name used in scaffolded files (default: the target directory's basename). "
            "Set this when APP is a monorepo target like <repo>/websites/prime, whose "
            "basename ('prime') is a deployment container rather than the app's name."
        ),
    ),
    secrets: str | None = typer.Option(
        None,
        "--secrets",
        help="Where secrets live: 1password, or env (a git-ignored .env file, plain "
        "text). Skips the prompt. Required when stdin is not a TTY: there is no default.",
    ),
    op_vault: str | None = typer.Option(
        None, "--op-vault", help="1Password vault ID, with --secrets 1password."
    ),
    ai: str | None = typer.Option(
        None,
        "--ai",
        help="AI features: none (the default), local (a model server you run, e.g. "
        "Ollama or LM Studio), anthropic or openai (API keys, billed per token). "
        "Skips the prompt.",
    ),
    ai_url: str | None = typer.Option(
        None,
        "--ai-url",
        help="With --ai local: the server's OpenAI-compatible address "
        f"(default {ai_mod.DEFAULT_LOCAL_URL}).",
    ),
    ai_model: str | None = typer.Option(
        None, "--ai-model", help="With --ai: the model's name (local default llama3.2)."
    ),
    install_cli: bool | None = typer.Option(
        None,
        "--install-cli/--no-install-cli",
        help="Install the sane command for this machine afterwards, or don't, without "
        "asking. Default: ask at the end of a one-shot uvx run on a terminal, when no "
        "other sane command is on the PATH; the app's bin/sane works either way.",
    ),
) -> None:
    """Scaffold a new Sane app in APP: canonical tree, pinned sane-core, hello-world boot.

    Monorepo-safe: when APP is a ``websites/<subdomain>`` deployment container
    the tree is nested under a ``sane/`` app slug (``websites/<subdomain>/sane/``)
    rather than flattened into the container.
    """
    requested = Path(app)
    try:
        app_name = context_mod.validate_app_name(name if name is not None else requested.name)
    except ValueError as exc:
        hint = "" if name is not None else " Pass --name to choose one."
        raise typer.BadParameter(f"{exc}{hint}", param_hint="--name") from exc
    target = resolve_scaffold_target(requested)
    try:
        # Refusals happen BEFORE prompting (FR-015 + residue detection).
        check_target(target.resolve())

        prefix_value, hostname_value = _collect_inputs(app_name, prefix, hostname)
        secrets_provider = _collect_secrets(secrets, op_vault)
        ai_choice = _collect_ai(ai, ai_url, ai_model)

        _step(1, PHASES[0])
        ctx = context_mod.build_context(
            app_name,
            prefix_value,
            hostname_value,
            now=datetime.now().astimezone(),
            ai=ai_choice.context(),
        )

        _step(2, PHASES[1])
        optional_tools = installer.preflight()
        has_mkcert = optional_tools.get("mkcert", False)

        transaction = ScaffoldTransaction(target)

        _step(3, PHASES[2])
        transaction.run_stage_a(lambda staging: _render_stage(staging, ctx))

        notices: list[str] = [ai_mod.notice(ai_choice)]
        # The backend validates SECRET_KEY at import time, and .env is written
        # only after Stage B: generate the signing keys now, hand them to the
        # smoke's backend, then write the same values into .env.
        generated_keys = secrets_mod.generate_keys(transaction.target)

        def _configure_devserver() -> None:
            result = devserver.configure(transaction.target, prefix_value, has_mkcert=has_mkcert)
            notices.append(result.notice)

        phases = [
            Phase("git-init", lambda: installer.git_init(transaction.target, ctx)),
            Phase("install-backend", lambda: _run_step(4, installer.uv_sync, transaction.target)),
            Phase(
                "install-frontend",
                lambda: _run_step(5, installer.pnpm_install, transaction.target),
            ),
            Phase("dev-server-config", lambda: _run_named_step(6, _configure_devserver)),
            Phase(
                "hello-world",
                lambda: _run_named_step(
                    7,
                    lambda: smoke.run_smoke(
                        transaction.target, prefix_value, backend_env=generated_keys
                    ),
                ),
            ),
        ]
        transaction.run_stage_b(phases)

        notices.extend(
            secrets_mod.setup(
                transaction.target,
                secrets_provider,
                app=prefix_value,
                interactive=_stdin_is_tty(),
                op_vault=op_vault,
                generated=generated_keys,
            )
        )

        dev_scheme = "https" if has_mkcert else "http"
        summary = (
            f"[bold]App:[/bold] {transaction.target}\n"
            f"[bold]Prefix:[/bold] {prefix_value} (env vars: {prefix_value.upper()}_*)\n"
            f"[bold]Production hostname:[/bold] {hostname_value}\n"
            f"[bold]Pinned sane-core:[/bold] {ctx['sane_core_version']}\n"
            f"[bold]Dev URL:[/bold] {dev_scheme}://{prefix_value}.localhost"
        )
        if notices:
            summary += "\n\n" + "\n".join(f"[dim]{notice}[/dim]" for notice in notices)
        summary += (
            f"\n\n[bold]Next steps:[/bold]\n  cd {target} && ./scripts/dev.sh\n  bin/sane doctor"
        )
        stdout.print(Panel(summary, title="[bold green]Scaffold complete[/bold green]"))
        _offer_cli_install(install_cli)
    except SaneCliError as exc:
        print_sane_cli_error(exc)
        raise typer.Exit(exc.exit_code) from exc


def _run_step(number: int, fn, target: Path) -> None:
    _step(number, PHASES[number - 1])
    fn(target)


def _run_named_step(number: int, fn) -> None:
    _step(number, PHASES[number - 1])
    fn()


def _offer_cli_install(install_cli: bool | None) -> None:
    """The opt-in last step: install ``sane`` for the machine (default no).

    Asked only on a terminal, from a one-shot uvx run, with no other ``sane``
    on the PATH; ``--install-cli`` / ``--no-install-cli`` decide without asking.
    The app is complete by now, so a failed install is a notice, not an error.
    """
    if install_cli is False:
        return
    if install_cli is None:
        if not _stdin_is_tty() or not cli_install.should_offer():
            return
        stdout.print(cli_install.EXPLANATION)
        if not typer.confirm(cli_install.QUESTION, default=False):
            stdout.print("[dim]Skipped. bin/sane works without it.[/dim]")
            return
    source = sane_cli_source(__version__)
    ok, detail = cli_install.install(source)
    if ok:
        stdout.print(
            "[green]Installed the sane command[/green] (uv tool install). If your shell "
            "can't find it, run: uv tool update-shell"
        )
        return
    stdout.print(
        f"[yellow]Couldn't install the sane command:[/yellow] {escape(detail)}\n"
        "The app is fine, and bin/sane works without it. To try again:\n"
        f'  uv tool install "{source.spec}"',
        markup=True,
        highlight=False,
    )
