# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The HTTP providers' health probes, their retry settings, and the local model's one load."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from pydantic import SecretStr

from chaoscypher_core.adapters.embedding import create_embedding_provider
from chaoscypher_core.adapters.embedding._retry import request_with_retry
from chaoscypher_core.adapters.embedding.gemini_provider import GeminiEmbeddingProvider
from chaoscypher_core.adapters.embedding.local_provider import LocalEmbeddingProvider
from chaoscypher_core.adapters.embedding.ollama_provider import OllamaEmbeddingProvider
from chaoscypher_core.adapters.embedding.openai_provider import OpenAIEmbeddingProvider
from chaoscypher_core.exceptions import LLMError
from chaoscypher_core.settings import (
    CacheSettings,
    CacheStoreSettings,
    EmbeddingSettings,
    EngineSettings,
)
from chaoscypher_core.testing.checked_answers import checked_answers


SLEEP = "chaoscypher_core.adapters.embedding._retry.asyncio.sleep"
RANDOM = "chaoscypher_core.adapters.embedding._retry.random.random"


def _provider(name: str) -> Any:
    if name == "ollama":
        return OllamaEmbeddingProvider("m", 4, base_url="http://ollama")
    cls = OpenAIEmbeddingProvider if name == "openai" else GeminiEmbeddingProvider
    return cls("m", 4, api_key="k")


def _answering(handler: Any, name: str) -> Any:
    """Patch the probe's client with one that ``handler`` answers."""
    if name == "ollama":
        return checked_answers(handler)
    transport = httpx.MockTransport(handler)
    real = httpx.AsyncClient
    return patch("httpx.AsyncClient", lambda **kwargs: real(transport=transport, **kwargs))


@pytest.mark.parametrize("name", ["openai", "gemini", "ollama"])
@pytest.mark.parametrize("failure", ["broken connection", "protocol error", "not JSON"])
async def test_a_broken_answer_is_unhealthy_not_an_exception(name: str, failure: str) -> None:
    """Only a refused or timed-out connection was caught; the rest escaped the probe."""

    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "broken connection":
            raise httpx.ReadError("reset", request=request)
        if failure == "protocol error":
            raise httpx.RemoteProtocolError("no answer", request=request)
        return httpx.Response(200, text="<html>a proxy's login page</html>")

    with _answering(handler, name):
        status = await _provider(name).check_health()

    assert status.healthy is False
    assert status.message


@pytest.mark.parametrize("name", ["openai", "gemini", "ollama"])
async def test_a_short_answer_is_refused(name: str) -> None:
    """One vector too few gave every later text of the batch its neighbour's vector."""
    vector = [1.0, 2.0, 3.0, 4.0]
    answers = {
        "openai": {"data": [{"index": 0, "embedding": vector}]},
        "gemini": {"embeddings": [{"values": vector}]},
        "ollama": {"embeddings": [vector]},
    }
    provider = _provider(name)
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=answers[name]))
    )
    with pytest.raises(LLMError, match="1 embeddings for 2 texts"):
        await provider.batch_embed(["a", "b"])


@pytest.mark.parametrize("name", ["openai", "gemini", "ollama"])
@pytest.mark.parametrize("held", ["nothing", "empty items"])
async def test_a_200_without_vectors_is_an_llm_error(name: str, held: str) -> None:
    """It was a bare KeyError, which no caller takes for the model's failure."""
    if held == "nothing":
        answer: dict[str, list] = {}
    else:
        answer = {"data": [{"index": 0}], "embeddings": [[] if name == "ollama" else {}]}
    provider = _provider(name)
    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=answer))
    )
    with pytest.raises(LLMError, match="0 embeddings for 1 texts|returned 0 dimensions"):
        await provider.batch_embed(["a"])


async def test_gemini_asks_for_the_model_itself() -> None:
    """The model list comes in pages: a model past the first one was called "not available"."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1beta/models":
            return httpx.Response(200, json={"models": [], "nextPageToken": "2"})
        if request.url.path == "/v1beta/models/m":
            return httpx.Response(200, json={"name": "models/m"})
        return httpx.Response(404, json={"error": {"code": 404}})

    with _answering(handler, "gemini"):
        assert (await _provider("gemini").check_health()).healthy is True
        missing = GeminiEmbeddingProvider("other", 4, api_key="k")
        status = await missing.check_health()

    assert status.healthy is False
    assert "not available" in (status.message or "")


@pytest.mark.parametrize("name", ["openai", "gemini", "ollama"])
async def test_the_retry_settings_reach_the_provider(name: str, tmp_path: Path) -> None:
    """``retries.embedding_*`` and ``backoff`` in settings.yaml changed nothing."""
    settings = EngineSettings(
        embedding=EmbeddingSettings(
            provider=name,
            model="m",
            openai_api_key=SecretStr("k"),
            gemini_api_key=SecretStr("k"),
        ),
        cache=CacheSettings(embeddings=CacheStoreSettings(enabled=False)),
    )
    settings.paths.data_dir = str(tmp_path)
    settings.retries.embedding_max_retries = 5
    settings.retries.embedding_initial_backoff_seconds = 2.0
    settings.backoff.exponential_multiplier = 3.0
    settings.backoff.max_seconds = 7
    provider: Any = create_embedding_provider(settings)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503)

    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    sleep = AsyncMock()
    with patch(SLEEP, sleep), patch(RANDOM, return_value=0.5), pytest.raises(LLMError):
        await provider.embed("text")

    assert len(calls) == 5
    assert [call.args[0] for call in sleep.await_args_list] == [2.0, 6.0, 7.0, 7.0, 7.0]


async def test_zero_retries_is_one_attempt() -> None:
    """The setting allows 0; no attempt at all would fail every embedding."""
    answer = httpx.Response(200)
    request_fn = AsyncMock(return_value=answer)
    result = await request_with_retry(request_fn=request_fn, provider="openai", max_retries=0)
    assert result is answer


async def test_a_server_error_backs_off_with_jitter_and_a_cap() -> None:
    """Parallel batches that hit one outage must not come back in lockstep."""
    request_fn = AsyncMock(side_effect=[httpx.Response(503), httpx.Response(200)])
    sleep = AsyncMock()
    with patch(SLEEP, sleep), patch(RANDOM, return_value=0.0):
        await request_with_retry(
            request_fn=request_fn, provider="openai", initial_backoff=100.0, max_backoff=10.0
        )
    sleep.assert_awaited_once_with(5.0)


async def test_concurrent_first_calls_load_the_local_model_once(tmp_path: Path) -> None:
    """Every embed call has its own thread; each one of a cold process loaded its own copy."""
    provider = LocalEmbeddingProvider("m", 4, tmp_path)
    built: list[int] = []

    def construct(*_args: Any, **_kwargs: Any) -> Any:
        built.append(threading.get_ident())
        time.sleep(0.05)
        model = MagicMock()
        model.encode.side_effect = lambda texts, **_: [[1.0, 2.0, 3.0, 4.0] for _ in texts]
        return model

    with patch("sentence_transformers.SentenceTransformer", side_effect=construct):
        results = await asyncio.gather(*(provider.batch_embed(["a", "b"]) for _ in range(4)))

    assert len(built) == 1
    assert [r.total for r in results] == [2, 2, 2, 2]
