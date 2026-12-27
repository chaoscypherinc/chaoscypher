# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for MCP mode resolution in the Cortex transport.

The transport stamps ``effective_mcp_mode`` on the ASGI scope using
server-wide settings only, so these tests pin two contracts:

*``MCPTransportApp.__call__`` writes ``effective_mcp_mode = server_mode``
  to ``scope["state"]`` and forwards to the manager.
* Outside dev mode, ``MCPTransportApp.__call__`` 401s any request lacking
  ``X-Auth-User`` or a valid edge-auth token before reaching the manager.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import SecretStr

from chaoscypher_core.app_config import LocalAuthSettings, Settings
from chaoscypher_cortex.features.mcp.api import MCPTransportApp


class _Sender:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def __call__(self, message: dict) -> None:
        self.messages.append(message)


def _mk_scope() -> dict:
    return {
        "type": "http",
        "headers": [(b"x-auth-user", b"test-user")],
        "state": {},
    }


class TestEffectiveMcpModeOnScope:
    """``MCPTransportApp`` stamps ``effective_mcp_mode`` from server settings."""

    @pytest.mark.asyncio
    async def test_write_server_yields_write_effective_mode(self) -> None:
        app = MCPTransportApp()
        settings = MagicMock()
        settings.dev_mode = True
        settings.mcp.mode = "write"
        scope = _mk_scope()

        async def fake_receive() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        send = _Sender()

        mock_manager = AsyncMock()

        with (
            patch(
                "chaoscypher_core.app_config.get_settings",
                return_value=settings,
            ),
            patch(
                "chaoscypher_cortex.features.mcp.service.get_mcp_manager",
                return_value=mock_manager,
            ),
        ):
            await app(scope, fake_receive, send)

        assert scope["state"].get("effective_mcp_mode") == "write"
        mock_manager.handle_request.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_read_server_yields_read_effective_mode(self) -> None:
        app = MCPTransportApp()
        settings = MagicMock()
        settings.dev_mode = True
        settings.mcp.mode = "read"
        scope = _mk_scope()

        async def fake_receive() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        send = _Sender()

        mock_manager = AsyncMock()

        with (
            patch(
                "chaoscypher_core.app_config.get_settings",
                return_value=settings,
            ),
            patch(
                "chaoscypher_cortex.features.mcp.service.get_mcp_manager",
                return_value=mock_manager,
            ),
        ):
            await app(scope, fake_receive, send)

        assert scope["state"].get("effective_mcp_mode") == "read"
        mock_manager.handle_request.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_default_mcp_mode_is_read(self) -> None:
        """A real ``MCPSettings()`` has ``mode = "read"`` by default."""
        from chaoscypher_core.settings import MCPSettings

        app = MCPTransportApp()
        settings = MagicMock()
        settings.dev_mode = True
        settings.mcp = MCPSettings()  # default mode="read"
        scope = _mk_scope()

        async def fake_receive() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        send = _Sender()

        mock_manager = AsyncMock()

        with (
            patch(
                "chaoscypher_core.app_config.get_settings",
                return_value=settings,
            ),
            patch(
                "chaoscypher_cortex.features.mcp.service.get_mcp_manager",
                return_value=mock_manager,
            ),
        ):
            await app(scope, fake_receive, send)

        assert scope["state"].get("effective_mcp_mode") == "read"


class TestTransportAuthGate:
    """Outside dev mode the mounted transport enforces its own auth gate.

    ``app.mount`` bypasses FastAPI route dependencies, so this check is the
    only Cortex-side defence for MCP tools reached without passing nginx.
    """

    @staticmethod
    async def _call(headers: list[tuple[bytes, bytes]]) -> tuple[_Sender, AsyncMock, dict]:
        app = MCPTransportApp()
        settings = Settings(
            dev_mode=False,
            local_auth=LocalAuthSettings(edge_auth_token=SecretStr("edge-secret")),
        )
        scope: dict = {"type": "http", "headers": headers, "state": {}}

        async def fake_receive() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        send = _Sender()
        mock_manager = AsyncMock()

        with (
            patch(
                "chaoscypher_core.app_config.get_settings",
                return_value=settings,
            ),
            patch(
                "chaoscypher_cortex.features.mcp.service.get_mcp_manager",
                return_value=mock_manager,
            ),
        ):
            await app(scope, fake_receive, send)  # type: ignore[arg-type]
        return send, mock_manager, scope

    @staticmethod
    def _assert_rejected(send: _Sender, mock_manager: AsyncMock) -> None:
        start = send.messages[0]
        assert start["type"] == "http.response.start"
        assert start["status"] == 401
        body = b"".join(m.get("body", b"") for m in send.messages[1:])
        # The shared envelope every other 401 uses (shared/auth/dependencies.py).
        assert json.loads(body) == {"error": "AUTH_REQUIRED", "message": "Authentication required"}
        mock_manager.handle_request.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_auth_user_is_rejected(self) -> None:
        send, mock_manager, _ = await self._call([(b"x-auth-edge-token", b"edge-secret")])
        self._assert_rejected(send, mock_manager)

    @pytest.mark.asyncio
    async def test_rejection_is_recorded_in_the_auth_failure_tracker(self) -> None:
        """A 401 here counts toward GET /api/v1/health/auth like every other 401."""
        from chaoscypher_cortex.features.local_auth.auth_failure_tracker import tracker

        with patch.object(tracker, "record_failure") as record:
            send, mock_manager, _ = await self._call([(b"x-auth-user", b"admin")])
        self._assert_rejected(send, mock_manager)
        record.assert_called_once()

    @pytest.mark.asyncio
    async def test_auth_user_without_edge_token_is_rejected(self) -> None:
        send, mock_manager, _ = await self._call([(b"x-auth-user", b"admin")])
        self._assert_rejected(send, mock_manager)

    @pytest.mark.asyncio
    async def test_auth_user_with_wrong_edge_token_is_rejected(self) -> None:
        send, mock_manager, _ = await self._call(
            [(b"x-auth-user", b"admin"), (b"x-auth-edge-token", b"wrong")]
        )
        self._assert_rejected(send, mock_manager)

    @pytest.mark.asyncio
    async def test_auth_user_with_valid_edge_token_passes_through(self) -> None:
        send, mock_manager, scope = await self._call(
            [(b"x-auth-user", b"admin"), (b"x-auth-edge-token", b"edge-secret")]
        )
        assert send.messages == []
        mock_manager.handle_request.assert_awaited_once()
        assert scope["state"]["effective_mcp_mode"] == "read"
