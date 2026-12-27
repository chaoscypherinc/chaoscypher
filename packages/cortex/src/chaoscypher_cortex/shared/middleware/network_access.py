# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Refuses who may not reach this installation, before anything else runs.

Two checks, decided in ``chaoscypher_core.utils.network_access``: the Host header (blocks
DNS rebinding, where a web page points its own name at this computer) and, with the answer
"only this computer", the caller's address. The settings are read on every request, so a
change in the web page works on the next one.

It is an ASGI middleware, not a ``BaseHTTPMiddleware``, so that it covers event streams, the
mounted MCP app and any WebSocket route alike.

**Before setup** the Host check is off, so that a person can open ``/setup`` on a server
without a screen from their laptop. What protects that time is the setup code, which
``POST /auth/setup`` asks of everybody not known to be on the same computer. The answer is
saved with the account, and both checks work from that moment.

Browsers get a branded page, API clients the ``{error, message, details}`` envelope.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.requests import Request

from chaoscypher_core.utils.host_header import request_hostname
from chaoscypher_core.utils.network_access import (
    NetworkAccess,
    Refusal,
    Surroundings,
    read_surroundings,
    refusal,
)
from chaoscypher_cortex.shared.auth.dependencies import has_valid_edge_token
from chaoscypher_cortex.shared.errors import negotiated_error_response
from chaoscypher_cortex.shared.errors.access_refused import (
    build_caller_refused_html,
    build_host_blocked_html,
)
from chaoscypher_cortex.shared.network_access import caller_of


if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.responses import Response
    from starlette.types import ASGIApp, Receive, Scope, Send

    from chaoscypher_core.app_config import Settings

_VERIFY_PATH = "/api/v1/auth/verify"


class NetworkAccessMiddleware:
    """Answer only requests the network-access setting lets in."""

    def __init__(
        self,
        app: ASGIApp,
        settings_provider: Callable[[], Settings],
        place_provider: Callable[[], Surroundings] = read_surroundings,
    ) -> None:
        """Wrap ``app``.

        Args:
            app: The application behind the check.
            settings_provider: Returns the current settings; called on every request.
            place_provider: Returns what the process knows of its network place.
        """
        self._app = app
        self._settings = settings_provider
        self._place = place_provider

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse the request or pass it on."""
        if scope["type"] not in {"http", "websocket"}:
            await self._app(scope, receive, send)
            return
        settings = self._settings()
        security = settings.security
        before_setup = (
            security.network_access is NetworkAccess.UNANSWERED and not settings.setup_completed
        )
        if before_setup or self._is_nginx_asking(scope, settings):
            await self._app(scope, receive, send)
            return
        reason = refusal(
            caller_of(scope, settings),
            self._place(),
            access=security.network_access,
            allowed_hosts=security.allowed_hosts,
            allow_external_access=security.allow_external_access,
        )
        if reason is None:
            await self._app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await receive()  # the "connect" that a close has to answer
            await send({"type": "websocket.close", "code": 1008})
            return
        request = Request(scope, receive)
        response = (
            _host_refused(request, security.allowed_hosts)
            if reason is Refusal.HOST
            else _caller_refused(request)
        )
        await response(scope, receive, send)

    @staticmethod
    def _is_nginx_asking(scope: Scope, settings: Settings) -> bool:
        """Whether this is nginx's own question about a request that follows.

        That request is judged itself. nginx turns any refusal here other than a 401 or 403
        into a 500, and the caller would never see the reason.
        """
        return scope["path"] == _VERIFY_PATH and has_valid_edge_token(
            Request(scope).headers, settings
        )


def _host_refused(request: Request, allowed_hosts: list[str]) -> Response:
    """A 421 for a Host header that is not allowed."""
    host_header = request.headers.get("host", "")
    attempted = request_hostname(host_header) if host_header else ""
    return negotiated_error_response(
        request,
        status_code=421,
        error_code=Refusal.HOST,
        json_payload={
            "error": Refusal.HOST,
            "message": (
                f"This Chaos Cypher instance accepts requests for "
                f"{', '.join(allowed_hosts) or '(none)'}. The request came in for "
                f"'{attempted or '(no Host header)'}'. To use it from other computers, change "
                f"Settings → General → Network access, or add this name to the list there."
            ),
            "details": {"attempted_host": attempted, "allowed_hosts": list(allowed_hosts)},
        },
        html_kwargs=build_host_blocked_html(attempted, allowed_hosts),
    )


def _caller_refused(request: Request) -> Response:
    """A 403 for a caller that is not on this computer."""
    return negotiated_error_response(
        request,
        status_code=403,
        error_code=Refusal.CALLER,
        json_payload={
            "error": Refusal.CALLER,
            "message": (
                "This Chaos Cypher installation can be reached only from the computer it runs "
                "on. To use it from other computers, change Settings → General → Network "
                "access on that computer."
            ),
        },
        html_kwargs=build_caller_refused_html(),
    )


__all__ = ["NetworkAccessMiddleware"]
