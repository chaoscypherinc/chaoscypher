# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Regression tests for the 2026-12-07 section audit of the llm slice.

- ``LLMProvider.chat`` passed ``enable_thinking`` to the load-balancer path
  twice (by name and inside ``**kwargs``), so every non-streaming chat that
  named it raised ``TypeError`` once more than one Ollama instance was
  configured. That is every queued chat: the queue forwards its kwargs.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("enable_thinking", [True, False])
async def test_chat_through_the_load_balancer_accepts_enable_thinking(
    enable_thinking: bool,
) -> None:
    from chaoscypher_core.adapters.llm.provider import LLMProvider

    chat_provider = MagicMock()
    chat_provider.chat = AsyncMock(
        return_value={
            "content": "ok",
            "tool_calls": None,
            "thinking": None,
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
    )

    @asynccontextmanager
    async def acquire_instance(**_: Any) -> Any:
        yield "gpu2", chat_provider

    provider = LLMProvider.__new__(LLMProvider)
    provider.settings = SimpleNamespace(
        llm=SimpleNamespace(
            chat_provider="ollama",
            ollama_chat_model="m",
            enable_token_cost_tracking=False,
        )
    )
    provider._provider_factory = MagicMock()
    provider._provider_factory.acquire_instance = acquire_instance
    provider.managers = {}

    with patch.object(LLMProvider, "_uses_load_balancer", return_value=True):
        response = await provider.chat(
            messages=[{"role": "user", "content": "hi"}],
            enable_thinking=enable_thinking,
            temperature=0.1,
            high_priority=True,
        )

    assert response.content == "ok"
    call_kwargs = chat_provider.chat.await_args.kwargs
    assert call_kwargs["enable_thinking"] is enable_thinking
    assert call_kwargs["temperature"] == 0.1
    assert call_kwargs["high_priority"] is True
