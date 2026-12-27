# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The context window of Ollama embedding requests: named, raised when needed, never a silent cut."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from structlog.testing import capture_logs

from chaoscypher_core.adapters.embedding import ollama_provider
from chaoscypher_core.adapters.embedding.factory import create_embedding_provider
from chaoscypher_core.adapters.embedding.ollama_provider import (
    DEFAULT_CONTEXT_TOKENS,
    OllamaEmbeddingProvider,
)
from chaoscypher_core.exceptions import EmbeddingTextTooLongError, LLMError
from chaoscypher_core.settings import EngineSettings


TOO_LONG = "the input length exceeds the context length"  # Ollama 0.40.26, status 400


@pytest.fixture(autouse=True)
def _no_raised_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ollama_provider, "_raised_windows", {})


class _Ollama:
    """A server that reads one token per character, and refuses a text above the window.

    Like the real one it caps the window at the model's limit, and cuts when it may.
    """

    def __init__(self, limit: int | None = 32768) -> None:
        self.limit = limit
        self.asked: list[int] = []
        self.shows = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body: dict[str, Any] = json.loads(request.content)
        if request.url.path == "/api/show":
            self.shows += 1
            if self.limit is None:
                return httpx.Response(500, text="no")
            return httpx.Response(200, json={"model_info": {"qwen3.context_length": self.limit}})
        window = min(body["options"]["num_ctx"], self.limit or 10**9)
        self.asked.append(body["options"]["num_ctx"])
        texts = [body["input"]] if isinstance(body["input"], str) else body["input"]
        if body.get("truncate", True):
            texts = [t[:window] for t in texts]
        if any(len(t) > window for t in texts):
            return httpx.Response(400, json={"error": TOO_LONG})
        return httpx.Response(200, json={"embeddings": [[float(len(t)), 1.0] for t in texts]})


def _provider(server: _Ollama, num_ctx: int | None = None) -> OllamaEmbeddingProvider:
    provider = OllamaEmbeddingProvider("m", 2, "http://h:11434", num_ctx=num_ctx)
    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return provider


@pytest.mark.asyncio
async def test_every_request_names_its_window() -> None:
    server = _Ollama()
    provider = _provider(server)
    await provider.embed("short")
    await provider.batch_embed(["a", "b", "c"], batch_size=2)
    assert server.asked == [DEFAULT_CONTEXT_TOKENS] * 3
    assert server.shows == 0


@pytest.mark.asyncio
async def test_a_text_that_does_not_fit_raises_the_window_and_is_read_whole() -> None:
    server = _Ollama()
    provider = _provider(server)
    result = await provider.batch_embed(["a", "b" * 5000])
    whole = await _provider(_Ollama(), num_ctx=32768).batch_embed(["a", "b" * 5000])
    assert result.embeddings == whole.embeddings
    assert server.asked == [4096, 8192]
    # it stays there: going back would load the model again for every long text
    await provider.embed("short")
    assert server.asked[-1] == 8192


@pytest.mark.asyncio
async def test_a_very_long_text_goes_near_its_size_at_once() -> None:
    server = _Ollama(limit=131072)
    await _provider(server).embed("b" * 60000)
    assert server.asked == [4096, 16384, 32768, 65536]
    assert server.shows == 1


@pytest.mark.asyncio
async def test_longer_than_the_model_can_read_is_refused() -> None:
    server = _Ollama(limit=6000)
    provider = _provider(server)
    with pytest.raises(LLMError, match=r"7,000 characters .* m can read \(6,000 tokens\)"):
        await provider.embed("b" * 7000)
    assert server.asked == [4096, 6000]
    # the refused text leaves the window as it was
    await provider.embed("short")
    assert server.asked[-1] == 4096
    # a model with less than the window asked for: one refusal, no second load
    small = _Ollama(limit=2048)
    with pytest.raises(LLMError, match=r"2,048 tokens"):
        await _provider(small).embed("b" * 3000)
    assert small.asked == [4096]


@pytest.mark.asyncio
async def test_a_size_the_user_set_wins() -> None:
    server = _Ollama()
    provider = _provider(server, num_ctx=1024)
    await provider.embed("b" * 1000)
    with pytest.raises(
        EmbeddingTextTooLongError,
        match=r"1,024 tokens set in embedding\.ollama_num_ctx: set a larger number .*32,768",
    ):
        await provider.embed("b" * 1025)
    assert set(server.asked) == {1024}


