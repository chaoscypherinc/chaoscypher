# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The batch size an earlier version's VRAM preset saved, now that the setting reaches Ollama.

It was saved and never sent, so whoever picked a preset has a number in the file that
they never saw work. It must not start to work by itself; a number of their own must.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import structlog
import yaml

from chaoscypher_core.app_config import PRESET_BATCH_SIZES_NEVER_SENT, Settings
from chaoscypher_core.app_config.manager import ConfigManager
from chaoscypher_core.services.presets import get_preset_registry
from chaoscypher_core.settings import EngineSettings


def _file(tmp_path: Path, **llm: Any) -> Path:
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump({"llm": llm}), encoding="utf-8")
    return path


def _stored(manager: ConfigManager) -> dict[str, Any]:
    raw = yaml.safe_load(Path(manager.settings_path).read_text(encoding="utf-8"))
    return raw.get("llm") or {}


@pytest.mark.parametrize(("preset", "size"), sorted(PRESET_BATCH_SIZES_NEVER_SENT.items()))
def test_a_presets_old_number_is_512_now(tmp_path: Path, preset: str, size: int) -> None:
    path = _file(tmp_path, ollama_quick_preset=preset, ollama_num_batch=size, ollama_num_ctx=16384)
    llm = Settings.load_from_yaml(path).llm
    assert llm.ollama_num_batch == 512
    assert (llm.ollama_quick_preset, llm.ollama_num_ctx) == (preset, 16384)


def test_names_in_capitals_are_the_same_names(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text(
        "LLM:\n  OLLAMA_QUICK_PRESET: vram_24gb\n  OLLAMA_NUM_BATCH: 2048\n", encoding="utf-8"
    )
    assert Settings.load_from_yaml(path).llm.ollama_num_batch == 512


@pytest.mark.parametrize(
    "llm",
    [
        {"ollama_num_batch": 2048},  # no preset beside it
        {"ollama_num_batch": 1024, "ollama_quick_preset": "vram_24gb"},  # not the preset's number
        {"ollama_num_batch": 2048, "ollama_quick_preset": "my_own_card"},  # a preset of one's own
    ],
)
def test_a_number_somebody_set_stays(tmp_path: Path, llm: dict[str, Any]) -> None:
    manager = ConfigManager(settings_path=str(_file(tmp_path, **llm)))
    assert manager.get_settings().llm.ollama_num_batch == llm["ollama_num_batch"]
    manager.update_settings({"llm": {"ai_temperature": 0.5}})
    assert _stored(manager) == {**llm, "ai_temperature": 0.5}


def test_the_environments_number_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _file(tmp_path, ollama_quick_preset="vram_24gb", ollama_num_batch=2048)
    monkeypatch.setenv("CHAOSCYPHER_LLM__OLLAMA_NUM_BATCH", "2048")
    assert Settings.load_from_yaml(path).llm.ollama_num_batch == 2048


def test_the_next_save_takes_the_old_number_out_of_the_file(tmp_path: Path) -> None:
    path = _file(tmp_path, ollama_quick_preset="vram_24gb", ollama_num_batch=2048)
    manager = ConfigManager(settings_path=str(path))
    assert _stored(manager)["ollama_num_batch"] == 2048  # reading changes nothing
    manager.update_settings({"llm": {"ai_temperature": 0.5}})
    assert _stored(manager) == {"ollama_quick_preset": "vram_24gb", "ai_temperature": 0.5}


def test_the_same_number_chosen_now_is_kept(tmp_path: Path) -> None:
    """The file could not tell it from the preset's old one, so the preset's name goes.

    The settings are no longer that preset: it says 512.
    """
    path = _file(tmp_path, ollama_quick_preset="vram_24gb", ollama_num_batch=2048)
    manager = ConfigManager(settings_path=str(path))
    everything = manager.get_settings().model_dump(mode="json")["llm"]  # as the web page saves
    saved = manager.update_settings({"llm": {**everything, "ollama_num_batch": 2048}})
    assert saved.llm.ollama_num_batch == 2048
    assert saved.llm.ollama_quick_preset is None
    assert saved.preset_name_left_out == "vram_24gb"
    assert saved.overridden_by_environment == ()
    assert Settings.load_from_yaml(path).llm.ollama_num_batch == 2048


def test_an_emptied_number_is_512(tmp_path: Path) -> None:
    manager = ConfigManager(settings_path=str(_file(tmp_path, ollama_num_batch=1024)))
    saved = manager.update_settings({"llm": {"ollama_num_batch": None}})
    assert saved.llm.ollama_num_batch == 512
    assert "ollama_num_batch" not in _stored(manager)


def test_every_shipped_preset_asks_for_512() -> None:
    presets = get_preset_registry(EngineSettings()).list_presets()
    sizes = {p["name"]: p["ollama_settings"]["ollama_num_batch"] for p in presets if p["builtin"]}
    assert sizes == dict.fromkeys(PRESET_BATCH_SIZES_NEVER_SENT, 512)


def test_a_presets_name_beside_ones_own_number_says_why_it_is_left_out(tmp_path: Path) -> None:
    """The reason is the number, not the environment."""
    manager = ConfigManager(settings_path=str(_file(tmp_path, ollama_num_batch=2048)))
    saved = manager.update_settings({"llm": {"ollama_quick_preset": "vram_24gb"}})
    assert (saved.llm.ollama_num_batch, saved.llm.ollama_quick_preset) == (2048, None)
    assert saved.preset_name_left_out == "vram_24gb"
    assert saved.overridden_by_environment == ()
    assert manager.update_settings({"llm": {"ai_temperature": 0.5}}).preset_name_left_out is None


def test_the_log_says_that_a_presets_old_number_is_read_as_512(tmp_path: Path) -> None:
    path = _file(tmp_path, ollama_quick_preset="vram_24gb", ollama_num_batch=2048)
    with structlog.testing.capture_logs() as logs:
        Settings.load_from_yaml(path)
    (line,) = [e for e in logs if e["event"] == "preset_batch_size_read_as_default"]
    assert (line["saved"], line["used"]) == (2048, 512)
