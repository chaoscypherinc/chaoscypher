# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A client for a server the settings name connects to the address that was checked.

Until 2026-12-24 the name was looked up once for the check and again for the connection,
so a name server that changed its answer in between chose where the request went.
"""

from __future__ import annotations

import asyncio
import datetime
import http.server
import ipaddress
import socket
import ssl
import threading
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from chaoscypher_core.utils import checked_http
from chaoscypher_core.utils.checked_http import (
    RefusedConnectError,
    checked_client,
    checked_sync_client,
)


NAME = "model-server.test"
SETTING = "the Ollama URL"
METADATA = "169.254.169.254"


class _Server(http.server.ThreadingHTTPServer):
    """Answers every request, and keeps what it was asked and under which name."""

    daemon_threads = True

    def __init__(self) -> None:
        self.asked: list[tuple[str, str | None]] = []
        super().__init__(("127.0.0.1", 0), _Handler)

    def handle_error(self, *_args: object) -> None:
        """Nothing on the test's output: a client that refuses the certificate hangs up."""


class _Handler(http.server.BaseHTTPRequestHandler):
    server: _Server

    def do_GET(self) -> None:
        self.server.asked.append((self.path, self.headers.get("Host")))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *_args: object) -> None:
        """Nothing on the test's output."""


@pytest.fixture
def start() -> Iterator[Callable[..., _Server]]:
    """Starts a server on this computer, with TLS when it is given a context."""
    started: list[_Server] = []

    def _start(context: ssl.SSLContext | None = None) -> _Server:
        server = _Server()
        if context is not None:
            server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append(server)
        return server

    yield _start
    for server in started:
        server.shutdown()
        server.server_close()


@pytest.fixture(autouse=True)
def _no_proxy_of_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """What the name server says of :data:`NAME`, one entry a lookup; the last one stays."""
    planned: list[list[str]] = []
    real = socket.getaddrinfo

    def getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        name = host.decode() if isinstance(host, bytes) else host
        if name != NAME:
            ipaddress.ip_address(name)  # a test asks for no other name
            return real(host, port, *args, **kwargs)
        found = planned.pop(0) if len(planned) > 1 else planned[0]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0)) for ip in found]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return planned


Ask = Callable[[str], Awaitable[httpx.Response]]
Start = Callable[..., _Server]


@pytest.fixture(params=["async", "sync"])
def ask(request: pytest.FixtureRequest) -> Ask:
    """One request through a client of each kind."""

    async def with_async(url: str) -> httpx.Response:
        async with checked_client(SETTING, timeout=5) as client:
            return await client.get(url)

    async def with_sync(url: str) -> httpx.Response:
        with checked_sync_client(SETTING, timeout=5) as client:
            return client.get(url)

    return with_sync if request.param == "sync" else with_async


@pytest.mark.parametrize("later", ["127.0.0.2", METADATA])
async def test_a_second_answer_of_the_name_server_is_not_used(
    ask: Ask, start: Start, answers: list[list[str]], later: str
) -> None:
    server = start()
    answers += [["127.0.0.1"], [later]]
    assert (await ask(f"http://{NAME}:{server.server_port}/a")).text == "ok"
    assert server.asked == [("/a", f"{NAME}:{server.server_port}")]


async def test_the_next_address_is_tried(ask: Ask, start: Start, answers: list[list[str]]) -> None:
    server = start()
    answers.append(["127.0.0.2", "127.0.0.1"])
    assert (await ask(f"http://{NAME}:{server.server_port}/a")).text == "ok"


async def test_no_address_answers(ask: Ask, answers: list[list[str]]) -> None:
    with socket.socket() as taken:  # bound, and not listening
        taken.bind(("127.0.0.1", 0))
        answers.append(["127.0.0.1"])
        with pytest.raises(httpx.ConnectError) as caught:
            await ask(f"http://{NAME}:{taken.getsockname()[1]}/")
    assert not isinstance(caught.value, RefusedConnectError)


async def test_a_name_that_is_not_known(ask: Ask, answers: list[list[str]]) -> None:
    answers.append([])
    with pytest.raises(httpx.ConnectError, match=f"{NAME} is not known"):
        await ask(f"http://{NAME}/")


async def test_one_refused_address_refuses_the_name(
    ask: Ask, start: Start, answers: list[list[str]]
) -> None:
    server = start()
    answers.append(["127.0.0.1", METADATA])
    with pytest.raises(RefusedConnectError, match=f"to {NAME}.*set the Ollama URL"):
        await ask(f"http://{NAME}:{server.server_port}/")
    assert server.asked == []


async def test_another_scheme_is_refused(ask: Ask) -> None:
    with pytest.raises(RefusedConnectError, match="starts with http"):
        await ask("ftp://10.0.0.5/")


