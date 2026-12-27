# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The one "a model is configured" rule: setup done, and a provider with what it needs."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import yaml

from chaoscypher_core import ChaosCypher, Engine
from chaoscypher_core.app_config import Settings
from chaoscypher_core.app_config.engine_factory import build_engine_settings
from chaoscypher_core.app_config.manager import ConfigManager
from chaoscypher_core.mcp.memory_link import extraction_model_configured
from chaoscypher_core.services.llm.configured import (
    llm_configured,
    model_configured,
    setup_completed,
)
from chaoscypher_core.settings import EngineSettings, LLMSettings


@pytest.mark.parametrize(
    ("provider", "keys", "expected"),
    [
        ("ollama", {}, True),
        ("openai", {}, False),
        ("openai", {"openai_api_key": "sk-test"}, True),  # pragma: allowlist secret
        ("anthropic", {}, False),
        ("anthropic", {"anthropic_api_key": "sk-test"}, True),  # pragma: allowlist secret
        ("gemini", {}, False),
        ("gemini", {"gemini_api_key": "g-test"}, True),  # pragma: allowlist secret
        ("", {}, False),
        ("mystery", {"openai_api_key": "sk-test"}, False),  # pragma: allowlist secret
    ],
)
def test_the_provider_and_key_table(provider: str, keys: dict[str, str], expected: bool) -> None:
    llm = LLMSettings(chat_provider=provider, **keys)  # type: ignore[arg-type]

    assert llm_configured(llm, setup_done=True) is expected


def test_setup_not_done_is_never_configured() -> None:
    assert llm_configured(LLMSettings(chat_provider="ollama"), setup_done=False) is False


@pytest.fixture
def no_env_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(NESTED, raising=False)
    monkeypatch.delenv("CHAOSCYPHER_LLM_PROVIDER", raising=False)


NESTED = "CHAOSCYPHER_LLM__CHAT_PROVIDER"


def _loaded(data_dir: Path) -> LLMSettings:
    """What the CLI, the MCP server and the workers hand to an engine."""
    settings = Settings.load_from_yaml(data_dir / "settings.yaml")
    return build_engine_settings(settings).llm


@pytest.mark.usefixtures("no_env_provider")
@pytest.mark.parametrize(
    ("variables", "expected"),
    [
        ({NESTED: "ollama"}, True),
        ({"CHAOSCYPHER_LLM__chat_provider": "ollama"}, True),
        ({"CHAOSCYPHER_llm__chat_provider": "ollama"}, True),
        # The loader takes neither, so neither names a provider.
        ({"chaoscypher_llm__chat_provider": "ollama"}, False),
        ({"chaoscypher_llm_provider": "ollama"}, False),
        ({"CHAOSCYPHER_LLM_PROVIDER": "ollama"}, True),
        ({NESTED: ""}, False),
        ({"CHAOSCYPHER_LLM__OLLAMA_CHAT_MODEL": "m"}, False),
        ({}, False),
    ],
)
def test_a_provider_named_in_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variables: dict[str, str], expected: bool
) -> None:
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    assert setup_completed(tmp_path) is expected
    assert model_configured(_loaded(tmp_path), tmp_path) is expected


@pytest.mark.usefixtures("no_env_provider")
def test_a_provider_named_in_capitals_in_the_file(tmp_path: Path) -> None:
    """The loader takes keys in any case, so the rule does too."""
    _write(tmp_path, {"LLM": {"CHAT_PROVIDER": "ollama"}})
    assert setup_completed(tmp_path) is True
    assert model_configured(_loaded(tmp_path), tmp_path) is True


@pytest.mark.usefixtures("no_env_provider")
@pytest.mark.parametrize(
    "arguments",
    [
        {"settings": EngineSettings(llm=LLMSettings(chat_provider="ollama"))},
        {"provider": "ollama"},
        {"api_key": "sk-ant-made-up"},  # pragma: allowlist secret
    ],
)
def test_a_provider_given_to_the_engine_in_code(tmp_path: Path, arguments: dict[str, Any]) -> None:
    with closing(Engine(data_dir=tmp_path / "databases" / "default", **arguments)) as engine:
        assert extraction_model_configured(engine.settings) is True


@pytest.mark.usefixtures("no_env_provider")
def test_a_provider_given_to_configure(tmp_path: Path) -> None:
    ChaosCypher.configure(provider="ollama")
    try:
        with closing(Engine(data_dir=tmp_path / "databases" / "default")) as engine:
            assert extraction_model_configured(engine.settings) is True
    finally:
        ChaosCypher.reset()


@pytest.mark.usefixtures("no_env_provider")
def test_an_install_that_named_no_provider_has_no_model(tmp_path: Path) -> None:
    """The default provider is Ollama; nobody chose it, so it is not called."""
    with closing(Engine(data_dir=tmp_path / "databases" / "default", chunk_size=512)) as engine:
        assert extraction_model_configured(engine.settings) is False

    manager = ConfigManager(str(tmp_path / "settings.yaml"))
    saved = manager.update_settings({"dark_mode": False, "llm": {"ollama_chat_model": "m"}})
    assert model_configured(build_engine_settings(saved).llm, tmp_path) is False


def _write(data_dir: Path, data: object) -> None:
    (data_dir / "settings.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.mark.usefixtures("no_env_provider")
def test_setup_completed_flag(tmp_path: Path) -> None:
    _write(tmp_path, {"setup_completed": True})
    assert setup_completed(tmp_path) is True


@pytest.mark.usefixtures("no_env_provider")
def test_setup_completed_by_an_explicit_chat_provider(tmp_path: Path) -> None:
    _write(tmp_path, {"llm": {"chat_provider": "ollama"}})
    assert setup_completed(str(tmp_path)) is True


@pytest.mark.usefixtures("no_env_provider")
def test_setup_not_completed_with_nothing(tmp_path: Path) -> None:
    assert setup_completed(tmp_path) is False


def test_setup_completed_by_the_env_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHAOSCYPHER_LLM_PROVIDER", "ollama")
    assert setup_completed(tmp_path) is True


@pytest.mark.usefixtures("no_env_provider")
def test_model_configured_needs_both(tmp_path: Path) -> None:
    llm = LLMSettings()
    assert model_configured(llm, tmp_path) is False
    assert model_configured(LLMSettings(chat_provider="openai"), tmp_path) is False
    _write(tmp_path, {"setup_completed": True})
    assert model_configured(llm, tmp_path) is True
    assert model_configured(LLMSettings(chat_provider="openai"), tmp_path) is False
