# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The thinking probe's own requests, read as they go out."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from chaoscypher_cli.benchmark import thinking_probe
from chaoscypher_core.app_config import Settings
from chaoscypher_core.settings import LLMSettings
from chaoscypher_core.testing.checked_answers import checked_answers


async def test_the_probe_asks_for_the_model_as_the_run_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ollama loads a model again for a request with other load options than the last one's."""
    llm = LLMSettings(ollama_num_ctx=8192, ollama_num_batch=1024)
    monkeypatch.setattr(thinking_probe, "get_settings", lambda: Settings(llm=llm))
    asked: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append(body)
        return httpx.Response(200, json={"message": {"thinking": "hm" if body["think"] else ""}})

    with checked_answers(answer):
        verdict = await thinking_probe.probe_thinking("made-up:1b")
    assert verdict == {"thinks_when_asked": True, "obeys_think_false": True}
    assert [body["options"] for body in asked] == [
        {"num_ctx": 8192, "num_batch": 1024, "seed": 42, "temperature": 0}
    ] * 2
