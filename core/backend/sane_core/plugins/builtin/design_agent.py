"""Design Agent plugin — PydanticAI-backed theme generator.

Ported pattern from Genbu's ``modules/runtime/pydantic_ai/config.py``
adapted to Sane's ``SANE_MODEL_PROVIDER`` env abstraction.

Behavior:
1. Operator sends a natural-language theme description.
2. Agent returns a validated :class:`ThemeTokensProposal` with surface,
   semantic, and viz-palette tokens.
3. Frontend previews the tokens live; operator saves or iterates.
"""

from __future__ import annotations

import logging
from typing import Any, ClassVar

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from sane_core.config import get_settings
from sane_core.connections.models import ConnectionType
from sane_core.plugins.base import BasePlugin, PluginNavItem
from sane_core.render import SafeCssTokens

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Output schema — structured theme proposal
# ---------------------------------------------------------------------------


class ThemeTokensProposal(BaseModel):
    """Structured output the agent returns.

    Mirrors the subset of tokens the frontend cares about for preview. The
    full token set (viz palette etc.) is optional; missing keys fall back
    to the current theme's values during preview.
    """

    name: str = Field(
        min_length=1,
        max_length=100,
        pattern=r"^[a-z0-9][a-z0-9_-]*$",
        description="Proposed theme name (lowercase slug).",
    )
    description: str = Field(max_length=500)
    # SafeCssTokens: the agent's proposed tokens are validated against the
    # same render-gate allowlist as operator-authored themes, so an LLM (or a
    # prompt-injected one) cannot emit an injection-bearing CSS value into the
    # chat response (audit F3).
    tokens: SafeCssTokens = Field(
        description=(
            "CSS custom property map. Keys must start with '--' and use "
            "lowercase-kebab form. Values should be OKLCH color strings "
            "for color tokens or raw CSS values (rem, px, ratios) for others."
        )
    )


# ---------------------------------------------------------------------------
# Model provider config — mirrors Genbu's pattern with SANE_ prefix
# ---------------------------------------------------------------------------


_DEFAULT_MODELS: dict[str, str] = {
    "anthropic": "anthropic:claude-sonnet-4-20250514",
    "openai": "openai:gpt-4o",
    # A local server's own model name; served through its OpenAI-compatible
    # API at SANE_LOCAL_MODEL_URL (see :func:`get_model`).
    "local": "llama3.2",
}


def get_model_name() -> str:
    """Return the PydanticAI-compatible model name string."""
    settings = get_settings()
    # Use the unified accessors at the Settings layer (SANE_* env vars).
    model_name = settings.model_name
    if model_name:
        # Allow full override, e.g. "anthropic:claude-opus-4" or "test"
        return model_name
    default = _DEFAULT_MODELS.get(settings.model_provider)
    if default is None:
        msg = (
            f"Unknown SANE_MODEL_PROVIDER={settings.model_provider!r}. "
            f"Supported: {', '.join(_DEFAULT_MODELS)}"
        )
        raise ValueError(msg)
    return default


SYSTEM_PROMPT = """\
You are the Design Agent for a Sane-based workspace.

Operators describe themes in plain language (e.g., "dark with warm amber
accents, glassy surfaces"). Translate the description into a set of CSS
custom-property tokens using OKLCH colors for all color tokens.

Required tokens (always include):
  --background, --foreground, --primary, --primary-foreground,
  --secondary, --secondary-foreground, --muted, --muted-foreground,
  --accent, --accent-foreground, --destructive, --border, --input, --ring,
  --card, --card-foreground, --popover, --popover-foreground,
  --surface-0, --surface-1, --surface-2, --surface-3,
  --success, --warning, --error, --info

Constraints:
- Every color token value MUST be a valid oklch(...) expression.
- Token keys MUST match ^--[a-z0-9][a-z0-9-]*$.
- Values MUST NOT contain ';' or '{'.
- Keep contrast WCAG-AA where the operator's description implies light vs.
  dark backgrounds.

Return a ThemeTokensProposal with a lowercase-slug name and a short
description summarizing the aesthetic.
"""


def get_model() -> str | Model:
    """The model the agent runs on.

    Anthropic and OpenAI go by PydanticAI's ``provider:model`` name (their
    clients read ANTHROPIC_API_KEY / OPENAI_API_KEY). A local server is any
    OpenAI-compatible endpoint the operator runs (Ollama, LM Studio,
    llama.cpp, Jan, LocalAI), reached at SANE_LOCAL_MODEL_URL, so requests
    stay on that machine or network.
    """
    settings = get_settings()
    name = get_model_name()
    if settings.model_provider != "local":
        return name
    # Most local servers ignore the key; the client still needs a value.
    provider = OpenAIProvider(
        base_url=settings.local_model_url,
        api_key=settings.sane_local_model_key or "local",
    )
    return OpenAIChatModel(name.removeprefix("openai:"), provider=provider)


def build_agent(*, model_name: str | None = None) -> Agent[Any, ThemeTokensProposal]:
    """Construct the Design Agent with structured output."""
    return Agent[Any, ThemeTokensProposal](
        model=model_name or get_model(),
        output_type=ThemeTokensProposal,
        system_prompt=SYSTEM_PROMPT,
    )


# ---------------------------------------------------------------------------
# Plugin declaration — discovered via the `sane.plugins` entry point
# (backend/pyproject.toml); registration happens in sane_core.plugins.loader.
# ---------------------------------------------------------------------------

# Late import (after build_agent / ThemeTokensProposal are defined) — the
# router module imports those names from this module, so a top-of-file
# import would be circular.
from fastapi import APIRouter  # noqa: E402

from sane_core.plugins.builtin.design_agent_router import (  # noqa: E402
    router as _design_agent_router,
)


class DesignAgentPlugin(BasePlugin):
    id: ClassVar[str] = "design-agent"
    name: ClassVar[str] = "Design Agent"
    version: ClassVar[str] = "0.1.0"
    description: ClassVar[str] = (
        "Conversational theme generator backed by PydanticAI. Opt-in: needs "
        "the `ai` extra and SANE_MODEL_PROVIDER (anthropic / openai / local)."
    )
    required_connections: ClassVar[list[ConnectionType]] = [
        ConnectionType.LLM_ANTHROPIC,
        ConnectionType.LLM_OPENAI,
        ConnectionType.LLM_OLLAMA,
    ]
    capabilities: ClassVar[list[str]] = ["theme-generation"]
    nav: ClassVar[list[PluginNavItem]] = [
        PluginNavItem(label="Design Agent", path="/design-agent", icon="sparkles"),
    ]
    # Host-mounted router — preserves the pre-002 mount path exactly
    # (research R7: no client-visible path change).
    api_router: ClassVar[APIRouter | None] = _design_agent_router
    api_prefix: ClassVar[str] = "/plugins/design-agent"

    async def initialize(self) -> None:
        """Verify the agent can be instantiated under the current env.

        Called lazily before a request executes — if SANE_MODEL_PROVIDER
        is unknown or the LLM API key is unset, this raises and the router
        surfaces a 503.
        """
        build_agent()
