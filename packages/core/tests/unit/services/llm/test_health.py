# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Contract tests for the LLM health predicate.

The same predicate drives the frontend banner and the import / chat
action gates — drift between the two would let the banner go green
while the gate still 409s (or vice versa).

The 2026-05-22 reshape made the predicate real-time: ``verified``
reflects current reachability (Ollama) or API-key format validity
(cloud), not a sticky gesture-based tracker.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from chaoscypher_core.app_config import Settings
from chaoscypher_core.exceptions import LLMNotVerifiedError
from chaoscypher_core.services.llm.health import (
    get_llm_health,
    require_llm_verified,
)
from chaoscypher_core.testing.checked_answers import CHECKED_TRANSPORT, answering
from chaoscypher_core.testing.waiting import WAIT_SECONDS


def _make_settings(**overrides) -> Settings:
    """Build a minimal Settings instance from defaults + overrides."""
    return Settings(**overrides)


@pytest.mark.asyncio
async def test_ollama_unreachable_is_unverified() -> None:
    """When /api/tags is unreachable, verified=False."""
    settings = _make_settings()
    with patch(
        "chaoscypher_core.services.llm.health._ollama_pulled_models",
        return_value=None,
    ):
        health = await get_llm_health(settings)
    assert health.provider == "ollama"
    assert health.configured is True  # ollama_instances has a seeded entry
    assert health.verified is False
    assert health.last_verified_at_iso is None


@pytest.mark.asyncio
async def test_ollama_reachable_flips_verified_true() -> None:
    """Reaching /api/tags is sufficient — no manual Verify gesture needed."""
    settings = _make_settings()
    with patch(
        "chaoscypher_core.services.llm.health._ollama_pulled_models",
        return_value={"qwen3:30b-instruct"},
    ):
        health = await get_llm_health(settings)
    assert health.verified is True
    assert health.last_verified_at_iso is not None


@pytest.mark.asyncio
async def test_untagged_configured_model_matches_tagged_pull() -> None:
    """``ollama_chat_model: llama3`` is the model /api/tags lists as ``llama3:latest``.

    Literal comparison flagged every untagged setting as missing and
    ``require_extraction_ready`` then blocked chat send and import against
    a perfectly working Ollama (2026-09-24 llm audit).
    """
    settings = _make_settings(
        llm={
            "ollama_chat_model": "llama3",
            "ollama_extraction_model": "qwen3:30b-instruct",
            "ollama_vision_model": None,
        }
    )
    with patch(
        "chaoscypher_core.services.llm.health._ollama_pulled_models",
        return_value={"llama3:latest", "qwen3:30b-instruct"},
    ):
        health = await get_llm_health(settings)
    assert health.missing_models == ()

    with patch(
        "chaoscypher_core.services.llm.health._ollama_pulled_models",
        return_value={"llama3:8b"},  # a different tag is a different model
    ):
        health = await get_llm_health(settings)
    assert health.missing_models == ("llama3", "qwen3:30b-instruct")


@pytest.mark.asyncio
async def test_openai_unconfigured_when_no_key() -> None:
    settings = _make_settings(llm={"chat_provider": "openai"})
    health = await get_llm_health(settings)
    assert health.provider == "openai"
    assert health.configured is False
    assert health.verified is False


@pytest.mark.asyncio
async def test_openai_format_valid_key_flips_verified_true() -> None:
    """A format-valid OpenAI key (sk- prefix + length) → verified=True."""
    settings = _make_settings(
        llm={
            "chat_provider": "openai",
            "openai_api_key": "sk-fake1234567890abcdefghij",
        }
    )
    health = await get_llm_health(settings)
    assert health.provider == "openai"
    assert health.configured is True
    assert health.verified is True


@pytest.mark.asyncio
async def test_openai_too_short_key_stays_unverified() -> None:
    """A placeholder-shaped key fails the length floor."""
    settings = _make_settings(
        llm={
            "chat_provider": "openai",
            "openai_api_key": "sk-x",  # too short
        }
    )
    health = await get_llm_health(settings)
    assert health.verified is False


@pytest.mark.asyncio
async def test_anthropic_requires_sk_ant_prefix() -> None:
    settings = _make_settings(
        llm={
            "chat_provider": "anthropic",
            "anthropic_api_key": "sk-ant-fake1234567890abcdef",
        }
    )
    health = await get_llm_health(settings)
    assert health.verified is True


