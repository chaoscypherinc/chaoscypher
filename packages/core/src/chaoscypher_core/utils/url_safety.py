# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""URL safety validation for SSRF protection.

Blocks cloud metadata endpoints and dangerous URL schemes. Chaos Cypher
is a local-first application that needs to reach local LLM services
(Ollama), Docker containers, and LAN resources, so private / loopback
IPs remain allowed in the default (permissive) policy. The strict
policy — used by URL-import endpoints that accept arbitrary user-supplied
URLs — additionally blocks anything that resolves *at check time* to a
private range, rejecting a public hostname that points at
``169.254.169.254`` / ``127.0.0.1``.

DNS rebinding caveat: ``validate_url_safety`` resolves the host to vet it,
but if the caller then hands the *hostname* to an HTTP client the client
re-resolves it at connect time — an attacker controlling DNS can flip the
answer between check and connect. ``validate_url_safety`` alone does NOT
close that window. The servers the settings name are asked through
:mod:`chaoscypher_core.utils.checked_http`, whose clients connect to the
addresses that were checked. Other callers that need it closed must dial the
vetted address directly: use :func:`resolve_pinned_ip` to obtain a validated IP,
connect to that IP, and carry the original Host header + TLS SNI (see the HTTP
request workflow plugin for the reference implementation).

