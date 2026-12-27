# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Every provider's tool calls carry an id, streamed or not.

OpenAI-compatible servers (llama.cpp, LM Studio, vLLM behind ``openai_base_url``)
may send a tool call without one. The approval question, the tool result and the
next request all name the call by its id, so the adapter makes one when none came.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.messages.tool import tool_call_chunk

from chaoscypher_core.adapters.llm.providers.anthropic_provider import AnthropicProvider
from chaoscypher_core.adapters.llm.providers.gemini_provider import GeminiProvider
from chaoscypher_core.adapters.llm.providers.ollama_provider import OllamaProvider
from chaoscypher_core.adapters.llm.providers.openai_provider import OpenAIProvider
from chaoscypher_core.adapters.llm.utils import (
    convert_to_langchain_messages,
    format_tool_calls_response,
)


_PROVIDERS = "chaoscypher_core.adapters.llm.providers"
_KEY = "made-up-key"  # gitleaks:allow (made up)  # pragma: allowlist secret

_CASES = {
    "openai": (
        OpenAIProvider,
        f"{_PROVIDERS}.openai_provider.ChatOpenAI",
        {
            "openai_api_key": _KEY,
            "openai_base_url": "http://localhost:8080/v1",
            "openai_chat_model": "gpt-4",
        },
    ),
    "anthropic": (
        AnthropicProvider,
        f"{_PROVIDERS}.anthropic_provider.ChatAnthropic",
        {"anthropic_api_key": _KEY, "anthropic_chat_model": "claude-sonnet-5-6"},
    ),
    "gemini": (
        GeminiProvider,
        f"{_PROVIDERS}.gemini_provider.ChatGoogleGenerativeAI",
        {"gemini_api_key": _KEY, "gemini_chat_model": "gemini-2.5-flash"},
    ),
    "ollama": (
        OllamaProvider,
        f"{_PROVIDERS}.ollama_provider.ChatOllama",
        {
            "base_url": "http://localhost:11434",
            "ollama_chat_model": "qwen3:0.6b",
            "stream_chunk_timeout": 30.0,
            "ollama_health_check_timeout": 5.0,
            "ollama_recovery_delay": 0.0,
        },
    ),
}


def _model(streamed: AIMessageChunk, whole: AIMessage) -> MagicMock:
    """A LangChain chat model that answers with ``streamed`` or ``whole``."""

    async def _stream(_messages: Any) -> Any:
        yield streamed

    model = MagicMock()
    model.bind.return_value = model
    model.bind_tools.return_value = model
    model.astream = MagicMock(side_effect=_stream)
    model.ainvoke = AsyncMock(return_value=whole)
    return model


async def _calls(name: str, stream: bool, model: MagicMock) -> list[dict[str, Any]]:
    """The tool calls provider ``name`` hands on for the answer of ``model``."""
    provider_class, target, config = _CASES[name]
    with patch(target, return_value=model):
        provider = provider_class(
            {
                "chat_provider": name,
                "llm_max_concurrent": 1,
                "llm_reserved_interactive": 0,
                "llm_enable_priority": False,
                "llm_request_timeout": 30,
                **config,
            }
        )
        answer = await provider.chat(
            messages=[{"role": "user", "content": "hi"}],
            tools=[{"name": "delete_node"}],
            stream=stream,
        )
        if stream:
            [done] = [chunk async for chunk in answer if chunk["type"] == "done"]
            return done["tool_calls"]
        return answer["tool_calls"]


@pytest.mark.parametrize("stream", [True, False], ids=["stream", "whole"])
@pytest.mark.parametrize("name", list(_CASES))
@pytest.mark.parametrize("text", ['{"node_id": "a", "la', '{"node_id": "a"', "delete all", "[1]"])
async def test_arguments_that_do_not_parse_leave_the_provider_as_written(
    text: str, name: str, stream: bool
) -> None:
    """LangChain mends a cut-off call and drops a hopeless one; the chat must refuse both."""
    good = '{"node_id": "b"}'
    model = _model(
        AIMessageChunk(
            content="",
            tool_call_chunks=[
                {"name": "delete_node", "args": good, "id": "ok", "index": 0},
                {"name": "delete_node", "args": text, "id": "bad", "index": 1},
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[{"name": "delete_node", "args": {"node_id": "b"}, "id": "ok"}],
            invalid_tool_calls=[{"name": "delete_node", "args": text, "id": "bad", "error": "x"}],
        ),
    )
    calls = await _calls(name, stream, model)
    assert [(c["id"], c["function"]["arguments"]) for c in calls] == [
        ("ok", {"node_id": "b"}),
        ("bad", text),
    ]


@pytest.mark.parametrize("stream", [True, False], ids=["stream", "whole"])
@pytest.mark.parametrize("name", list(_CASES))
async def test_a_call_that_came_without_an_id_leaves_the_provider_with_one(
    name: str, stream: bool
) -> None:
    model = _model(
        AIMessageChunk(
            content="",
            tool_call_chunks=[
                {"name": "delete_node", "args": '{"node_id": "a"}', "id": None, "index": 0},
                {"name": "delete_node", "args": '{"node_id": "b"}', "id": None, "index": 1},
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "delete_node", "args": {"node_id": "a"}, "id": None},
                {"name": "delete_node", "args": {"node_id": "b"}, "id": None},
            ],
        ),
    )
    ids = [call["id"] for call in await _calls(name, stream, model)]
    assert len(ids) == 2
    assert all(isinstance(i, str) and i for i in ids)
    assert ids[0] != ids[1]
    # OpenAI refuses an id over 40 characters when the call is sent back to it.
    assert all(len(i) <= 40 for i in ids)


def test_an_id_that_came_is_kept() -> None:
    message = AIMessage(content="", tool_calls=[{"id": "call_1", "name": "x", "args": {}}])
    [call] = format_tool_calls_response(message) or []
    assert call["id"] == "call_1"


@pytest.mark.parametrize(
    "message",
    [
        AIMessageChunk(
            content="",
            tool_call_chunks=[tool_call_chunk(name=None, args='{"a": 1}', id="c", index=0)],
        ),
        AIMessage(
            content="",
            invalid_tool_calls=[{"name": None, "args": '{"a": 1', "id": "c", "error": "x"}],
        ),
    ],
    ids=["stream", "whole"],
)
def test_a_call_without_a_name_can_be_sent_back(message: AIMessage) -> None:
    """The name None made the next request fail, and the turn with it."""
    calls = format_tool_calls_response(message) or []
    assert calls[0]["function"]["name"] == ""
    stored = [{"id": "c", "function": {"name": None, "arguments": "{}"}}]
    for tool_calls in (calls, stored):
        assert convert_to_langchain_messages([{"role": "assistant", "tool_calls": tool_calls}])


def test_an_answer_without_calls_has_none() -> None:
    assert format_tool_calls_response(AIMessage(content="hi")) is None
    assert format_tool_calls_response(AIMessageChunk(content="hi")) is None
    assert format_tool_calls_response(None) is None