@pytest.mark.asyncio
async def test_anthropic_wrong_prefix_unverified() -> None:
    settings = _make_settings(
        llm={
            "chat_provider": "anthropic",
            "anthropic_api_key": "sk-fakekey1234567890abcdef",  # missing -ant-
        }
    )
    health = await get_llm_health(settings)
    assert health.verified is False


@pytest.mark.asyncio
async def test_gemini_format_valid_key_flips_verified_true() -> None:
    settings = _make_settings(
        llm={
            "chat_provider": "gemini",
            "gemini_api_key": "AIzaSyFakeKeyExampleForTestingPurposes12345",
        }
    )
    health = await get_llm_health(settings)
    assert health.verified is True


@pytest.mark.asyncio
async def test_require_llm_verified_raises_when_ollama_unreachable() -> None:
    settings = _make_settings()
    with patch(
        "chaoscypher_core.services.llm.health._ollama_pulled_models",
        return_value=None,
    ):
        with pytest.raises(LLMNotVerifiedError) as exc_info:
            await require_llm_verified(settings)
    assert exc_info.value.code == "LLM_NOT_VERIFIED"
    assert exc_info.value.provider == "ollama"


@pytest.mark.asyncio
async def test_require_llm_verified_passes_when_ollama_reachable() -> None:
    settings = _make_settings()
    with patch(
        "chaoscypher_core.services.llm.health._ollama_pulled_models",
        return_value=set(),
    ):
        await require_llm_verified(settings)  # does not raise


@pytest.mark.asyncio
async def test_health_predicate_matches_gate_predicate() -> None:
    """The banner and gate must agree on the same verified state for a given snapshot."""
    settings = _make_settings()
    with patch(
        "chaoscypher_core.services.llm.health._ollama_pulled_models",
        return_value=None,
    ):
        health = await get_llm_health(settings)
        if health.verified:
            await require_llm_verified(settings)
        else:
            with pytest.raises(LLMNotVerifiedError):
                await require_llm_verified(settings)


@pytest.mark.asyncio
async def test_ollama_instances_are_probed_concurrently(monkeypatch) -> None:
    """One slow instance must not stack its timeout in front of the others.

    The gate runs on every chat send and import, so the probes have to run
    concurrently. The first instance's handler only answers once the second
    instance's request has arrived; a serial loop never sends the second
    request, so the first one times out and its models are lost.
    """
    import asyncio

    import httpx

    from chaoscypher_core.services.llm import health as health_mod

    second_arrived = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "gpu-a":
            try:
                await asyncio.wait_for(second_arrived.wait(), timeout=WAIT_SECONDS)
            except TimeoutError as exc:
                raise httpx.ReadTimeout("slow instance", request=request) from exc
            return httpx.Response(200, json={"models": [{"name": "model-a:latest"}]})
        second_arrived.set()
        return httpx.Response(200, json={"models": [{"name": "model-b:latest"}]})

    monkeypatch.setattr(CHECKED_TRANSPORT, answering(handler))
    settings = _make_settings(
        llm={
            "ollama_instances": [
                {"id": "a", "name": "A", "base_url": "http://gpu-a:11434"},
                {"id": "b", "name": "B", "base_url": "http://gpu-b:11434"},
            ]
        }
    )

    pulled = await health_mod._ollama_pulled_models(settings)

    assert pulled == {"model-a:latest", "model-b:latest"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "key", "verified"),
    [
        ("http://127.0.0.1:8000/v1", "local", True),
        ("http://127.0.0.1:8000/v1", "", False),
        ("http://127.0.0.1:8000/v1", "  ", False),
        ("https://api.openai.com/v1", "local", False),
        ("https://api.openai.com/v1/", "local", False),
        ("https://API.OpenAI.com:443", "local", False),
    ],
)
async def test_only_openai_itself_has_a_key_format(base_url: str, key: str, verified: bool) -> None:
    """A person's own OpenAI-compatible server takes any key it likes."""
    settings = _make_settings(
        llm={"chat_provider": "openai", "openai_api_key": key, "openai_base_url": base_url}
    )
    assert (await get_llm_health(settings)).verified is verified
