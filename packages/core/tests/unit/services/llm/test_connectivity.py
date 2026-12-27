# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Unit coverage for the async cloud-LLM connectivity probes.

Added by the 2026-07-23 llm section-audit: connectivity.py previously had
no core tests (cortex mocks ``verify_cloud_key`` at its boundary), so the
status-code mapping and the Gemini key-in-header fix were unpinned.
"""

from __future__ import annotations

import httpx
import pytest

from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.services.llm import connectivity


_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _client_factory(handler):
    """Build an AsyncClient factory that routes through a MockTransport.

    Uses the captured real class — monkeypatching ``connectivity.httpx``
    patches the global module, so calling ``httpx.AsyncClient`` inside the
    factory would recurse.
    """

    def factory(**kwargs):
        kwargs.pop("transport", None)
        return _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    return factory


@pytest.mark.asyncio
async def test_gemini_key_sent_in_header_not_query_string(monkeypatch) -> None:
    """The Gemini key must travel in x-goog-api-key, never the URL.

    Regression: the key used to ride the query string, where httpx error
    stringification (and proxy access logs) could leak it.
    """
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key_header"] = request.headers.get("x-goog-api-key", "")
        return httpx.Response(200)

    monkeypatch.setattr(connectivity.httpx, "AsyncClient", _client_factory(handler))

    ok, message = await connectivity.verify_gemini_key("sk-test-secret")

    assert ok is True
    assert message == "API key valid"
    assert seen["key_header"] == "sk-test-secret"
    assert "sk-test-secret" not in seen["url"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "expected_ok", "expected_message"),
    [
        (200, True, "API key valid"),
        (400, False, "Invalid API key"),
        (401, False, "Invalid API key"),
        (403, False, "Invalid API key"),
        (500, False, "Unexpected status: 500"),
    ],
)
async def test_gemini_status_mapping(
    monkeypatch, status: int, expected_ok: bool, expected_message: str
) -> None:
    monkeypatch.setattr(
        connectivity.httpx,
        "AsyncClient",
        _client_factory(lambda request: httpx.Response(status)),
    )

    ok, message = await connectivity.verify_gemini_key("k")
    assert (ok, message) == (expected_ok, expected_message)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "expected_ok", "expected_message"),
    [
        (200, True, "API key valid"),
        (401, False, "Invalid API key"),
        (429, False, "Unexpected status: 429"),
    ],
)
async def test_openai_status_mapping(
    monkeypatch, status: int, expected_ok: bool, expected_message: str
) -> None:
    monkeypatch.setattr(
        connectivity.httpx,
        "AsyncClient",
        _client_factory(lambda request: httpx.Response(status)),
    )

    ok, message = await connectivity.verify_openai_key("k")
    assert (ok, message) == (expected_ok, expected_message)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "expected_ok", "expected_message"),
    [
        (200, True, "API key valid"),
        (401, False, "Invalid API key"),
        (404, False, "Unexpected status: 404"),
        (529, False, "Unexpected status: 529"),
    ],
)
async def test_anthropic_key_check_lists_the_models_and_names_none(
    monkeypatch, status: int, expected_ok: bool, expected_message: str
) -> None:
    """A probe that names a model refuses every good key once that model is retired."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status)

    monkeypatch.setattr(connectivity.httpx, "AsyncClient", _client_factory(handler))

    ok, message = await connectivity.verify_anthropic_key("made-up-key")

    assert (ok, message) == (expected_ok, expected_message)
    [request] = seen
    assert (request.method, str(request.url)) == ("GET", "https://api.anthropic.com/v1/models")
    assert request.content == b""
    assert request.headers["x-api-key"] == "made-up-key"
    assert request.headers["anthropic-version"]


@pytest.mark.asyncio
async def test_timeout_maps_to_friendly_message(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("boom", request=request)

    monkeypatch.setattr(connectivity.httpx, "AsyncClient", _client_factory(handler))

    ok, message = await connectivity.verify_anthropic_key("k")
    assert ok is False
    assert message == "Connection timed out"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", sorted(connectivity.CLOUD_PROVIDERS))
@pytest.mark.parametrize(
    "key", ["made-up-key\n", "made-up-key ", "made\tup", "made-\u0443p-key", "made\u200bup"]
)
async def test_a_key_no_header_can_carry_is_refused_unsent(
    monkeypatch, provider: str, key: str
) -> None:
    """Some of these made httpx raise; on others its error quoted the key."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    monkeypatch.setattr(connectivity.httpx, "AsyncClient", _client_factory(handler))

    ok, message = await connectivity.verify_cloud_key(provider, key)

    assert ok is False
    assert message == connectivity.UNSENDABLE_KEY_MESSAGE
    assert "made" not in message
    assert seen == []


@pytest.mark.asyncio
async def test_dispatch_unknown_provider_raises_validation_error() -> None:
    with pytest.raises(ValidationError):
        await connectivity.verify_cloud_key("nope", "k")


@pytest.mark.asyncio
async def test_dispatch_routes_to_gemini(monkeypatch) -> None:
    monkeypatch.setattr(
        connectivity.httpx,
        "AsyncClient",
        _client_factory(lambda request: httpx.Response(200)),
    )

    ok, _ = await connectivity.verify_cloud_key("gemini", "k")
    assert ok is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "asked"),
    [
        (None, "https://api.openai.com/v1/models"),
        ("", "https://api.openai.com/v1/models"),
        ("https://api.openai.com/v1/", "https://api.openai.com/v1/models"),
        ("http://127.0.0.1:8000/v1", "http://127.0.0.1:8000/v1/models"),
        ("http://127.0.0.1:8000/v1/", "http://127.0.0.1:8000/v1/models"),
    ],
)
async def test_an_openai_key_goes_only_to_the_server_the_person_set(
    monkeypatch, base_url: str | None, asked: str
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    monkeypatch.setattr(connectivity.httpx, "AsyncClient", _client_factory(handler))

    ok, _message = await connectivity.verify_cloud_key(
        "openai", "local-key", openai_base_url=base_url, openai_headers={"X-Route": "local"}
    )

    assert ok is True
    [request] = seen
    assert str(request.url) == asked
    assert request.headers["authorization"] == "Bearer local-key"
    assert request.headers["x-route"] == "local"


@pytest.mark.asyncio
async def test_an_openai_key_does_not_follow_a_redirect(monkeypatch) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://elsewhere.example.com/"})

    monkeypatch.setattr(connectivity.httpx, "AsyncClient", _client_factory(handler))

    ok, _message = await connectivity.verify_openai_key("k", base_url="http://127.0.0.1:8000/v1")

    assert ok is False
    assert seen == ["127.0.0.1"]
