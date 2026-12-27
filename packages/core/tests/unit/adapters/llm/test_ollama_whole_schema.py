# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What Ollama is really sent for a tool, read from the request itself.

The Ollama client library keeps ``type``, ``items``, ``description`` and
``enum`` of a parameter and drops the rest, so a parameter that is an object
arrived with no fields: Extract JSON's model saw ``data: object`` and guessed.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from langchain_core.utils.function_calling import convert_to_openai_tool
from ollama._types import Tool
from pydantic import SecretStr

from chaoscypher_core.adapters.llm.providers.ollama_provider import OllamaProvider
from chaoscypher_core.adapters.llm.providers.ollama_whole_schema import WholeSchemaClient
from chaoscypher_core.adapters.llm.schema.extractor import StructuredExtractor
from chaoscypher_core.services.chat.engine.constants import ESSENTIAL_TOOL_NAMES
from chaoscypher_core.services.workflows.tools.engine.schema_registry import (
    get_essential_tool_schemas,
)
from chaoscypher_core.testing.checked_answers import checked_answers
from chaoscypher_core.utils.ollama_auth import server_address


CONFIG: dict[str, Any] = {
    "chat_provider": "ollama",
    "llm_max_concurrent": 1,
    "llm_reserved_interactive": 0,
    "llm_enable_priority": False,
    "llm_request_timeout": 30,
    "base_url": "http://ollama.test:11434",
    "ollama_chat_model": "made-up:1b",
    "ai_temperature": 0.0,
    "seed": 42,
    "stream_chunk_timeout": 30.0,
    "ollama_health_check_timeout": 5.0,
    "ollama_recovery_delay": 0.0,
}

PEOPLE: dict[str, Any] = {
    "type": "object",
    "properties": {
        "people": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "town": {"type": "string"}},
                "required": ["name"],
            },
        },
        "year": {"type": "integer", "minimum": 1000},
    },
    "required": ["people", "year"],
}


class _Ollama:
    """Answers every chat with one tool call and keeps what it was asked."""

    def __init__(self, answer: dict[str, Any]) -> None:
        self.asked: list[dict[str, Any]] = []
        self.keys: list[str | None] = []
        self.answer = answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(json.loads(request.content))
        self.keys.append(request.headers.get("Authorization"))
        call = {"function": {"name": "ExtractStructuredData", "arguments": self.answer}}
        reply = {
            "model": "made-up:1b",
            "message": {"role": "assistant", "content": "", "tool_calls": [call]},
            "done": True,
            "done_reason": "stop",
        }
        return httpx.Response(200, content=json.dumps(reply) + "\n")


def _provider(server: _Ollama, **config: Any) -> OllamaProvider:
    with checked_answers(server):
        provider = OllamaProvider(CONFIG | config)
        # built now, while the fake transport is in place
        provider._get_cached_llm(0.0, 512, reasoning=False)
    return provider


async def test_a_chat_still_carries_its_servers_key() -> None:
    address = "https://ollama.example.com"
    server = _Ollama({})
    provider = _provider(
        server,
        base_url=address,
        ollama_api_keys={server_address(address): SecretStr("made-up-key")},
    )
    await provider.chat(
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.0,
        max_tokens=512,
        enable_thinking=False,
    )
    assert server.keys == ["Bearer made-up-key"]


async def test_extract_json_sends_the_whole_schema_and_keeps_the_callers_names() -> None:
    answer = {"people": [{"name": "Tam", "town": "Ormsby"}], "year": 1820}
    server = _Ollama({"data": answer})
    llm = SimpleNamespace(
        chat_provider="ollama",
        extraction_temperature=0.0,
        llm_max_retries=3,
        extraction_max_tokens=512,
        thinking_for_extraction=False,
        seed=42,
    )
    provider = _provider(server)
    factory: Any = SimpleNamespace(
        settings=SimpleNamespace(llm=llm), get_chat_provider=lambda: provider
    )

    result = await StructuredExtractor(factory).extract_structured("Tam of Ormsby, 1820", PEOPLE)

    metadata = result.pop("_metadata")
    assert result == answer
    assert metadata["success"] is True
    [asked] = server.asked
    [tool] = asked["tools"]
    assert tool["function"]["parameters"]["properties"] == {"data": PEOPLE}


@pytest.mark.parametrize("stream", [False, True])
async def test_the_chat_tools_are_sent_as_before(stream: bool) -> None:
    """None nests an object, so chat's prompt, and every chat benchmark, stays as it was."""
    tools = get_essential_tool_schemas(ESSENTIAL_TOOL_NAMES)
    server = _Ollama({})

    answer = await _provider(server).chat(
        messages=[{"role": "user", "content": "hello"}],
        tools=tools,
        temperature=0.0,
        max_tokens=512,
        enable_thinking=False,
        stream=stream,
    )
    if stream:
        async for _chunk in answer:
            pass

    by_the_library = [
        Tool.model_validate(convert_to_openai_tool(tool)).model_dump(exclude_none=True)
        for tool in tools
    ]
    assert server.asked[0]["tools"] == by_the_library


async def test_the_client_takes_every_kind_of_tool_the_library_takes() -> None:
    def add(first: int) -> int:
        """Add one."""
        return first + 1

    parameters = {"type": "object", "properties": {"data": PEOPLE}, "required": ["data"]}
    whole = {"type": "function", "function": {"name": "whole", "parameters": parameters}}
    server = _Ollama({})

    async with httpx.AsyncClient(
        base_url="http://ollama.test:11434", transport=httpx.MockTransport(server)
    ) as connection:
        await WholeSchemaClient(connection).chat(
            model="made-up:1b", messages=[], tools=(tool for tool in (add, whole))
        )

    [by_name, sent] = server.asked[0]["tools"]
    assert by_name["function"]["name"] == "add"
    assert sent["function"]["parameters"]["properties"] == {"data": PEOPLE}


async def test_two_calls_at_once_keep_their_own_schemas() -> None:
    import asyncio

    def tool(field: str) -> dict[str, Any]:
        inner = {"type": "object", "properties": {field: {"type": "string"}}}
        parameters = {"type": "object", "properties": {"data": inner}, "required": ["data"]}
        return {
            "type": "function",
            "function": {"name": field, "description": field, "parameters": parameters},
        }

    server = _Ollama({})
    provider = _provider(server)
    await asyncio.gather(
        *(
            provider.chat(
                messages=[{"role": "user", "content": "hello"}],
                tools=[tool(field)],
                temperature=0.0,
                max_tokens=512,
                enable_thinking=False,
            )
            for field in ("first", "second")
        )
    )
    for asked in server.asked:
        [sent] = asked["tools"]
        name = sent["function"]["name"]
        assert list(sent["function"]["parameters"]["properties"]["data"]["properties"]) == [name]
    assert len(server.asked) == 2