@pytest.mark.asyncio
async def test_a_set_size_above_the_models_limit_names_the_limit() -> None:
    with pytest.raises(EmbeddingTextTooLongError, match=r"can read \(2,048 tokens\)") as caught:
        await _provider(_Ollama(limit=2048), num_ctx=8192).embed("b" * 3000)
    assert "larger number" not in str(caught.value)


@pytest.mark.asyncio
async def test_a_refused_batch_names_each_text_and_loads_the_model_no_more() -> None:
    server = _Ollama(limit=6000)
    texts = ["a"] * 20
    texts[7] = texts[13] = texts[18] = "b" * 7000
    with pytest.raises(EmbeddingTextTooLongError) as caught:
        await _provider(server).batch_embed(texts, batch_size=16)
    # the second request's texts are not reached; a position counts from the caller's first text
    assert caught.value.refused == {7: 7000, 13: 7000}
    assert server.asked[:2] == [4096, 6000]
    assert set(server.asked[2:]) == {6000}
    with pytest.raises(EmbeddingTextTooLongError) as caught:
        await _provider(server).batch_embed(["a"] * 16 + texts[16:], batch_size=16)
    assert caught.value.refused == {18: 7000}


@pytest.mark.asyncio
async def test_providers_of_one_process_share_the_raised_window() -> None:
    server = _Ollama()
    first, second = _provider(server), _provider(server)
    await first.embed("b" * 5000)
    await second.embed("short")
    assert server.asked == [4096, 8192, 8192]
    other = OllamaEmbeddingProvider("another", 2, "http://h:11434")
    assert other.num_ctx == DEFAULT_CONTEXT_TOKENS
    assert _provider(server, num_ctx=1024).num_ctx == 1024


@pytest.mark.asyncio
async def test_the_refusal_is_known_by_its_words_whatever_the_status() -> None:
    calls = 0

    def server(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"model_info": {"x.context_length": 4096}})
        calls += 1
        return httpx.Response(500, json={"error": TOO_LONG})

    provider = OllamaEmbeddingProvider("m", 2, "http://h:11434")
    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(server))
    with pytest.raises(EmbeddingTextTooLongError):
        await provider.embed("b" * 5000)
    assert calls == 1  # not asked again as a server that is down would be


@pytest.mark.asyncio
async def test_a_failed_answer_about_the_limit_is_asked_for_again() -> None:
    server = _Ollama(limit=None)
    provider = _provider(server)
    await provider.embed("b" * 5000)
    server.limit = 9000
    with pytest.raises(EmbeddingTextTooLongError, match="9,000 tokens"):
        await provider.embed("b" * 10000)
    shows = server.shows
    with pytest.raises(EmbeddingTextTooLongError):
        await provider.embed("b" * 10000)
    assert server.shows == shows  # known now


@pytest.mark.asyncio
async def test_a_server_that_does_not_say_the_limit_still_ends_in_a_refusal() -> None:
    server = _Ollama(limit=None)
    with pytest.raises(LLMError, match="32,768 tokens"):
        await _provider(server).embed("b" * 40000)
    assert server.asked[-1] == 32768


@pytest.mark.asyncio
async def test_requests_side_by_side_never_lower_the_window() -> None:
    provider = _provider(_Ollama())
    texts = ["b" * 5000, "b" * 20000, "short"]
    results = await asyncio.gather(*(provider.embed(t) for t in texts))
    assert len(results) == 3
    assert provider.num_ctx == 32768


@pytest.mark.asyncio
async def test_an_unknown_wording_about_the_context_is_logged_without_the_text() -> None:
    provider = OllamaEmbeddingProvider("m", 2, "http://h:11434")
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(400, text="context overflow"))
    )
    with capture_logs() as logs, pytest.raises(LLMError, match="context overflow"):
        await provider.embed("my secret words")
    (entry,) = [e for e in logs if e["event"] == "embedding_context_error_unrecognised"]
    assert entry["status"] == 400
    assert "secret" not in str(logs)


@pytest.mark.asyncio
async def test_another_bad_request_is_not_taken_for_a_long_text() -> None:
    provider = OllamaEmbeddingProvider("m", 2, "http://h:11434")
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(400, text="invalid model name"))
    )
    with pytest.raises(LLMError, match="invalid model name"):
        await provider.embed("x")


@pytest.mark.parametrize("size", [None, 2048])
def test_the_setting_reaches_the_provider(size: int | None) -> None:
    settings = EngineSettings()
    settings.embedding.provider = "ollama"
    settings.embedding.ollama_num_ctx = size
    settings.cache.embeddings.enabled = False
    provider = create_embedding_provider(settings)
    assert provider.fixed_num_ctx == size
    assert provider.num_ctx == (size or DEFAULT_CONTEXT_TOKENS)
