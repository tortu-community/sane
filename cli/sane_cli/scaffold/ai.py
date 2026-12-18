"""AI setup for ``sane init``: off unless the person asks for it.

Sane is AI-capable and model-agnostic, and a default install has no AI at all.
``sane init`` asks once whether to add it, explains what each choice means,
and records the choice in the new app:

- ``backend/pyproject.toml`` depends on ``sane-core[ai]`` instead of
  ``sane-core`` (the extra brings PydanticAI and its model clients);
- ``.env.example`` gains an AI block: ``SANE_MODEL_PROVIDER`` (a setting) and,
  for a cloud provider, its API key (a secret). The secrets walk that follows
  asks for the key without showing it, and stores it wherever this app's
  secrets live (``.env`` or 1Password), never anywhere else.

There is no browser sign-in to a Claude or ChatGPT plan, and the prompt says
why: Anthropic's consumer terms don't allow a subscription sign-in in other
apps (API keys only), and OpenAI's "Sign in with ChatGPT" plan usage is open
only to apps OpenAI has taken on as partners, not to a self-hosted app.
"""

from __future__ import annotations

from dataclasses import dataclass

import typer

from sane_cli.console import stdout

#: The how-to page linked from the local choice.
LOCAL_AI_GUIDE = "https://sane.build/local-ai"
DEFAULT_LOCAL_URL = "http://localhost:11434/v1"
DEFAULT_LOCAL_MODEL = "llama3.2"

PROVIDERS: tuple[str, ...] = ("none", "local", "anthropic", "openai")
_CHOICES = {
    "1": "none",
    "2": "local",
    "3": "anthropic",
    "4": "openai",
    "none": "none",
    "no": "none",
    "local": "local",
    "anthropic": "anthropic",
    "openai": "openai",
}

EXPLANATION = (
    "[bold]AI features[/bold] (the Design Agent, which drafts themes from a "
    "description). Sane works fully without them.\n"
    "  1) No AI (default)\n"
    "  2) A model you run yourself (Ollama, LM Studio, llama.cpp, Jan or LocalAI): "
    "free, and your prompts stay on your machine or network.\n"
    f"     New to local AI? See how to set it up: {LOCAL_AI_GUIDE}\n"
    "  3) Anthropic, with an API key: Anthropic bills each request per token.\n"
    "  4) OpenAI, with an API key: OpenAI bills each request per token.\n"
    "[dim]Why no sign-in with a Claude or ChatGPT plan: Anthropic's terms don't "
    "allow a plan's sign-in in other apps, and OpenAI's \"Sign in with ChatGPT\" "
    "works only in apps OpenAI has taken on as partners. API usage is billed "
    "separately from either plan.[/dim]"
)


@dataclass(frozen=True)
class AiChoice:
    provider: str = "none"
    local_url: str = DEFAULT_LOCAL_URL
    model: str = ""

    @property
    def enabled(self) -> bool:
        return self.provider != "none"

    def context(self) -> dict[str, str]:
        """Render-context keys for the app templates."""
        return {
            "ai_provider": self.provider,
            "ai_local_url": self.local_url,
            "ai_model": self.model,
        }


def validate_provider(value: str) -> str:
    choice = _CHOICES.get(value.strip().lower())
    if choice is None:
        raise ValueError(f"Unknown AI choice {value!r}: use none, local, anthropic or openai.")
    return choice


def validate_url(value: str) -> str:
    url = value.strip().rstrip("/")
    if not url.startswith(("http://", "https://")) or any(c.isspace() for c in url):
        raise ValueError(f"{value!r} isn't a web address (http://host:port/v1).")
    return url


def prompt_choice() -> AiChoice:
    """Ask on a terminal; Enter alone means no AI."""
    stdout.print(EXPLANATION)
    while True:
        answer = typer.prompt("Choose 1, 2, 3 or 4", default="1", show_default=True)
        try:
            provider = validate_provider(answer)
        except ValueError as exc:
            stdout.print(f"[yellow]{exc}[/yellow]")
            continue
        break
    if provider != "local":
        if provider != "none":
            stdout.print(
                "[dim]You'll be asked for the API key with the other secrets; "
                "nothing you type is shown.[/dim]"
            )
        return AiChoice(provider=provider)
    stdout.print(
        "[dim]Its OpenAI-compatible address ends in /v1. Usual ports: Ollama 11434, "
        "LM Studio 1234, Jan 1337, LocalAI 8080. The server doesn't need to be "
        "running yet.[/dim]"
    )
    while True:
        raw = typer.prompt("Model server address", default=DEFAULT_LOCAL_URL)
        try:
            url = validate_url(raw)
        except ValueError as exc:
            stdout.print(f"[yellow]{exc}[/yellow]")
            continue
        break
    model = typer.prompt("Model name on that server", default=DEFAULT_LOCAL_MODEL).strip()
    return AiChoice(provider="local", local_url=url, model=model or DEFAULT_LOCAL_MODEL)


def from_flags(provider: str, url: str | None, model: str | None) -> AiChoice:
    """``--ai`` (with ``--ai-url`` / ``--ai-model`` for a local server)."""
    provider = validate_provider(provider)
    if provider == "local":
        return AiChoice(
            provider="local",
            local_url=validate_url(url) if url else DEFAULT_LOCAL_URL,
            model=(model or DEFAULT_LOCAL_MODEL).strip(),
        )
    return AiChoice(provider=provider, model=(model or "").strip())


def notice(choice: AiChoice) -> str:
    """One line for the summary panel."""
    if choice.provider == "none":
        return "AI: off. No AI code is installed."
    if choice.provider == "local":
        return (
            f"AI: a local model server at {choice.local_url} ({choice.model}). "
            f"New to local AI: {LOCAL_AI_GUIDE}"
        )
    name = "Anthropic" if choice.provider == "anthropic" else "OpenAI"
    return f"AI: {name}, with an API key billed per token."
