# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for MCP transport and service manager.

Tests cover:
- MCPServiceManager.handle_request answers 503 when not started
- MCPServiceManager.stop is a no-op when not started
- MCPServiceManager.stop closes the memory linker, then the engine
  (which database a request is served from: test_mcp_follows_database.py)
- MCPTransportApp: non-http scope is ignored
- MCPTransportApp: http scope is forwarded to mcp_manager (auth is handled
  at the nginx edge via auth_request; the transport itself is unauthenticated).
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chaoscypher_cortex.features.mcp.api import MCPTransportApp
from chaoscypher_cortex.features.mcp.service import MCPServiceManager


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_http_scope(headers: list[tuple[bytes, bytes]] | None = None) -> dict:
    """Return a minimal ASGI HTTP scope dict."""
    return {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/mcp",
        "headers": headers or [],
    }


def _make_non_http_scope(scope_type: str = "websocket") -> dict:
    """Return a non-http ASGI scope dict."""
    return {"type": scope_type}


async def _assert_not_running(manager: MCPServiceManager) -> None:
    """A request to ``manager`` is answered 503 ``MCP_NOT_RUNNING``."""
    send = AsyncMock()
    await manager.handle_request(_make_http_scope(), AsyncMock(), send)
    start, body = (call.args[0] for call in send.await_args_list)
    assert start["status"] == 503
    assert json.loads(body["body"])["error"] == "MCP_NOT_RUNNING"


# ---------------------------------------------------------------------------
# TestMCPServiceManager
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestMCPServiceManager:
    """Tests for MCPServiceManager lifecycle methods."""

    @pytest.mark.asyncio
    async def test_a_request_before_start_is_refused_with_a_reason(self) -> None:
        """A 503 that says MCP is not running, not a bare 500."""
        await _assert_not_running(MCPServiceManager())

    @pytest.mark.asyncio
    async def test_stop_when_not_started_is_noop(self) -> None:
        """stop() is a no-op and does not raise when manager was never started."""
        await MCPServiceManager().stop()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failing", [(), ("linker",), ("linker", "benchmark")])
    async def test_the_manager_owns_the_memory_linker_and_closes_it_before_the_engine(
        self, tmp_path: Path, failing: tuple[str, ...]
    ) -> None:
        """A link still running gives its claim back while its engine is still open.

        The server's memory links (remember's, the start-up sweep) belong to the
        manager: the linker the server gets is the one stop() closes. One that
        fails to close keeps neither the next one nor the engine open.
        """
        order: list[str] = []

        def closes(name: str) -> AsyncMock:
            """A closer that notes its turn, and then fails when it is one of ``failing``."""

            async def _close() -> None:
                order.append(name)
                if name in failing:
                    raise RuntimeError("made up")

            return AsyncMock(side_effect=_close)

        linker = MagicMock()
        linker.close = closes("linker")
        engine = MagicMock()
        engine.close.side_effect = lambda: order.append("engine")
        (tmp_path / "databases" / "default").mkdir(parents=True)
        (tmp_path / "databases" / "default" / "app.db").touch()
        settings = MagicMock(data_dir=tmp_path, current_database="default")
        with (
            patch("chaoscypher_core.app_config.get_settings", return_value=settings),
            patch("chaoscypher_core.app_config.engine_factory.build_engine_settings"),
            patch("chaoscypher_core.bootstrap.Engine", return_value=engine),
            patch("chaoscypher_core.mcp.memory_link.MemoryLinker", return_value=linker),
            patch("chaoscypher_core.mcp.server.create_mcp_server") as create,
        ):
            manager = MCPServiceManager()
            await manager.start()
            assert create.call_args.kwargs["linker"] is linker
            create.call_args.kwargs["closers"].append(closes("benchmark"))
            assert order == []
            await manager.stop()

        assert order == ["linker", "benchmark", "engine"]
        await _assert_not_running(manager)


# ---------------------------------------------------------------------------
# TestMCPTransportApp
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestMCPTransportApp:
    """Tests for MCPTransportApp ASGI callable.

    Auth is handled at the nginx edge via ``auth_request``, so the transport
    itself is unauthenticated — its only job is to forward http scopes to
    ``mcp_manager`` and ignore everything else.
    """

    @pytest.mark.asyncio
    async def test_non_http_scope_returns_immediately(self) -> None:
        """Non-http scope type (e.g. websocket) is ignored without calling send."""
        app = MCPTransportApp()
        send = AsyncMock()
        receive = AsyncMock()

        await app(_make_non_http_scope("websocket"), receive, send)

        send.assert_not_called()

    @pytest.mark.asyncio
    async def test_lifespan_scope_returns_immediately(self) -> None:
        """Lifespan scope type is ignored without calling send."""
        app = MCPTransportApp()
        send = AsyncMock()
        receive = AsyncMock()

        await app(_make_non_http_scope("lifespan"), receive, send)

        send.assert_not_called()

    @pytest.mark.asyncio
    async def test_http_scope_forwards_to_mcp_manager(self) -> None:
        """An HTTP scope is forwarded to the manager returned by ``get_mcp_manager``."""
        app = MCPTransportApp()
        # nginx normally injects ``x-auth-user``; replicate that here so the
        # transport's auth gate (added in Phase 4) lets the request through.
        scope = _make_http_scope(
            headers=[(b"x-auth-user", b"test-user"), (b"x-edge-token", b"test")]
        )
        receive = AsyncMock()
        send = AsyncMock()

        mock_manager = AsyncMock()
        mock_settings = MagicMock()
        mock_settings.dev_mode = True
        mock_settings.mcp_mode = "read"

        # The transport now resolves the manager lazily through the cached
        # ``get_mcp_manager()`` factory rather than a module-level singleton,
        # so the patch target is the factory.
        with (
            patch(
                "chaoscypher_core.app_config.get_settings",
                return_value=mock_settings,
            ),
            patch(
                "chaoscypher_cortex.features.mcp.service.get_mcp_manager",
                return_value=mock_manager,
            ),
        ):
            await app(scope, receive, send)

        mock_manager.handle_request.assert_awaited_once_with(scope, receive, send)
