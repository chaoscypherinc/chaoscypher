# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""HTTP clients for the servers the settings name: they connect to the address that was checked.

The settings refuse an address that leads to a cloud metadata service, except the
default the environment gives: that one is only known where the program runs, and a
default nobody uses must not stop it (rootless Podman, where ``host.docker.internal``
is link-local). So the check that counts is the one here.

Every client of an Ollama server or a hub sends through :class:`CheckedTransport`. It
looks the name up once for each connection, refuses it when one of its addresses is
refused, and connects to those addresses: a second lookup, whose answer nobody checked,
does not happen. Only the connection uses the address. The request, the ``Host`` header
and the name the certificate is checked against stay as they were.

Through a proxy (``HTTP_PROXY`` and the like) it is the proxy that looks the name up and
connects. The name is then checked here before each request, and that is all we can do.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

import httpcore
import httpx

from chaoscypher_core.utils.url_safety import (
    AddressNotAllowedError,
    allowed_addresses,
    refusal,
    why_not_allowed,
)


_UNSUPPORTED = "This version of httpx or httpcore is not supported: addresses cannot be checked"

# What httpx hands to a transport it makes itself: with ours it would ignore them.
_TRANSPORT_OPTIONS = frozenset(
    {"verify", "cert", "trust_env", "http1", "http2", "limits", "proxy", "mounts"}
)

# How long one address has before the next is tried beside it (RFC 8305).
_NEXT_ADDRESS_SECONDS = 0.25


class RefusedConnectError(AddressNotAllowedError, httpx.ConnectError):
    """A request to an address that is not allowed: for its caller, a server not reached."""


class _RefusedHostError(Exception):
    """The host of a new connection leads to an address that is not allowed."""


def _addresses(host: str) -> list[str]:
    """Where to connect for a host.

    Raises:
        _RefusedHostError: It leads to an address that is not allowed.
        httpcore.ConnectError: The name is not known.
    """
    addresses = allowed_addresses(host)
    if addresses is None:
        raise _RefusedHostError
    if not addresses:
        msg = f"The name {host} is not known"
        raise httpcore.ConnectError(msg)
    return addresses


class _CheckedBackend(httpcore.NetworkBackend):
    """Connects to the checked addresses of a host, one after the other."""

    def __init__(self) -> None:
        """Connect as httpcore does."""
        self._inner = httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        """The first connection that succeeds; the last failure when none does.

        Each address but the last has its share of ``timeout``, so that a dead one does
        not use up all of it.
        """
        *others, last = _addresses(host)
        share = None if timeout is None else timeout / (len(others) + 1)
        for address in others:
            try:
                return self._inner.connect_tcp(address, port, share, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout):  # fmt: skip
                continue
        return self._inner.connect_tcp(last, port, timeout, local_address, socket_options)


