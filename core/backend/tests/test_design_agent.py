"""Tests for the Design Agent plugin + /api/v1/plugins/design-agent/chat."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.models.test import TestModel

from sane_core.config import get_settings
from sane_core.plugins.builtin import design_agent as agent_module
from sane_core.plugins.builtin.design_agent import (
    _DEFAULT_MODELS,
    DesignAgentPlugin,
    ThemeTokensProposal,
    build_agent,
    get_model_name,
)
from tests.usernames import username_for

EMAIL = "designer@example.com"
PASSWORD = "correct-horse-battery-staple"


async def _register(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": EMAIL, "username": username_for(EMAIL), "password": PASSWORD},
    )
    assert response.status_code == 201


# ---------------------------------------------------------------------------
# Model config
# ---------------------------------------------------------------------------


def test_get_model_name_returns_explicit_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SANE_MODEL_NAME", "test")
    monkeypatch.setenv("SANE_MODEL_PROVIDER", "anthropic")
    get_settings.cache_clear()
    assert get_model_name() == "test"


def test_get_model_name_falls_back_to_provider_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SANE_MODEL_NAME", "")
    monkeypatch.setenv("SANE_MODEL_PROVIDER", "openai")
    get_settings.cache_clear()
    assert get_model_name() == _DEFAULT_MODELS["openai"]


class _FakeSettings:
    # Mirror the unified accessors that real Settings exposes (model_name,
    # model_provider). The raw sane_* fields are not read by
    # design_agent code paths post-v0.1.0 rename — only the unified ones.
    model_name = ""
    model_provider = "mystery"


def test_get_model_name_rejects_unknown_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Service-layer guard if Settings' own validation is ever relaxed."""
    monkeypatch.setattr(agent_module, "get_settings", _FakeSettings)
    with pytest.raises(ValueError, match="Unknown SANE_MODEL_PROVIDER"):
        get_model_name()


def test_build_agent_with_explicit_model() -> None:
    agent = build_agent(model_name="test")
    assert agent is not None


# ---------------------------------------------------------------------------
# Plugin manifest
# ---------------------------------------------------------------------------


def test_design_agent_manifest_declares_llm_connections() -> None:
    manifest = DesignAgentPlugin.manifest()
    assert "theme-generation" in manifest.capabilities
    provider_values = {c.value for c in manifest.required_connections}
    assert {"llm-anthropic", "llm-openai", "llm-ollama"} <= provider_values


async def test_design_agent_initialize_succeeds_with_test_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """initialize() just verifies the agent can be built — TestModel always works."""
    monkeypatch.setenv("SANE_MODEL_NAME", "test")
    get_settings.cache_clear()
    await DesignAgentPlugin().initialize()


# ---------------------------------------------------------------------------
# /chat router
# ---------------------------------------------------------------------------


SAMPLE_PROPOSAL = ThemeTokensProposal(
    name="warm-amber",
    description="Dark with warm amber accents",
    tokens={
        "--background": "oklch(0.15 0.01 50)",
        "--primary": "oklch(0.70 0.20 55)",
        "--foreground": "oklch(0.96 0.01 50)",
    },
)


def _agent_returning_fixture() -> FunctionModel:
    """FunctionModel that always returns SAMPLE_PROPOSAL as the structured output."""

    async def call(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        # Structured output for pydantic-ai is returned via a tool call to the
        # "final_result" tool with the proposal payload.
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="final_result",
                    args=SAMPLE_PROPOSAL.model_dump(),
                )
            ]
        )

    return FunctionModel(call)


async def test_chat_without_auth_returns_401(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/plugins/design-agent/chat",
        json={"prompt": "dark warm amber"},
    )
    assert response.status_code == 401


async def test_chat_rejects_empty_prompt(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post(
        "/api/v1/plugins/design-agent/chat",
        json={"prompt": ""},
    )
    assert response.status_code == 422


async def test_chat_happy_path_returns_proposal(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register(client)
    stub_agent = _agent_returning_fixture()
    real_build_agent = agent_module.build_agent

    def fake_build_agent(*, model_name: str | None = None):
        agent = real_build_agent(model_name="test")
        agent.model = stub_agent
        return agent

    monkeypatch.setattr(
        "sane_core.plugins.builtin.design_agent_router.build_agent", fake_build_agent
    )

    response = await client.post(
        "/api/v1/plugins/design-agent/chat",
        json={"prompt": "dark with warm amber accents"},
    )
    assert response.status_code == 200, response.text
    body = response.json()["proposal"]
    assert body["name"] == "warm-amber"
    assert "--primary" in body["tokens"]


async def test_chat_returns_503_on_unknown_provider(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register(client)

    def exploding_build(*, model_name: str | None = None):
        raise ValueError("Unknown SANE_MODEL_PROVIDER='mystery'")

    monkeypatch.setattr(
        "sane_core.plugins.builtin.design_agent_router.build_agent", exploding_build
    )
    response = await client.post(
        "/api/v1/plugins/design-agent/chat",
        json={"prompt": "anything"},
    )
    assert response.status_code == 503
    assert "SANE_MODEL_PROVIDER" in response.json()["detail"]


async def test_chat_returns_502_on_agent_exception(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _register(client)

    class _ExplodingAgent:
        async def run(self, prompt: str):
            raise RuntimeError("upstream timeout")

    def _build(*, model_name: str | None = None) -> _ExplodingAgent:
        return _ExplodingAgent()

    monkeypatch.setattr("sane_core.plugins.builtin.design_agent_router.build_agent", _build)
    response = await client.post(
        "/api/v1/plugins/design-agent/chat",
        json={"prompt": "anything"},
    )
    assert response.status_code == 502
    assert "RuntimeError" in response.json()["detail"]


# ---------------------------------------------------------------------------
# Unused import guard (keep TestModel import so linters don't flag it)
# ---------------------------------------------------------------------------

_ = TextPart
_ = TestModel


# ---------------------------------------------------------------------------
# Local model server (opt-in AI, third choice beside Anthropic and OpenAI)
# ---------------------------------------------------------------------------


def test_local_provider_uses_the_local_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SANE_MODEL_PROVIDER", "local")
    monkeypatch.setenv("SANE_LOCAL_MODEL_URL", "http://localhost:1234/v1")
    monkeypatch.setenv("SANE_MODEL_NAME", "qwen3-8b")
    get_settings.cache_clear()
    try:
        model = agent_module.get_model()
        assert isinstance(model, OpenAIChatModel)
        assert model.model_name == "qwen3-8b"
        assert str(model.client.base_url).rstrip("/") == "http://localhost:1234/v1"
    finally:
        get_settings.cache_clear()


def test_local_provider_defaults_to_a_small_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SANE_MODEL_PROVIDER", "local")
    monkeypatch.delenv("SANE_MODEL_NAME", raising=False)
    get_settings.cache_clear()
    try:
        assert agent_module.get_model().model_name == _DEFAULT_MODELS["local"]
    finally:
        get_settings.cache_clear()


def test_cloud_providers_stay_named_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SANE_MODEL_PROVIDER", "openai")
    monkeypatch.delenv("SANE_MODEL_NAME", raising=False)
    get_settings.cache_clear()
    try:
        assert agent_module.get_model() == _DEFAULT_MODELS["openai"]
    finally:
        get_settings.cache_clear()