def _certificate(name: str, folder: Path) -> tuple[ssl.SSLContext, Path]:
    """A server's TLS context for ``name``, and the file that makes a client trust it."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    trusted = folder / "trusted.pem"
    trusted.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    both = folder / "server.pem"
    both.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + trusted.read_bytes()
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(both)
    return context, trusted


@pytest.mark.parametrize("certified", [NAME, "another.test"])
async def test_the_certificate_is_checked_against_the_name(
    ask: Ask,
    start: Start,
    answers: list[list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    certified: str,
) -> None:
    context, trusted = _certificate(certified, tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", str(trusted))
    server = start(context)
    answers.append(["127.0.0.1"])
    url = f"https://{NAME}:{server.server_port}/a"
    if certified == NAME:
        assert (await ask(url)).text == "ok"
        assert server.asked == [("/a", f"{NAME}:{server.server_port}")]
    else:
        with pytest.raises(httpx.ConnectError, match="Hostname mismatch"):
            await ask(url)
        assert server.asked == []


async def test_a_proxy_is_used_and_gets_no_refused_name(
    ask: Ask, start: Start, answers: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy = start()
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.server_port}")
    answers.append(["10.0.0.7"])
    assert (await ask(f"http://{NAME}/a")).text == "ok"
    assert proxy.asked == [(f"http://{NAME}/a", NAME)]

    answers[:] = [[METADATA]]
    with pytest.raises(RefusedConnectError):
        await ask(f"http://{NAME}/b")
    assert len(proxy.asked) == 1


async def test_no_proxy_connects_directly(
    ask: Ask, start: Start, answers: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy, server = start(), start()
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.server_port}")
    monkeypatch.setenv("NO_PROXY", NAME)
    answers += [["127.0.0.1"], ["127.0.0.2"]]
    assert (await ask(f"http://{NAME}:{server.server_port}/a")).text == "ok"
    assert proxy.asked == []


class _Stream(httpcore.AsyncMockStream):
    closed = False

    async def aclose(self) -> None:
        self.closed = True


async def test_a_silent_address_does_not_hold_up_the_next(
    answers: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slow attempt ends with the wait, also when it connects at that very moment."""
    streams = {"10.0.0.1": _Stream([]), "10.0.0.2": _Stream([])}
    ended: list[str] = []

    async def connect_tcp(_self: Any, host: str, *_args: Any) -> _Stream:
        if host == "10.0.0.1":
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                ended.append(host)  # and it connected all the same
        return streams[host]

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    monkeypatch.setattr(checked_http, "_NEXT_ADDRESS_SECONDS", 0.01)
    answers.append(["10.0.0.1", "10.0.0.2"])
    async with asyncio.timeout(5):
        stream = await checked_http._AsyncCheckedBackend().connect_tcp(NAME, 80, timeout=60)
    assert stream is streams["10.0.0.2"]
    assert streams["10.0.0.2"].closed is False
    assert ended == ["10.0.0.1"]
    assert streams["10.0.0.1"].closed is True


async def test_a_name_server_that_does_not_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def allowed_addresses(_host: str) -> list[str]:
        release.wait(5)
        return []

    monkeypatch.setattr(checked_http, "allowed_addresses", allowed_addresses)
    try:
        async with checked_client(SETTING, timeout=0.05) as client:
            with pytest.raises(httpx.ConnectTimeout, match="did not answer"):
                await client.get(f"http://{NAME}/")
    finally:
        release.set()


def test_a_dead_address_has_only_its_share_of_the_time(
    answers: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[tuple[str, float | None]] = []

    def connect_tcp(
        _self: Any, host: str, _port: int, timeout: float | None, *_args: Any
    ) -> httpcore.NetworkStream:
        given.append((host, timeout))
        if host != "10.0.0.3":
            raise httpcore.ConnectTimeout
        return httpcore.MockStream([])

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect_tcp)
    answers.append(["10.0.0.1", "10.0.0.2", "10.0.0.3"])
    backend = checked_http._CheckedBackend()
    backend.connect_tcp(NAME, 80, timeout=6)
    assert given == [("10.0.0.1", 2), ("10.0.0.2", 2), ("10.0.0.3", 6)]
    given.clear()
    backend.connect_tcp(NAME, 80)
    assert [timeout for _, timeout in given] == [None, None, None]


@pytest.mark.parametrize("make", [checked_client, checked_sync_client])
@pytest.mark.parametrize("option", ["verify", "limits"])
def test_an_option_without_effect_is_refused(make: Callable[..., Any], option: str) -> None:
    with pytest.raises(TypeError, match=f"^{option}: httpx ignores"):
        make(SETTING, **{option: None})


def test_an_httpx_without_its_proxy_reader_stops_the_client_and_not_the_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr("httpx._utils.get_environment_proxies")
    with pytest.raises(RuntimeError, match="not supported"):
        checked_client(SETTING)


def test_an_httpx_without_the_pool_is_not_used_unchecked() -> None:
    with pytest.raises(RuntimeError, match="not supported"):
        checked_http._connect_with(SimpleNamespace(), httpcore.ConnectionPool, object())