class _AsyncCheckedBackend(httpcore.AsyncNetworkBackend):
    """Connects to the checked addresses of a host; a slow one does not hold up the next."""

    def __init__(self) -> None:
        """Connect as httpcore does."""
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        """The first connection that succeeds; the last failure when none does."""
        try:
            async with asyncio.timeout(timeout):
                waiting = await asyncio.to_thread(_addresses, host)
        except TimeoutError as error:
            msg = f"The name server did not answer for {host}"
            raise httpcore.ConnectTimeout(msg) from error

        running: set[asyncio.Task[httpcore.AsyncNetworkStream]] = set()
        failure: BaseException | None = None
        try:
            while waiting or running:
                if waiting:
                    attempt = self._inner.connect_tcp(
                        waiting.pop(0), port, timeout, local_address, socket_options
                    )
                    running.add(asyncio.ensure_future(attempt))
                await asyncio.wait(
                    running,
                    timeout=_NEXT_ADDRESS_SECONDS if waiting else None,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in [task for task in running if task.done()]:
                    running.remove(task)
                    if (failure := task.exception()) is None:
                        return task.result()
        finally:
            await _give_up(running)
        raise failure or httpcore.ConnectError(f"No address of {host} answered")

    async def sleep(self, seconds: float) -> None:
        """Between httpcore's own retries."""
        await self._inner.sleep(seconds)


async def _give_up(attempts: set[asyncio.Task[httpcore.AsyncNetworkStream]]) -> None:
    """End the attempts another address was faster than, and close what they opened."""
    for task in attempts:
        task.cancel()
    for outcome in await asyncio.gather(*attempts, return_exceptions=True):
        if isinstance(outcome, httpcore.AsyncNetworkStream):
            await outcome.aclose()


class CheckedTransport(httpx.BaseTransport, httpx.AsyncBaseTransport):
    """Sends a client's requests to addresses that are allowed; for a sync or an async client."""

    def __init__(
        self, setting: str, *, proxy: str | None = None, inner: httpx.MockTransport | None = None
    ) -> None:
        """Nothing is opened yet.

        Args:
            setting: What to set instead, for the message (``OLLAMA_URL_SETTING``).
            proxy: The proxy to send through; None to connect directly.
            inner: What answers in a test, instead of the network.
        """
        self._setting = setting
        self._proxy = proxy
        self._inner = inner
        self._sync: httpx.BaseTransport | None = inner
        self._async: httpx.AsyncBaseTransport | None = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Send it, or raise :class:`RefusedConnectError`."""
        if self._is_checked_before(request) and (
            reason := why_not_allowed(str(request.url), self._setting)
        ):
            raise RefusedConnectError(reason, request=request)
        if self._sync is None:
            self._sync = _sync_transport(self._proxy)
        try:
            return self._sync.handle_request(request)
        except _RefusedHostError:
            raise self._refused(request) from None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Send it, or raise :class:`RefusedConnectError`."""
        if self._is_checked_before(request) and (
            reason := await asyncio.to_thread(why_not_allowed, str(request.url), self._setting)
        ):
            raise RefusedConnectError(reason, request=request)
        if self._async is None:
            self._async = _async_transport(self._proxy)
        try:
            return await self._async.handle_async_request(request)
        except _RefusedHostError:
            raise self._refused(request) from None

    def close(self) -> None:
        """Close the connections of a sync client."""
        if self._sync is not None:
            self._sync.close()

    async def aclose(self) -> None:
        """Close the connections of an async client."""
        if self._async is not None:
            await self._async.aclose()

    def _is_checked_before(self, request: httpx.Request) -> bool:
        """Whether the check is due now: our own connections make it themselves."""
        ours = self._proxy is None and self._inner is None
        return not ours or request.url.scheme not in {"http", "https"}

    def _refused(self, request: httpx.Request) -> RefusedConnectError:
        return RefusedConnectError(refusal(str(request.url), self._setting), request=request)


def _sync_transport(proxy: str | None) -> httpx.HTTPTransport:
    """The transport of httpx itself, which connects to checked addresses unless a proxy connects."""
    transport = httpx.HTTPTransport(proxy=proxy)
    if proxy is None:
        _connect_with(transport, httpcore.ConnectionPool, _CheckedBackend())
    return transport


def _async_transport(proxy: str | None) -> httpx.AsyncHTTPTransport:
    """:func:`_sync_transport` for an async client."""
    transport = httpx.AsyncHTTPTransport(proxy=proxy)
    if proxy is None:
        _connect_with(transport, httpcore.AsyncConnectionPool, _AsyncCheckedBackend())
    return transport


def _connect_with(transport: Any, pool_type: type, backend: Any) -> None:
    """Give a transport's connection pool our way to connect.

    httpx has no option for it, so this reaches into the pool, and stops when it is not
    there: a new version must not quietly connect without the check.
    """
    pool = getattr(transport, "_pool", None)
    if not isinstance(pool, pool_type) or not hasattr(pool, "_network_backend"):
        raise RuntimeError(_UNSUPPORTED)
    pool._network_backend = backend  # noqa: SLF001 - no public way


def _environment_proxies() -> dict[str, str | None]:
    """The proxies of the environment, which httpx leaves out for a client given a transport.

    Raises:
        RuntimeError: httpx has its reader of them no longer: a proxy must not quietly go
            unused.
    """
    try:
        from httpx._utils import get_environment_proxies
    except ImportError as error:
        raise RuntimeError(_UNSUPPORTED) from error
    return get_environment_proxies()


def _refuse_transport_options(options: dict[str, Any]) -> None:
    """Stop at an option that would have no effect.

    Raises:
        TypeError: It belongs to the transport.
    """
    if ignored := sorted(_TRANSPORT_OPTIONS & options.keys()):
        msg = (
            f"{', '.join(ignored)}: httpx ignores this for a client with a transport of its own. "
            "Give it to the transports _sync_transport and _async_transport make."
        )
        raise TypeError(msg)


def checked_options(setting: str) -> dict[str, Any]:
    """The options that make an httpx client, sync or async, a checked one.

    For a library that makes its own client. The environment's proxies are used as
    httpx uses them.

    Args:
        setting: What to set instead, for the message (``OLLAMA_URL_SETTING``).
    """
    return {
        "transport": CheckedTransport(setting),
        "mounts": {
            pattern: None if proxy is None else CheckedTransport(setting, proxy=proxy)
            for pattern, proxy in _environment_proxies().items()
        },
    }


def checked_client(
    setting: str, *, transport: httpx.MockTransport | None = None, **options: Any
) -> httpx.AsyncClient:
    """An ``httpx.AsyncClient`` that raises :class:`RefusedConnectError` for a blocked address.

    Args:
        setting: What to set instead, for the message (``OLLAMA_URL_SETTING``).
        transport: What answers in a test, instead of the network.
        **options: The client's own options.

    Raises:
        TypeError: An option is the transport's (``verify``, ``limits``).
    """
    _refuse_transport_options(options)
    if transport is not None:
        return httpx.AsyncClient(transport=CheckedTransport(setting, inner=transport), **options)
    return httpx.AsyncClient(**checked_options(setting), **options)


def checked_sync_client(setting: str, **options: Any) -> httpx.Client:
    """:func:`checked_client` for code without an event loop."""
    _refuse_transport_options(options)
    return httpx.Client(**checked_options(setting), **options)
