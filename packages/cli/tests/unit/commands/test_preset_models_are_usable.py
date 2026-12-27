# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Every chat and extraction model a VRAM preset sets is a model we know can do the job.

Known means: in the benchmark's model registry, not marked as lacking tool calling,
and measured on the leaderboard the model picker reads (``modelScores.json``). A
model that is not measured yet has to be named in ``NOT_YET_MEASURED``. Which model
ranks best is not checked: picking the defaults is a product call. Vision models are
left out, because neither the registry nor the leaderboard covers them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from chaoscypher_cli.benchmark.models_registry import load_registry
from chaoscypher_cli.commands.setup import VRAM_PRESETS, _get_vram_preset_settings


MODEL_SCORES = (
    Path(__file__).resolve().parents[4] / "interface" / "src" / "data" / "modelScores.json"
)

# The preset models without a leaderboard row; the picker lists them the same way.
NOT_YET_MEASURED = {"gpt-oss:120b"}


@pytest.fixture(scope="module")
def scores() -> dict[str, dict[str, Any]]:
    if not MODEL_SCORES.exists():
        pytest.skip("packages/interface/src is not in this tree")
    return {m["id"]: m for m in json.loads(MODEL_SCORES.read_text(encoding="utf-8"))["models"]}


def _faults(model: str, board: str, scores: dict[str, dict[str, Any]]) -> list[str]:
    """Why ``model`` is no preset default; ``board`` is its result in a scores row."""
    faults = []
    entry = load_registry().get(f"ollama/{model}")
    if entry is None:
        faults.append("not in models_registry.yaml")
    elif entry.tools is False:
        faults.append("no tool calling")
    row = scores.get(model)
    if row is not None and row["tools"] is False:
        faults.append("no tool calling on the leaderboard")
    measured = row is not None and row[board] is not None and not row[board].get("timed_out")
    if not measured and model not in NOT_YET_MEASURED:
        faults.append(f"no finished {board} result on the leaderboard")
    return faults


@pytest.mark.parametrize("preset", [str(row["preset"]) for row in VRAM_PRESETS])
def test_the_preset_models_are_known_to_work(
    preset: str, scores: dict[str, dict[str, Any]]
) -> None:
    settings = _get_vram_preset_settings(preset)
    assert _faults(settings["ollama_chat_model"], "chat", scores) == []
    assert _faults(settings["ollama_extraction_model"], "chunks", scores) == []


def test_a_measured_model_leaves_the_unmeasured_list(scores: dict[str, dict[str, Any]]) -> None:
    assert NOT_YET_MEASURED.isdisjoint(scores)


def test_the_guard_refuses_a_model_nobody_checked(scores: dict[str, dict[str, Any]]) -> None:
    assert _faults("made-up:1b", "chat", scores) == [
        "not in models_registry.yaml",
        "no finished chat result on the leaderboard",
    ]
    without_tools = next(e.model for e in load_registry().values() if e.tools is False)
    assert "no tool calling" in _faults(without_tools, "chat", scores)
