# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Which server an OpenAI-style address names: OpenAI itself, or a person's own compatible one.

One answer for everything that must not mix the two up: the key's format check,
its connection test, the usage option a chat asks for, and the setup wizard's
offer to reuse a key.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from chaoscypher_core.constants import OPENAI_BASE_URL


_DEFAULT_PORTS = {"http": 80, "https": 443}


def server_name(base_url: str | None) -> str:
    """The host an address names, lower-cased, with its port unless that is the scheme's own.

    Unset means OpenAI's own endpoint. An address with no readable host or port is
    returned as it is: it names no server but itself.
    """
    address = (base_url or OPENAI_BASE_URL).strip()
    parts = urlsplit(address)
    host = (parts.hostname or "").rstrip(".")
    try:
        port = parts.port
    except ValueError:
        return address
    if not host:
        return address
    if ":" in host:
        host = f"[{host}]"
    return host if port in (None, _DEFAULT_PORTS.get(parts.scheme)) else f"{host}:{port}"


def is_openai_itself(base_url: str | None) -> bool:
    """Whether an address (or none) is OpenAI's own endpoint, however it is spelled."""
    return server_name(base_url) == server_name(OPENAI_BASE_URL)


def same_server(one: str, other: str) -> bool:
    """Whether two addresses name one server: the same scheme, host and port, whatever the path."""
    return urlsplit(one.strip()).scheme == urlsplit(other.strip()).scheme and server_name(
        one
    ) == server_name(other)


__all__ = ["is_openai_itself", "same_server", "server_name"]
