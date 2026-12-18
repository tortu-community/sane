"""AI is opt-in: a default install loads no AI plugin.

sane-core's AI built-ins (``design-agent``) load only when SANE_MODEL_PROVIDER
names a provider and the ``ai`` extra is installed; otherwise they are skipped
before import, with a reason the plugins API shows. The model can be a local,
OpenAI-compatible server (Ollama, LM Studio, llama.cpp, Jan, LocalAI).

State is snapshotted/restored around every test by this package's autouse
``_host_state`` fixture (tests/plugins/conftest.py).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sane_core.config import Settings, get_settings
from sane_core.plugins import loader, registry
from sane_core.plugins.loader import AI_NOT_INSTALLED, AI_OFF, PluginState
from tests.plugins.fixtures import write_pyproject
from tests.plugins.test_no_blog_plugins import _core_only_entry_points


def _boot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str | None) -> dict:
    if provider is None:
        monkeypatch.delenv("SANE_MODEL_PROVIDER", raising=False)
    else:
        monkeypatch.setenv("SANE_MODEL_PROVIDER", provider)
    get_settings.cache_clear()
    loader.reset_for_testing()
    statuses = loader.load_plugins(
        None,
        entry_points_provider=_core_only_entry_points,
        pyproject_path=write_pyproject(tmp_path, None),
        dist_version_lookup=lambda name: None,
    )
    get_settings.cache_clear()
    return {s.plugin_id: s for s in statuses}


def test_default_install_loads_no_ai(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    statuses = _boot(tmp_path, monkeypatch, None)
    agent = statuses["design-agent"]
    assert agent.state is PluginState.SKIPPED
    assert agent.reason == AI_OFF
    assert registry.get("design-agent") is None
    # Sign-in is unaffected.
    assert statuses["oauth-connect"].state is PluginState.LOADED


def test_choosing_a_provider_loads_the_design_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    statuses = _boot(tmp_path, monkeypatch, "local")
    assert statuses["design-agent"].state is PluginState.LOADED
    assert registry.get("design-agent") is not None


def test_provider_without_the_ai_extra_is_skipped_not_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loader, "_ai_installed", lambda: False)
    statuses = _boot(tmp_path, monkeypatch, "anthropic")
    agent = statuses["design-agent"]
    assert agent.state is PluginState.SKIPPED
    assert agent.reason == AI_NOT_INSTALLED
    assert registry.get("design-agent") is None


def test_ai_is_off_unless_a_provider_is_named() -> None:
    assert Settings(sane_model_provider=None).ai_enabled is False
    assert Settings(sane_model_provider="openai").ai_enabled is True


def test_ollama_is_the_older_name_for_local() -> None:
    settings = Settings(sane_model_provider="ollama", ollama_base_url="http://gpu-box:11434/")
    assert settings.model_provider == "local"
    assert settings.local_model_url == "http://gpu-box:11434/v1"


def test_local_url_and_unset_model_name() -> None:
    settings = Settings(
        sane_model_provider="local", sane_local_model_url="http://localhost:1234/v1/"
    )
    assert settings.local_model_url == "http://localhost:1234/v1"
    # Empty means the provider's own default model, not Anthropic's.
    assert settings.model_name == ""
