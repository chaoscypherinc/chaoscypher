# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The batch size in every request that makes an Ollama model write, read from the request itself.

``llm.ollama_num_batch`` was a setting, a field in the web app and a line in every
preset, and langchain-ollama dropped it: Ollama picked a size by itself, and the same
model can answer differently at another one.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from chaoscypher_core.adapters.llm.factory import ProviderFactory
from chaoscypher_core.adapters.llm.load_balancer import OllamaLoadBalancer
from chaoscypher_core.adapters.llm.providers.ollama_provider import ollama_load_options
from chaoscypher_core.adapters.llm.schema.extractor import StructuredExtractor
from chaoscypher_core.services.vision import VisionService, create_vision_provider
from chaoscypher_core.settings import (
    CacheSettings,
    CacheStoreSettings,
    EngineSettings,
    LLMSettings,
    OllamaInstance,
)
from chaoscypher_core.testing.checked_answers import checked_answers
from chaoscypher_core.utils.decoding import TurnDecoding, decoding_override


SCHEMA: dict[str, Any] = {"type": "object", "properties": {"name": {"type": "string"}}}
TOOL: dict[str, Any] = {
    "type": "function",
    "function": {"name": "look", "description": "Look.", "parameters": SCHEMA},
}
HELLO = [{"role": "user", "content": "hello"}]


class _Ollama:
    """Answers every chat and keeps the body of each request; refuses thinking when asked to."""

    def __init__(self, *, thinks: bool = True) -> None:
        self.asked: list[dict[str, Any]] = []
        self.thinks = thinks

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        body = json.loads(request.content)
        self.asked.append(body)
        if body.get("think") and not self.thinks:
            return httpx.Response(400, json={"error": "made-up:1b does not support thinking"})
        message: dict[str, Any] = {"role": "assistant", "content": "x"}
        if body.get("tools"):
            name = body["tools"][0]["function"]["name"]
            call = {"function": {"name": name, "arguments": {"data": {"name": "Tam"}}}}
            message = {"role": "assistant", "content": "", "tool_calls": [call]}
        reply = {"model": "made-up:1b", "message": message, "done": True, "done_reason": "stop"}
        return httpx.Response(200, content=json.dumps(reply) + "\n")

    @property
    def sizes(self) -> list[Any]:
        """``options.num_batch`` of every request, None where there is none."""
        return [body["options"].get("num_batch") for body in self.asked]


def _settings(**llm: Any) -> EngineSettings:
    """The product's settings, without its completion cache: every call reaches the server."""
    uncached = CacheSettings(completions=CacheStoreSettings(enabled=False))
    return EngineSettings(llm=LLMSettings(ollama_chat_model="made-up:1b", **llm), cache=uncached)


def _provider(**llm: Any) -> Any:
    """The provider the product builds from its settings."""
    return ProviderFactory(_settings(**llm)).get_chat_provider()


@pytest.mark.parametrize("thinks", [True, False], ids=["thinks", "thinking refused"])
@pytest.mark.parametrize("tools", [None, [TOOL]], ids=["no tools", "tools"])
@pytest.mark.parametrize("stream", [False, True], ids=["whole", "stream"])
async def test_every_form_of_a_chat_asks_for_512(
    stream: bool, tools: list[dict[str, Any]] | None, thinks: bool
) -> None:
    """Also the second request, after a model refused to think."""
    server = _Ollama(thinks=thinks)
    with checked_answers(server):
        answer = await _provider().chat(
            messages=HELLO, tools=tools, stream=stream, enable_thinking=True, max_tokens=64
        )
        if stream:
            async for _chunk in answer:
                pass
    assert server.sizes == ([512] if thinks else [512, 512])


async def test_a_number_somebody_set_is_sent_beside_the_other_options() -> None:
    server = _Ollama()
    with checked_answers(server):
        await _provider(
            ollama_num_batch=1024, ollama_num_ctx=8192, ollama_num_thread=4, ai_temperature=0.0
        ).chat(messages=HELLO, max_tokens=64, enable_thinking=False)
    options = server.asked[0]["options"]
    assert options.pop("seed") is not None
    assert options == {
        "num_batch": 1024,
        "num_ctx": 8192,
        "num_thread": 4,
        "num_predict": 64,
        "temperature": 0.0,
    }


async def test_one_model_is_asked_with_one_set_of_load_options() -> None:
    """Ollama loads a model again when a request names another size than the loaded one has.

    So chat, a retry with other decoding, extraction and pictures all have to agree.
    """
    server = _Ollama()
    settings = _settings(ollama_num_ctx=8192, ollama_num_thread=4)
    factory = ProviderFactory(settings)
    with checked_answers(server):
        await factory.get_chat_provider().chat(messages=HELLO, enable_thinking=False)
        with decoding_override(TurnDecoding(seed=43, temperature=0.7, attempt=1)):
            await factory.get_extraction_provider().chat(messages=HELLO, enable_thinking=False)
        await StructuredExtractor(factory).extract_structured("Tam", SCHEMA)
        pictures = VisionService(create_vision_provider(settings, "made-up:1b"))
        await pictures.describe_image(b"\x89PNG", max_tokens=64)
    assert len(server.asked) == 4
    load = [
        {name: body["options"].get(name) for name in ("num_batch", "num_ctx", "num_thread")}
        for body in server.asked
    ]
    assert load == [ollama_load_options(settings.llm)] * 4
    assert load[0] == {"num_batch": 512, "num_ctx": 8192, "num_thread": 4}


async def test_every_server_behind_the_load_balancer_is_asked_for_it() -> None:
    server = _Ollama()
    llm = LLMSettings(
        ollama_chat_model="made-up:1b",
        ollama_instances=[
            OllamaInstance(id=name, name=name, base_url=f"http://{name}.test:11434")
            for name in ("one", "two")
        ],
    )
    with checked_answers(server):
        balancer = OllamaLoadBalancer()
        await balancer.reload_config(llm)
        for provider in balancer._providers.values():
            await provider.chat(messages=HELLO, enable_thinking=False)
    assert server.sizes == [512, 512]


@pytest.mark.parametrize("unset", [None, 0, -1])
def test_there_is_no_unset_batch_size(unset: int | None) -> None:
    """Older files hold an explicit null, and the web app sends one for an emptied field."""
    assert LLMSettings().ollama_num_batch == 512
    assert LLMSettings(ollama_num_batch=unset).ollama_num_batch == 512
