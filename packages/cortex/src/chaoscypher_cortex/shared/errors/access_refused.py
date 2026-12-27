# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The pages for a request that may not reach this installation, for ``render_branded_error``.

Split out from the middleware so the middleware file stays focused on
request handling. Returns a kwargs dict the ``negotiated_error_response``
helper forwards into ``render_branded_error``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def build_host_blocked_html(
    attempted_host: str,
    allowed_hosts: Sequence[str],
) -> dict[str, Any]:
    """Build the HTML kwargs for a 421 host-not-allowed page.

    Args:
        attempted_host: The Host header value the client sent.
        allowed_hosts: The current allow-list (for display only).

    Returns:
        Kwargs ready to forward to ``render_branded_error``.
    """
    return {
        "title": "Chaos Cypher can't accept requests for this address",
        "lead": (
            "This server is configured to only accept requests for a fixed "
            "set of hostnames. The address you used isn't on that list."
        ),
        "details": [
            ("You tried", attempted_host or "(no Host header)"),
            ("Accepted", ", ".join(allowed_hosts) or "(none)"),
        ],
        "why": (
            "Chaos Cypher checks the Host header on every request to prevent "
            "DNS-rebinding attacks: a web page that points its own name at this "
            "computer. Which addresses are accepted is set under Network access."
        ),
        "fix": [
            "On the computer that runs Chaos Cypher, open it at http://localhost "
            "(with the port you use, if any).",
            "Sign in and go to Settings → General → Network access.",
            "Let other computers on your home network reach it, or add this name to the list.",
        ],
        "http_label": "HTTP 421 Misdirected Request",
    }


def build_caller_refused_html() -> dict[str, Any]:
    """Build the HTML kwargs for the page another computer gets when only this one may in.

    Returns:
        Kwargs ready to forward to ``render_branded_error``.
    """
    return {
        "title": "Only the computer that runs Chaos Cypher can open it",
        "lead": (
            "This installation is set to be reached from the same computer only, and this "
            "request comes from another one."
        ),
        "fix": [
            "On the computer that runs Chaos Cypher, open it at http://localhost "
            "(with the port you use, if any).",
            "Sign in and go to Settings → General → Network access.",
            "Let other computers on your home network reach it.",
            "If you cannot use a browser there, run "
            "'docker exec -u appuser chaoscypher cc-cortex network-access home-network' and "
            "restart the container. Without a container, run "
            "'cc-cortex network-access home-network' and start it again.",
        ],
        "http_label": "HTTP 403 Forbidden",
    }
