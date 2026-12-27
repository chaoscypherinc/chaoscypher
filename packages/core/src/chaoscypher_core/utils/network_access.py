# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Who may reach this installation: only this computer, or other computers too.

Every HTTP server of the repo decides with the functions here, on plain values, so Cortex
and the CLI's fallback server cannot drift apart. Three rules run through all of them:

* **A forwarding header only ever takes trust away.** ``X-Forwarded-For: 127.0.0.1`` proves
  nothing; that such a header is there at all says that somebody stands in between.
* **In a container nobody can be proven to be on the same computer.** A published port can
  give every caller the same address (the gateway, the container's own, even loopback),
  differently under Docker, Docker Desktop and Podman. Only that a caller is *another*
  device can sometimes be seen.
* **What the start command says is a statement, not proof.** ``CHAOSCYPHER_PUBLISHED_ON``
  names the address the port is published on. It spares the setup code and picks the
  wizard's words. It never lets a caller in that would otherwise be refused.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import struct
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from chaoscypher_core.utils.host_header import host_allowed, request_hostname


if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence


PUBLISHED_ON_ENV = "CHAOSCYPHER_PUBLISHED_ON"
"""The address a container's port is published on, as the start command states it."""

LOOPBACK_BIND = "127.0.0.1"
ALL_ADDRESSES = "0.0.0.0"

_FORWARDING_HEADERS = frozenset(
    {"forwarded", "via", "x-real-ip", "x-client-ip", "true-client-ip", "cf-connecting-ip"}
)
_FORWARDING_PREFIXES = ("x-forwarded-", "tailscale-")
# Docker Desktop's own network: callers come from it, never from another device.
_DOCKER_DESKTOP = ipaddress.ip_network("192.168.65.0/24")
_HOST_ALIASES = ("host.docker.internal", "host.containers.internal")

type _Address = ipaddress.IPv4Address | ipaddress.IPv6Address


class NetworkAccess(StrEnum):
    """The answer to "may other computers reach this installation?"."""

    UNANSWERED = "unanswered"
    """An installation from before the question: it behaves as it did."""
    THIS_COMPUTER = "this_computer"
    HOME_NETWORK = "home_network"


class PublishedOn(StrEnum):
    """What the start command says about the container's port."""

    THIS_COMPUTER = "this_computer"
    NETWORK = "network"
    UNKNOWN = "unknown"


class Refusal(StrEnum):
    """Why a request is not answered."""

    HOST = "host_not_allowed"
    CALLER = "other_computer_not_allowed"


@dataclass(frozen=True, slots=True)
class Caller:
    """Where a request comes from, as far as this process can know it."""

    address: str
    """The TCP peer, or what our own nginx saw as its peer."""
    host: str
    """The raw Host header."""
    forwarded: bool
    """Whether somebody in between passed the request on (other than our own nginx)."""


@dataclass(frozen=True, slots=True)
class Surroundings:
    """What this process knows about its own network place."""

    container: bool
    published_on: PublishedOn = PublishedOn.UNKNOWN
    sees_callers: bool = True
    """False where the address belongs to a neighbour container, so it says nothing."""
    indistinct: frozenset[str] = frozenset()
    """Addresses the engine may give a caller on this computer (own ones, the gateway)."""
    docker_desktop: bool = False


# ---------------------------------------------------------------------------
# Reading the surroundings
# ---------------------------------------------------------------------------


def _parse(address: str) -> _Address | None:
    """The IP address in ``address`` (an IPv4 one also when wrapped in IPv6), or None."""
    try:
        parsed = ipaddress.ip_address(address.strip().split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        return parsed.ipv4_mapped
    return parsed


def is_loopback(name: str) -> bool:
    """Whether ``name`` is ``localhost`` or a loopback address (no DNS lookup)."""
    if name.strip().lower() == "localhost":
        return True
    address = _parse(name)
    return address is not None and address.is_loopback


def published_on(value: str | None) -> PublishedOn:
    """Read ``CHAOSCYPHER_PUBLISHED_ON``; what is missing or unreadable is UNKNOWN."""
    text = (value or "").strip().removeprefix("[").removesuffix("]")
    if not text:
        return PublishedOn.UNKNOWN
    if is_loopback(text):
        return PublishedOn.THIS_COMPUTER
    return PublishedOn.NETWORK if _parse(text) is not None else PublishedOn.UNKNOWN


def in_container() -> bool:
    """Whether this process runs in a container (Docker, Podman or Kubernetes)."""
    from chaoscypher_core.app_config.stop_window import is_all_in_one

    return (
        is_all_in_one()
        or Path("/.dockerenv").exists()
        or Path("/run/.containerenv").exists()
        or "KUBERNETES_SERVICE_HOST" in os.environ
    )


def _own_addresses(fib_trie: str) -> set[str]:
    """This machine's IPv4 addresses, from the text of ``/proc/net/fib_trie``."""
    found: set[str] = set()
    leaf = ""
    for line in fib_trie.splitlines():
        words = line.split()
        if words[:1] == ["|--"]:
            leaf = words[1]
        elif words[:3] == ["/32", "host", "LOCAL"] and leaf:
            found.add(leaf)
    return found


def _gateways(route: str) -> set[str]:
    """The IPv4 default gateways, from the text of ``/proc/net/route``."""
    found: set[str] = set()
    for line in route.splitlines()[1:]:
        fields = line.split()
        if len(fields) > 2 and fields[1] == "00000000" and fields[2] != "00000000":
            found.add(socket.inet_ntoa(struct.pack("=I", int(fields[2], 16))))
    return found


def _aliases(hosts: str) -> set[str]:
    """The addresses the engine gave this computer's names, from the text of ``/etc/hosts``."""
    found: set[str] = set()
    for line in hosts.splitlines():
        address, *names = line.split("#", 1)[0].split() or [""]
        if any(name in _HOST_ALIASES for name in names):
            found.add(address)
    return found


def _read(path: str) -> str:
    """The text of a system file, or nothing where there is none."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


@lru_cache(maxsize=1)
def read_surroundings() -> Surroundings:
    """This process's own network place, read once: it does not change while it runs."""
    from chaoscypher_core.app_config.stop_window import is_all_in_one

    if not in_container():
        return Surroundings(container=False)
    aliases = _aliases(_read("/etc/hosts"))
    parsed = [_parse(alias) for alias in aliases]
    return Surroundings(
        container=True,
        published_on=published_on(os.environ.get(PUBLISHED_ON_ENV)),
        # Only in the all-in-one does the nginx that saw the caller share our network place.
        sees_callers=is_all_in_one(),
        indistinct=frozenset(
            _own_addresses(_read("/proc/net/fib_trie"))
            | _gateways(_read("/proc/net/route"))
            | aliases
        ),
        docker_desktop=any(alias is not None and alias in _DOCKER_DESKTOP for alias in parsed),
    )


# ---------------------------------------------------------------------------
# Reading the caller
# ---------------------------------------------------------------------------


def read_caller(peer: str, headers: Mapping[str, str], *, through_our_nginx: bool) -> Caller:
    """The caller of a request.

    Args:
        peer: The address of the TCP connection.
        headers: The request's headers, names in lower case.
        through_our_nginx: Whether the request carries nginx's secret token. Only then is
            ``X-Real-IP`` our nginx's word, and then the headers nginx sets itself are no
            sign of a proxy in front of it.
    """
    host = headers.get("host", "")
    names = {
        name
        for name in headers
        if name in _FORWARDING_HEADERS or name.startswith(_FORWARDING_PREFIXES)
    }
    if not through_our_nginx:
        return Caller(address=peer, host=host, forwarded=bool(names))
    address = headers.get("x-real-ip", "").strip()
    # nginx appends its peer to what the caller sent: one entry means the caller sent none.
    passed_on = headers.get("x-forwarded-for", "").strip() not in {"", address}
    names -= {"x-real-ip", "x-forwarded-for", "x-forwarded-proto"}
    return Caller(address=address or "unknown", host=host, forwarded=passed_on or bool(names))


def visibly_elsewhere(caller: Caller, place: Surroundings) -> bool:
    """Whether the caller can be seen to be another device, or to come through a proxy.

    False means "cannot tell" in a container. Without one it means "on this computer".
    """
    if caller.forwarded:
        return True
    address = _parse(caller.address)
    if not place.container:
        return address is None or not address.is_loopback
    if not place.sees_callers or address is None or address.is_loopback:
        return False
    if place.docker_desktop and address in _DOCKER_DESKTOP:
        return False
    return str(address) not in place.indistinct


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


def setup_code_needed(caller: Caller, place: Surroundings) -> bool:
    """Whether this caller must give the setup code to create the account.

    Spared are only a caller this process can prove to be on the same computer and, in a
    container, one the start command says can come from nowhere else. A Host that is not
    loopback always needs it: a web page can point its own name at this computer.
    """
    if not is_loopback(request_hostname(caller.host)) or visibly_elsewhere(caller, place):
        return True
    return place.container and place.published_on is not PublishedOn.THIS_COMPUTER


def refusal(
    caller: Caller,
    place: Surroundings,
    *,
    access: NetworkAccess,
    allowed_hosts: Sequence[str],
    allow_external_access: bool,
) -> Refusal | None:
    """Why this request is refused under ``access``, or None when it may be answered.

    With the home network allowed, an IP address is a good Host: DNS rebinding needs a name.
    ``UNANSWERED`` is the rule from before the question, the Host allow-list alone.
    """
    if access is NetworkAccess.THIS_COMPUTER:
        # Host first: its answer says which address does work.
        if not host_allowed(caller.host, allowed_hosts=allowed_hosts, allow_external_access=False):
            return Refusal.HOST
        return Refusal.CALLER if visibly_elsewhere(caller, place) else None
    if access is NetworkAccess.HOME_NETWORK and _parse(request_hostname(caller.host)) is not None:
        return None
    if host_allowed(
        caller.host, allowed_hosts=allowed_hosts, allow_external_access=allow_external_access
    ):
        return None
    return Refusal.HOST


def bind_address(access: NetworkAccess, *, account_exists: bool) -> str:
    """The address a server without a container listens on when nobody named one.

    An installation that has an account but no answer is from before the question and keeps
    listening on every address.
    """
    if access is NetworkAccess.HOME_NETWORK:
        return ALL_ADDRESSES
    if access is NetworkAccess.UNANSWERED and account_exists:
        return ALL_ADDRESSES
    return LOOPBACK_BIND


def hosts_with(allowed_hosts: Iterable[str], host_header: str) -> list[str]:
    """``allowed_hosts`` and the name in ``host_header``, unless it is there or an address."""
    hosts = list(allowed_hosts)
    name = request_hostname(host_header)
    if name and _parse(name) is None and name not in {host.lower() for host in hosts}:
        hosts.append(name)
    return hosts


__all__ = [
    "ALL_ADDRESSES",
    "LOOPBACK_BIND",
    "PUBLISHED_ON_ENV",
    "Caller",
    "NetworkAccess",
    "PublishedOn",
    "Refusal",
    "Surroundings",
    "bind_address",
    "hosts_with",
    "in_container",
    "is_loopback",
    "published_on",
    "read_caller",
    "read_surroundings",
    "refusal",
    "setup_code_needed",
    "visibly_elsewhere",
]