What IS blocked (default policy):
- Cloud metadata IPs (169.254.0.0/16 link-local)
- Cloud metadata hostnames (AWS/GCP/Azure/Oracle/Alibaba IBM DigitalOcean)
- Non-HTTP schemes (file://, ftp://, gopher://, data:, javascript:)

What the strict policy additionally blocks (``strict=True``):
- Any hostname that resolves to private/loopback/reserved/link-local/
  multicast/unspecified IPs (DNS rebinding defense, at check time)
- Any other non-globally-routable address, e.g. shared/CGNAT
  ``100.64.0.0/10`` (Tailscale tailnets)

Addresses are classified by value, not spelling: IPv4-mapped IPv6
(``::ffff:a.b.c.d``) is unwrapped to its IPv4 form, and integer /
short-dotted hosts (``http://1684301000/``) are resolved to the address
they denote before the checks run.
"""

import ipaddress
import socket
from urllib.parse import urlparse

import structlog


logger = structlog.get_logger(__name__)

OLLAMA_URL_SETTING = "the Ollama URL"
LEXICON_URL_SETTING = "the Lexicon URL"
OPENAI_URL_SETTING = "the OpenAI server's URL"
EMBEDDING_URL_SETTING = "the embedding server's URL"


class AddressNotAllowedError(Exception):
    """A connection was refused because of where its address leads (:func:`why_not_allowed`)."""


_ALLOWED_SCHEMES = {"http", "https"}

_BLOCKED_HOSTS = {
    "metadata.google.internal",
    "metadata.azure.internal",
    "metadata.oraclecloud.com",
    "metadata.digitalocean.com",
    "169.254.169.254",  # AWS/GCP metadata
    "100.100.100.200",  # Alibaba Cloud metadata
    "192.0.0.192",  # Oracle Cloud metadata
    "fd00:ec2::254",  # AWS IPv6 metadata
}

# Additional CIDR ranges that are always blocked regardless of policy.
_BLOCKED_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("169.254.0.0/16"),  # link-local (covers cloud metadata)
    ipaddress.ip_network("161.26.0.0/16"),  # IBM Cloud services
    ipaddress.ip_network("100.100.100.200/32"),  # Alibaba Cloud metadata
    ipaddress.ip_network("192.0.0.192/32"),  # Oracle Cloud metadata
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS metadata over IPv6
)

# IPv6 addresses with an IPv4 one in their last 32 bits: NAT64, and the old "compatible" form.
# (6to4, 2002::/16, has it in other bits.)
_EMBEDDING_NETWORKS = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("::/96"))


def _embedded_ipv4(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | None:
    """The IPv4 address inside an IPv6 one that a gateway may turn it into, or None."""
    if isinstance(ip, ipaddress.IPv4Address) or ip.is_loopback or ip.is_unspecified:
        return None
    if ip.sixtofour is not None:
        return ip.sixtofour
    if not any(ip in net for net in _EMBEDDING_NETWORKS):
        return None
    return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)


def _normalise_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Unwrap an IPv4-mapped IPv6 address (``::ffff:a.b.c.d``) to IPv4.

    Without this, ``ip in <IPv4Network>`` is always False for the mapped
    spelling, so ``[::ffff:161.26.0.1]`` would slip past the IPv4 ranges.
    """
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _ip_is_unsafe_public_or_metadata(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if the address must be blocked in every policy.

    Covers cloud-metadata IPs (link-local ``169.254.0.0/16`` plus the
    vendor-specific ranges enumerated in ``_BLOCKED_NETWORKS``).
    """
    ip = _normalise_ip(ip)
    if ip.is_link_local:
        return True
    if embedded := _embedded_ipv4(ip):
        return _ip_is_unsafe_public_or_metadata(embedded)
    return any(ip in net for net in _BLOCKED_NETWORKS)


def _ip_is_unsafe_strict(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if an IP is unsafe under the strict policy.

    Strict policy blocks loopback, private, reserved, multicast, and
    unspecified addresses, plus anything else that is not globally
    routable (e.g. shared/CGNAT ``100.64.0.0/10``) — the full set of
    non-public destinations.
    """
    ip = _normalise_ip(ip)
    return (
        not ip.is_global
        or ip.is_loopback
        or ip.is_private
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_link_local
        or any(ip in net for net in _BLOCKED_NETWORKS)
    )


def _resolve_all(hostname: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve a hostname to all of its A/AAAA addresses.

    Returns an empty list on resolution failure; callers should treat
    an empty list as "unable to validate" and reject strictly.
    """
    try:
        infos = socket.getaddrinfo(hostname, None)
    except (OSError, UnicodeError):  # fmt: skip
        return []
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        try:
            ips.append(ipaddress.ip_address(info[4][0]))
        except (ValueError, IndexError):  # fmt: skip
            continue
    return ips


def _host_of(url: str) -> str | None:
    """The host of an http(s) address in lower case; None for any other address."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme not in _ALLOWED_SCHEMES:
        logger.debug("url_blocked_scheme", scheme=parsed.scheme)
        return None
    return host or None


def allowed_addresses(host: str, *, strict: bool = False) -> list[str] | None:
    """The addresses a host leads to, looked up once: the ones to connect to.

    May ask the name server: not for an event loop.

    Args:
        host: A name or an IP address (IPv6 without brackets).
        strict: When True, private, loopback and reserved addresses are refused too.

    Returns:
        The addresses in the resolver's order; none when the name is not known. None when
        the host is refused: one refused address among several refuses it.
    """
    host = host.lower()
    if host in _BLOCKED_HOSTS:
        logger.warning("url_blocked_cloud_metadata", hostname=host)
        return None
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        addresses = _resolve_all(host)
    for ip in addresses:
        if _ip_is_unsafe_public_or_metadata(ip):
            logger.warning("url_blocked_metadata_ip", hostname=host, ip=str(ip))
            return None
        if strict and _ip_is_unsafe_strict(ip):
            logger.warning("url_blocked_strict_ip", hostname=host, ip=str(ip))
            return None
    return list(dict.fromkeys(str(ip) for ip in addresses))


def validate_url_safety(url: str, *, strict: bool = False) -> bool:
    """Check whether a URL is safe to fetch.

    Args:
        url: The URL to validate.
        strict: When True, block anything that resolves to a
            private/loopback/reserved IP (DNS rebinding defense). Use
            for endpoints that accept arbitrary user-supplied URLs.
            When False (default), allow private IPs so local services
            like Ollama remain reachable.

    Returns:
        True if safe to fetch, False if blocked. A name that is not known is
        blocked under the strict policy only: the default one tolerates it
        (e.g. an internal name that only resolves later).

    """
    host = _host_of(url)
    if host is None:
        return False
    addresses = allowed_addresses(host, strict=strict)
    if addresses is None:
        return False
    if strict and not addresses:
        logger.warning("url_blocked_unresolvable_strict", hostname=host)
        return False
    return True


def why_not_allowed(url: str, setting: str) -> str | None:
    """What to tell a person whose configured server is at a blocked address; None when it is not.

    :func:`validate_url_safety` under the default policy. May ask the name server: not
    for an event loop.

    Args:
        url: The address about to be asked. Only its host and port are shown.
        setting: What to set instead (:data:`OLLAMA_URL_SETTING`).
    """
    return None if validate_url_safety(url) else refusal(url, setting)


def refusal(url: str, setting: str) -> str:
    """The sentence of :func:`why_not_allowed` for an address already found to be refused."""
    if _host_of(url) is None:
        return (
            "Chaos Cypher connects only to an address that starts with http:// or https:// and "
            f"names a server: set {setting} to one."
        )
    parsed = urlparse(url)
    host = f"[{parsed.hostname}]" if ":" in (parsed.hostname or "") else parsed.hostname
    try:
        port = f":{parsed.port}" if parsed.port else ""
    except ValueError:  # part of a password with a slash in it, for one
        port = ""
    return (
        f"Chaos Cypher does not connect to {host}{port}, because it leads to a link-local or cloud "
        f"metadata address: set {setting} to another address of your server (for a server on "
        "this computer under rootless Podman, see Podman in the installation guide)."
    )


def refused_address(error: BaseException | None) -> str | None:
    """The :class:`AddressNotAllowedError` message behind ``error``, or None.

    A client library may answer with an error of its own; the refusal is then what it
    was handling.
    """
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, AddressNotAllowedError):
            return str(error)
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return None


def leads_to_the_internet(url: str) -> bool | None:
    """Whether some address of the URL's host is not loopback, private or otherwise local.

    May ask the name server: not for an event loop.

    Returns:
        The answer, or None when the host has no address (the name is not known).
    """
    hostname = urlparse(url).hostname or ""
    try:
        addresses = [ipaddress.ip_address(hostname)]
    except ValueError:
        addresses = _resolve_all(hostname)
    if not addresses:
        return None
    return not all(_ip_is_unsafe_strict(address) for address in addresses)


def resolve_pinned_ip(url: str, *, strict: bool = False) -> str | None:
    """Resolve *url*'s host once and return a single validated IP to dial.

    ``validate_url_safety`` answers "is this safe?" but leaves the caller to
    hand the *hostname* to the HTTP client, which re-resolves it at connect
    time — a DNS-rebinding window where the vetted address and the dialed
    address differ. This helper instead returns the concrete IP to connect
    to. By dialing that exact IP (and carrying the original Host header + TLS
    SNI), the address that was checked is the address that is used.

    The per-IP policy is identical to ``validate_url_safety``: cloud-metadata
    targets are blocked always; ``strict`` additionally blocks
    private/loopback/reserved. The one deliberate difference is that an
    *unresolvable* host returns ``None`` even under the permissive policy —
    there is no concrete address to pin, so it cannot be dialed safely.

    Args:
        url: The URL whose host should be resolved and validated.
        strict: When True, also reject private/loopback/reserved targets.

    Returns:
        A validated IP literal (IPv4 or IPv6, unbracketed) to pin the
        connection to, or ``None`` when the URL is unsafe or unresolvable.
        Callers MUST treat ``None`` as "blocked".

    """
    host = _host_of(url)
    if host is None:
        return None
    addresses = allowed_addresses(host, strict=strict)
    if addresses is None:
        return None
    if not addresses:
        logger.warning("url_blocked_unresolvable_pin", hostname=host)
        return None
    return addresses[0]
