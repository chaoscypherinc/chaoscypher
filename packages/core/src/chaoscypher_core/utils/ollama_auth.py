# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The API key of an Ollama server, for every request to one.

A key belongs to an address: ``llm.ollama_api_keys`` maps a server's address to its key,
and a request gets the key of the address it goes to, or none. A key never travels over
plain ``http://`` to a host on the internet.

Every client that calls Ollama takes its key from here, as ``auth=ollama_auth(settings.llm)``
(also the one inside ``ChatOllama``). ``test_ollama_auth.py`` fails for one that does not.
"""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING

import httpx
import structlog

from chaoscypher_core.utils.url_safety import leads_to_the_internet


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator, Mapping

    from pydantic import SecretStr

    from chaoscypher_core.settings import LLMSettings


logger = structlog.get_logger(__name__)

KEY_VARIABLE = "OLLAMA_API_KEY"
"""The environment variable the ``ollama`` library reads by itself, for whatever server it calls."""

_DEFAULT_PORTS = {"http": 80, "https": 443}


class OllamaKeyNotSentError(httpx.TransportError):
    """The key would cross the internet unencrypted, so the request was not made.

    Its message is ours and names no key.
    """

    def __init__(self) -> None:
        """Initialize the error."""
        super().__init__(
            "The Ollama server's address starts with http:// and leads over the internet, so "
            "its API key would travel unencrypted. Use its https:// address."
        )


def server_address(url: str) -> str:
    """The server a URL leads to, as ``scheme://host[:port]``; two URLs of one server give one text.

    The port is left out when it is the scheme's own.

    Raises:
        ValueError: The URL is no ``http(s)`` address with a host.
    """
    try:
        parsed = httpx.URL(url.strip())
    except httpx.InvalidURL:
        parsed = httpx.URL("")
    if parsed.scheme not in _DEFAULT_PORTS or not parsed.host:
        msg = "not an http(s) address"
        raise ValueError(msg)
    host = f"[{parsed.host}]" if ":" in parsed.host else parsed.host
    port = "" if parsed.port in (None, _DEFAULT_PORTS[parsed.scheme]) else f":{parsed.port}"
    return f"{parsed.scheme}://{host.lower()}{port}"


def _server_or_none(url: str) -> str | None:
    """:func:`server_address`, or None for what is no address: the client itself says so."""
    try:
        return server_address(url)
    except ValueError:
        return None


def ollama_keys(llm: LLMSettings) -> dict[str, SecretStr]:
    """Each Ollama server's key by :func:`server_address`.

    ``OLLAMA_API_KEY`` names no server. It is the key of the server in the settings, as
    long as the enabled instances are one server; with several, nobody can tell whose it is.
    """
    from pydantic import SecretStr

    keys = {
        server_address(url): key
        for url, key in llm.ollama_api_keys.items()
        if key.get_secret_value()
    }
    if from_environment := os.environ.get(KEY_VARIABLE):
        servers = {_server_or_none(inst.base_url) for inst in llm.ollama_instances if inst.enabled}
        if len(servers) == 1 and (server := servers.pop()):
            keys.setdefault(server, SecretStr(from_environment))
    return keys


def _check_transport(url: str) -> None:
    """Refuse to send a key unencrypted over the internet. May ask the name server.

    Raises:
        OllamaKeyNotSentError: It would be.
        httpx.ConnectError: The host's name is not known, so nobody can tell.
    """
    if url.lower().startswith("https://"):
        return
    outside = leads_to_the_internet(url)
    if outside is None:
        msg = "The Ollama server's host name was not found."
        raise httpx.ConnectError(msg)
    if outside:
        logger.warning("ollama_key_not_sent", reason="plain_http")
        raise OllamaKeyNotSentError


class OllamaAuth(httpx.Auth):
    """Gives a request the key of the server it goes to, and no other.

    ``httpx`` takes the header off again when a redirect leads to another server.
    """

    def __init__(self, keys: Mapping[str, SecretStr]) -> None:
        """Take the keys by :func:`server_address` (:func:`ollama_keys`)."""
        self._keys = dict(keys)

    def _key_for(self, request: httpx.Request) -> str | None:
        """The key for this request's server; without one, the library's own header is removed."""
        key = self._keys.get(_server_or_none(str(request.url)) or "")
        if key is not None:
            return key.get_secret_value()
        sent = request.headers.get("Authorization")
        if sent is not None and sent.lower().startswith("bearer "):
            # The ``ollama`` library put ``OLLAMA_API_KEY`` there, as it was when the client
            # was made, without asking whose key it is. Nothing of ours sets a bearer token.
            del request.headers["Authorization"]
            logger.warning("ollama_environment_key_not_sent", host=request.url.host)
        elif sent is None and request.url.username:
            # What httpx does with a name and password in the address when it is given no auth.
            basic = httpx.BasicAuth(request.url.username, request.url.password)
            next(basic.auth_flow(request))
        return None

    def sync_auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        """Add the key, if this server has one."""
        if key := self._key_for(request):
            _check_transport(str(request.url))
            request.headers["Authorization"] = f"Bearer {key}"
        yield request

    async def async_auth_flow(
        self, request: httpx.Request
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        """Add the key, if this server has one; the name server is asked off the event loop."""
        if key := self._key_for(request):
            await asyncio.to_thread(_check_transport, str(request.url))
            request.headers["Authorization"] = f"Bearer {key}"
        yield request


def ollama_auth(llm: LLMSettings) -> OllamaAuth:
    """The ``auth=`` of an ``httpx`` client that calls the Ollama servers of these settings."""
    return OllamaAuth(ollama_keys(llm))


__all__ = [
    "OllamaAuth",
    "OllamaKeyNotSentError",
    "ollama_auth",
    "ollama_keys",
    "server_address",
]
