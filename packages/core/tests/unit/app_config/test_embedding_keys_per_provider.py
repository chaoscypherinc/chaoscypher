# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Each embedding provider has its own key and endpoint: a switch sends neither to another."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from structlog.testing import capture_logs

from chaoscypher_core.adapters.embedding.factory import _build_embedding_provider
from chaoscypher_core.app_config import Settings, mask_settings_dict
from chaoscypher_core.app_config.manager import ConfigManager


def _manager(tmp_path: Path, embedding: dict[str, str]) -> ConfigManager:
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump({"embedding": embedding}), encoding="utf-8")
    return ConfigManager(settings_path=str(path))


def test_a_switch_does_not_carry_the_key_or_the_endpoint(tmp_path: Path) -> None:
    """OpenAI's key went to Google (or to the OpenAI proxy) after a switch to Gemini."""
    manager = _manager(
        tmp_path,
        {
            "provider": "openai",
            "model": "m",
            "openai_api_key": "openai-key",  # pragma: allowlist secret
            "openai_api_base": "https://proxy.example",
        },
    )
    before = _build_embedding_provider(manager.get_settings())
    assert (before.api_key, before.api_base) == ("openai-key", "https://proxy.example")

    manager.update_settings({"embedding": {"provider": "gemini"}})
    with pytest.raises(ValueError, match="API key required for gemini"):
        _build_embedding_provider(manager.get_settings())

    own_key = {"gemini_api_key": "gemini-key"}  # pragma: allowlist secret
    manager.update_settings({"embedding": own_key})
    after = _build_embedding_provider(manager.get_settings())
    assert after.api_key == own_key["gemini_api_key"]
    assert "proxy.example" not in after.api_base

    manager.update_settings({"embedding": {"provider": "openai"}})
    back = _build_embedding_provider(manager.get_settings())
    assert back.api_key == "openai-key"  # pragma: allowlist secret


@pytest.mark.parametrize("provider", ["openai", "gemini"])
def test_a_key_stored_today_stays_with_the_active_provider(tmp_path: Path, provider: str) -> None:
    """The one shared key becomes that provider's, in memory and at the next save."""
    manager = _manager(
        tmp_path,
        {
            "provider": provider,
            "api_key": "stored",  # pragma: allowlist secret
            "api_base": "https://proxy.example",
        },
    )
    embedding = manager.get_settings().embedding
    assert embedding.api_key is not None
    assert embedding.api_key.get_secret_value() == "stored"
    assert embedding.api_base == "https://proxy.example"
    other = "gemini" if provider == "openai" else "openai"
    assert getattr(embedding, f"{other}_api_key") is None

    manager.update_settings({"embedding": {"ollama_instance_id": "gpu"}})
    stored = yaml.safe_load(Path(manager.settings_path).read_text(encoding="utf-8"))["embedding"]
    assert stored[f"{provider}_api_key"] == "stored"  # pragma: allowlist secret
    assert "api_key" not in stored


def test_an_ollama_endpoint_is_kept_and_an_unattributable_key_is_not(tmp_path: Path) -> None:
    """A key beside a provider that takes none says nothing about whose it is."""
    embedding = (
        _manager(
            tmp_path,
            {
                "provider": "ollama",
                "api_key": "whose",  # pragma: allowlist secret
                "api_base": "http://embedder:11434",
            },
        )
        .get_settings()
        .embedding
    )
    assert embedding.api_base == "http://embedder:11434"
    assert embedding.openai_api_key is None
    assert embedding.gemini_api_key is None


def _copies(manager: ConfigManager) -> list[Path]:
    return sorted(Path(manager.settings_path).parent.glob("*.before_embedding_keys_*"))


def test_the_file_is_copied_once_before_an_unplaced_key_is_lost(tmp_path: Path) -> None:
    """The first save drops the key from the file; it used to be gone for good."""
    embedding = {"provider": "local", "api_key": "whose"}  # pragma: allowlist secret
    manager = _manager(tmp_path, embedding)
    before = Path(manager.settings_path).read_text(encoding="utf-8")
    manager.load_settings()
    assert _copies(manager) == []  # reading loses nothing

    with capture_logs() as logs:
        manager.update_settings({"embedding": {"ollama_instance_id": "gpu"}})
        manager.update_settings({"embedding": {"ollama_instance_id": "cpu"}})

    (copy,) = _copies(manager)
    assert copy.read_text(encoding="utf-8") == before
    assert copy.stat().st_mode & 0o777 == 0o600
    named = [log["path"] for log in logs if log["event"] == "embedding_shared_setting_kept_in_copy"]
    assert named == [str(copy)]
    assert "whose" not in Path(manager.settings_path).read_text(encoding="utf-8")


def test_a_placed_key_needs_no_copy(tmp_path: Path) -> None:
    """The key moves to its provider's name in the same file."""
    embedding = {"provider": "openai", "api_key": "stored"}  # pragma: allowlist secret
    manager = _manager(tmp_path, embedding)
    manager.update_settings({"embedding": {"ollama_instance_id": "gpu"}})
    assert _copies(manager) == []


@pytest.mark.parametrize("provider", ["local", "ollama"])
def test_a_key_that_names_its_vendor_goes_there(tmp_path: Path, provider: str) -> None:
    """Google's keys start with AIza; ``sk-`` is used by many vendors and says nothing."""
    parked = "AIza-parked"  # pragma: allowlist secret
    manager = _manager(tmp_path, {"provider": provider, "api_key": parked})
    embedding = manager.get_settings().embedding
    assert embedding.gemini_api_key is not None
    assert embedding.gemini_api_key.get_secret_value() == parked
    assert embedding.openai_api_key is None
    manager.update_settings({"embedding": {"ollama_instance_id": "gpu"}})
    assert _copies(manager) == []


def test_an_unset_key_is_not_written(tmp_path: Path) -> None:
    """v0.8.0 refuses a file that names the new keys, so one save barred the way back."""
    manager = _manager(tmp_path, {"provider": "local"})
    manager.update_settings({"embedding": {"ollama_instance_id": "gpu"}})
    stored = yaml.safe_load(Path(manager.settings_path).read_text(encoding="utf-8"))
    assert stored["embedding"] == {"provider": "local", "ollama_instance_id": "gpu"}


def test_an_own_key_wins_over_the_shared_one(tmp_path: Path) -> None:
    """The old name never overwrites a key set under the new one."""
    embedding = (
        _manager(
            tmp_path,
            {
                "provider": "openai",
                "api_key": "old",  # pragma: allowlist secret
                "openai_api_key": "new",  # pragma: allowlist secret
            },
        )
        .get_settings()
        .embedding
    )
    assert embedding.openai_api_key is not None
    assert embedding.openai_api_key.get_secret_value() == "new"


def test_both_keys_are_masked() -> None:
    """Neither key leaves through the settings API or a diagnostics bundle."""
    settings = Settings(embedding={"openai_api_key": "one", "gemini_api_key": "two"})
    masked = mask_settings_dict(settings.model_dump(), secret_keys=())["embedding"]
    assert masked["openai_api_key"] == masked["gemini_api_key"] == "configured"
