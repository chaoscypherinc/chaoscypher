# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for the HTTP request workflow plugin's SSRF defenses.

Focuses on the resolve-once-and-pin behaviour that closes the DNS-rebinding
window: the connection must target the pre-validated IP (not the hostname,
which httpx would otherwise re-resolve at connect time), while preserving the
original Host header and TLS SNI so routing and certificate verification stay
correct.
"""

from __future__ import annotations

import gzip
from collections.abc import AsyncIterator, Callable
from unittest.mock import MagicMock

import httpx
import pytest

from chaoscypher_core.app_config import Settings
from chaoscypher_core.exceptions import OperationError
from chaoscypher_core.services.workflows.tools.engine import execute_tool
from chaoscypher_core.services.workflows.tools.engine.context import ToolExecutionContext
from chaoscypher_core.services.workflows.tools.plugins.http_request_plugin import RequestPlugin
from chaoscypher_core.settings import WebSettings


_PLUGIN_MODULE = "chaoscypher_core.services.workflows.tools.plugins.http_request_plugin"


def _context() -> ToolExecutionContext:
    """Minimal execution context (the plugin only reads llm_service for timeouts)."""
    return ToolExecutionContext(graph_manager=MagicMock(), llm_service=None)


def _answer_with(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> dict[str, object]:
    """Serve every request of the plugin from ``handler``; returns the client's own options."""
    real_client = httpx.AsyncClient
    options: dict[str, object] = {}

    def client(**kwargs: object) -> httpx.AsyncClient:
        options.update(kwargs)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(f"{_PLUGIN_MODULE}.httpx.AsyncClient", client)
    monkeypatch.setattr(f"{_PLUGIN_MODULE}.resolve_pinned_ip", lambda *_a, **_k: "203.0.113.7")
    return options


class TestHttpRequestPluginSsrf:
    """SSRF protection for the HTTP request plugin."""

    @pytest.mark.asyncio
    async def test_metadata_ip_blocked(self) -> None:
        result = await RequestPlugin().execute(
            {"url": "http://169.254.169.254/latest/meta-data/"}, _context()
        )
        assert result["success"] is False
        assert result["status"] == 0

    @pytest.mark.asyncio
    async def test_localhost_blocked_strict(self) -> None:
        """A hostname resolving to loopback is refused (strict policy)."""
        result = await RequestPlugin().execute({"url": "http://localhost:11434/"}, _context())
        assert result["success"] is False
        assert result["status"] == 0

    @pytest.mark.asyncio
    async def test_connection_pinned_to_validated_ip(self, monkeypatch) -> None:
        """The connection dials the validated IP, not the (re-resolvable) hostname.

        Host header is preserved for routing and TLS SNI pins to the real
        hostname so certificate verification still targets the named server.
        """
        seen: list[httpx.Request] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, text="ok")

        _answer_with(monkeypatch, answer)

        result = await RequestPlugin().execute(
            {"url": "https://evil.example.com/data?q=1"}, _context()
        )

        assert result["success"] is True
        assert result["body"] == "ok"
        (request,) = seen
        # Pinned: connection target host is the validated IP, not the hostname.
        assert request.url.host == "203.0.113.7"
        # Path and query preserved.
        assert request.url.path == "/data"
        # Original authority preserved for request routing.
        assert request.headers["Host"] == "evil.example.com"
        # TLS SNI / cert verification still target the real hostname.
        assert request.extensions["sni_hostname"] == "evil.example.com"

    @pytest.mark.asyncio
    async def test_no_redirect_following(self, monkeypatch) -> None:
        """Redirects must not be followed (a 3xx Location could re-target SSRF)."""
        options = _answer_with(monkeypatch, lambda _request: httpx.Response(200, text="ok"))

        await RequestPlugin().execute({"url": "https://example.com/"}, _context())

        assert options.get("follow_redirects") is False


class TestHttpRequestPluginAnswer:
    """What becomes of the answer's body."""

    @pytest.mark.asyncio
    async def test_an_answer_past_the_cap_is_not_read_to_its_end(self, monkeypatch) -> None:
        served = 0

        async def endless() -> AsyncIterator[bytes]:
            nonlocal served
            for _ in range(1_000):
                served += 100_000
                yield b"x" * 100_000

        _answer_with(monkeypatch, lambda _request: httpx.Response(200, content=endless()))
        monkeypatch.setattr(
            f"{_PLUGIN_MODULE}.get_settings",
            lambda: Settings(web=WebSettings(workflow_http_max_response_bytes=1_000_000)),
        )

        result = await RequestPlugin().execute({"url": "https://example.com/"}, _context())

        assert result["success"] is False
        assert result["status"] == 200
        assert "1000000 bytes" in result["body"]
        assert served <= 1_200_000

    @pytest.mark.asyncio
    async def test_a_compressed_answer_counts_unpacked(self, monkeypatch) -> None:
        packed = gzip.compress(b"x" * 20_000_000)
        _answer_with(
            monkeypatch,
            lambda _request: httpx.Response(
                200, headers={"Content-Encoding": "gzip"}, content=packed
            ),
        )
        result = await RequestPlugin().execute({"url": "https://example.com/"}, _context())
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_json_and_text_answers(self, monkeypatch) -> None:
        answers = {
            "/json": httpx.Response(200, json={"a": 1}),
            "/latin": httpx.Response(
                200,
                headers={"Content-Type": "text/plain; charset=iso-8859-1"},
                content="café".encode("latin-1"),
            ),
        }
        _answer_with(monkeypatch, lambda request: answers[request.url.path])
        bodies = [
            (await RequestPlugin().execute({"url": f"https://example.com{path}"}, _context()))[
                "body"
            ]
            for path in answers
        ]
        assert bodies == [{"a": 1}, "café"]


class TestAFailedRequestFailsTheStep:
    """A step runs the plugin through ``execute_tool``, which refuses a false ``success``."""

    async def _step(self) -> dict[str, object]:
        return await execute_tool(
            "http.request", {"url": "https://example.com/"}, graph_manager=MagicMock()
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [302, 404, 500])
    async def test_any_status_but_success(self, monkeypatch, status: int) -> None:
        _answer_with(monkeypatch, lambda _request: httpx.Response(status, text="private"))

        with pytest.raises(OperationError, match=str(status)) as failure:
            await self._step()
        assert "private" not in str(failure.value)

    @pytest.mark.asyncio
    async def test_no_answer(self, monkeypatch) -> None:
        def _refuse(request: httpx.Request) -> httpx.Response:
            msg = "connection refused"
            raise httpx.ConnectError(msg, request=request)

        _answer_with(monkeypatch, _refuse)

        with pytest.raises(OperationError, match="connection refused"):
            await self._step()

    @pytest.mark.asyncio
    async def test_an_answer_past_the_cap(self, monkeypatch) -> None:
        _answer_with(monkeypatch, lambda _request: httpx.Response(200, content=b"x" * 2_000))
        monkeypatch.setattr(
            f"{_PLUGIN_MODULE}.get_settings",
            lambda: Settings(web=WebSettings(workflow_http_max_response_bytes=1_024)),
        )

        with pytest.raises(OperationError, match="larger than 1024 bytes"):
            await self._step()
