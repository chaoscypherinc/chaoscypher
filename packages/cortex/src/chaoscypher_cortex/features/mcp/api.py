# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""MCP Streamable HTTP transport for Cortex.

Provides an ASGI application that delegates MCP protocol handling to
the StreamableHTTPSessionManager. Mounted on the FastAPI app at
/api/v1/mcp to handle MCP Streamable HTTP protocol messages.

Auth: handled at the nginx edge via ``auth_request /api/v1/auth/verify``
like every other ``/api/`` route. This transport does not validate user
sessions itself; it only trusts the forwarded identity when nginx adds
the shared edge-auth token marker, and answers 401 (the shared
``AUTH_REQUIRED`` envelope) when the marker or ``X-Auth-User`` is missing.

MCP mode: resolved from ``settings.mcp.mode`` (server-wide) via
``scope["state"]["effective_mcp_mode"]`` so downstream tool handlers can
consult it. There is no per-key override.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog
from starlette.datastructures import Headers
from starlette.responses import JSONResponse


if TYPE_CHECKING:
    from starlette.types import Receive, Scope, Send

logger = structlog.get_logger(__name__)


class MCPTransportApp:
    """ASGI application wrapping the MCP session manager.

    Handles POST (JSON-RPC requests), GET (SSE streaming),
    and DELETE (session termination) for MCP Streamable HTTP.

    Also puts the server's MCP mode on the request for the tool handlers.
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Forward ASGI request to the MCP session manager.

        Auth is enforced by nginx ``auth_request`` upstream; this transport
        does not re-validate user sessions, but it does refuse a request
        that did not come through nginx (no edge token / no ``X-Auth-User``)
        with the same 401 envelope every other route uses, recorded in the
        ``AuthFailureTracker``. We still resolve the effective MCP mode from
        server config and stash it on ASGI scope state for downstream tool
        handlers.
        """
        if scope["type"] != "http":
            return

        from chaoscypher_core.app_config import get_settings
        from chaoscypher_cortex.shared.auth.dependencies import has_valid_edge_token

        settings = get_settings()
        headers = Headers(raw=scope.get("headers", []))
        username = headers.get("x-auth-user")
        if not settings.dev_mode and (not username or not has_valid_edge_token(headers, settings)):
            from chaoscypher_cortex.features.local_auth.auth_failure_tracker import tracker

            tracker.record_failure()
            await JSONResponse(
                {"error": "AUTH_REQUIRED", "message": "Authentication required"},
                status_code=401,
            )(scope, receive, send)
            return

        scope.setdefault("state", {})
        scope["state"]["effective_mcp_mode"] = settings.mcp.mode

        from chaoscypher_cortex.features.mcp.service import get_mcp_manager

        mcp_manager = get_mcp_manager()

        await mcp_manager.handle_request(scope, receive, send)


import functools


@functools.cache
def get_mcp_transport() -> MCPTransportApp:
    """Return the singleton ``MCPTransportApp`` ASGI app.

    Cached so the same instance is reused across callers (main.py's
    ``app.mount`` and any future callers both need the same object),
    but created on first access rather than at module load so tests can
    reset it via ``get_mcp_transport.cache_clear()``.
    """
    return MCPTransportApp()
