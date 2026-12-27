# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A chat call never follows a redirect: the saved extra headers would go to the other host."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
from openai import DEFAULT_CONNECTION_LIMITS, APIStatusError

from chaoscypher_core.adapters.llm.providers import openai_provider
from chaoscypher_core.adapters.llm.providers.openai_provider import OpenAIProvider


class _Server(ThreadingHTTPServer):
    """A local server that records the requests it gets and redirects them, or refuses them."""

    def __init__(self, location: str | None = None) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.location = location
        self.seen: list[dict[str, str]] = []
        self.url = f"http://127.0.0.1:{self.server_port}/v1"


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["content-length"]))
        self.server.seen.append({k.lower(): v for k, v in self.headers.items()})
        self.send_response(307 if self.server.location else 400)
        if self.server.location:
            self.send_header("Location", self.server.location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        """Quiet."""


@pytest.fixture
def servers() -> Iterator[tuple[_Server, _Server]]:
    """The person's own server, which redirects every call to the other one."""
    other = _Server()
    own = _Server(f"{other.url}/chat/completions")
    for server in (own, other):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield own, other
    for server in (own, other):
        server.shutdown()
        server.server_close()


_PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


@pytest.fixture
def no_proxy_set(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No proxy in the environment, and clients built for it (they are kept for the process)."""
    for name in _PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    openai_provider._http_clients.cache_clear()
    yield
    openai_provider._http_clients.cache_clear()


def _socket_options(client: Any) -> list[tuple[int, int, int]]:
    return list(client._transport._pool._socket_options or [])


@pytest.mark.usefixtures("no_proxy_set")
def test_the_connections_keep_alive_as_the_librarys_own_do() -> None:
    """A quiet, minutes-long answer is probed, so a firewall in between does not drop it."""
    from langchain_openai.chat_models import _client_utils

    clients = openai_provider._http_clients()

    for client in clients.values():
        assert sorted(_socket_options(client)) == sorted(_client_utils._default_socket_options())
        assert client._transport._pool._max_connections == DEFAULT_CONNECTION_LIMITS.max_connections
        assert client.follow_redirects is False


@pytest.mark.usefixtures("no_proxy_set")
def test_a_proxy_in_the_environment_is_still_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """A transport of our own would turn httpx's proxy pickup off."""
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:9")

    clients = openai_provider._http_clients()

    for client in clients.values():
        proxied = client._transport_for_url(httpx.URL("https://llm.example.com/v1"))
        assert proxied is not client._transport
        assert b"127.0.0.1" in bytes(proxied._pool._proxy_url)
        assert client.follow_redirects is False


@pytest.mark.usefixtures("no_proxy_set")
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["async", "sync", "stream"])
async def test_a_chat_call_does_not_follow_a_redirect(
    servers: tuple[_Server, _Server], how: str
) -> None:
    own, other = servers
    provider = OpenAIProvider(
        {
            "openai_api_key": "local",  # pragma: allowlist secret
            "openai_base_url": own.url,
            "openai_chat_model": "example-model",
            "openai_default_headers": {"X-Example-Token": "not-for-others"},
            "llm_max_concurrent": 1,
            "llm_reserved_interactive": 0,
            "llm_enable_priority": True,
            "client_max_retries": 0,
            "llm_request_timeout": 10,
        }
    )

    async def call() -> None:
        if how == "async":
            await provider.llm.ainvoke("hello")
        elif how == "sync":
            provider.llm.invoke("hello")
        else:
            async for _chunk in provider.llm.astream("hello"):
                pass

    with pytest.raises(APIStatusError, match="307"):
        await call()

    assert [request["x-example-token"] for request in own.seen] == ["not-for-others"]
    assert other.seen == []
