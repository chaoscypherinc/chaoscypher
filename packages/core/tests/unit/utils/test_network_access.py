# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Who may reach the installation: the rules every HTTP server of the repo shares."""

from __future__ import annotations

import pytest

from chaoscypher_core.utils import network_access
from chaoscypher_core.utils.network_access import (
    ALL_ADDRESSES,
    LOOPBACK_BIND,
    Caller,
    NetworkAccess,
    PublishedOn,
    Refusal,
    Surroundings,
    bind_address,
    hosts_with,
    published_on,
    read_caller,
    refusal,
    setup_code_needed,
    visibly_elsewhere,
)


BARE = Surroundings(container=False)
GATEWAY = "172.17.0.1"
OWN = "10.89.0.2"
STATED = Surroundings(
    container=True,
    published_on=PublishedOn.THIS_COMPUTER,
    indistinct=frozenset({GATEWAY, OWN}),
)
UNSTATED = Surroundings(container=True, indistinct=frozenset({GATEWAY, OWN}))
LAN = "192.168.1.77"
DEFAULT_HOSTS = ["localhost", "127.0.0.1", "::1"]


def _caller(address: str = "127.0.0.1", host: str = "localhost", *, forwarded: bool = False):
    return Caller(address=address, host=host, forwarded=forwarded)


def _refused(caller: Caller, place: Surroundings, access: NetworkAccess, **over) -> Refusal | None:
    options = {"allowed_hosts": DEFAULT_HOSTS, "allow_external_access": False, **over}
    return refusal(caller, place, access=access, **options)


# --- what the start command states -------------------------------------------------------


@pytest.mark.parametrize(
    "value", ["127.0.0.1", " 127.0.0.1 ", "127.0.0.53", "::1", "[::1]", "localhost"]
)
def test_a_loopback_statement(value: str) -> None:
    assert published_on(value) is PublishedOn.THIS_COMPUTER


@pytest.mark.parametrize("value", ["0.0.0.0", "::", "192.168.1.5"])
def test_a_network_statement(value: str) -> None:
    assert published_on(value) is PublishedOn.NETWORK


@pytest.mark.parametrize("value", [None, "", "  ", "yes", "127.0.0.1:80", "localhost.evil.example"])
def test_what_is_missing_or_unreadable_says_nothing(value: str | None) -> None:
    assert published_on(value) is PublishedOn.UNKNOWN


# --- reading the caller ------------------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [
        "x-forwarded-for",
        "x-forwarded-host",
        "forwarded",
        "via",
        "x-real-ip",
        "tailscale-user-login",
    ],
)
def test_any_forwarding_header_takes_trust_away(header: str) -> None:
    caller = read_caller(
        "127.0.0.1", {"host": "localhost", header: "127.0.0.1"}, through_our_nginx=False
    )
    assert caller.address == "127.0.0.1"
    assert caller.forwarded
    assert setup_code_needed(caller, BARE)


def test_our_nginx_names_the_caller_and_is_no_proxy_in_front() -> None:
    headers = {
        "host": "localhost",
        "x-real-ip": LAN,
        "x-forwarded-for": LAN,
        "x-forwarded-proto": "http",
    }
    assert read_caller("127.0.0.1", headers, through_our_nginx=True) == _caller(LAN)


def test_what_the_caller_sent_to_nginx_shows_as_a_proxy() -> None:
    headers = {
        "host": "localhost",
        "x-real-ip": GATEWAY,
        "x-forwarded-for": f"127.0.0.1, {GATEWAY}",
    }
    assert read_caller("127.0.0.1", headers, through_our_nginx=True).forwarded


def test_without_the_token_the_real_ip_header_is_not_believed() -> None:
    caller = read_caller(
        LAN, {"host": "localhost", "x-real-ip": "127.0.0.1"}, through_our_nginx=False
    )
    assert caller.address == LAN


# --- elsewhere or cannot tell --------------------------------------------------------------


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
def test_loopback_is_here(address: str) -> None:
    assert not visibly_elsewhere(_caller(address), BARE)


@pytest.mark.parametrize("address", [LAN, "fe80::1%eth0", "unknown", ""])
def test_without_a_container_anything_else_is_elsewhere(address: str) -> None:
    assert visibly_elsewhere(_caller(address), BARE)


@pytest.mark.parametrize("address", [GATEWAY, OWN, "127.0.0.1", f"::ffff:{GATEWAY}"])
def test_addresses_an_engine_gives_everybody_cannot_be_told_apart(address: str) -> None:
    assert not visibly_elsewhere(_caller(address), STATED)


def test_another_device_shows_in_a_container() -> None:
    assert visibly_elsewhere(_caller(LAN), STATED)


def test_docker_desktops_own_network_is_this_computer() -> None:
    desktop = Surroundings(container=True, docker_desktop=True)
    assert not visibly_elsewhere(_caller("192.168.65.1"), desktop)
    assert visibly_elsewhere(_caller("192.168.65.1"), UNSTATED)


def test_a_neighbour_containers_address_says_nothing() -> None:
    assert not visibly_elsewhere(_caller(LAN), Surroundings(container=True, sees_callers=False))


# --- the setup code ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("caller", "place", "needed"),
    [
        (_caller(), BARE, False),
        (_caller(LAN), BARE, True),
        (_caller(host="rebound.example"), BARE, True),
        (_caller(host=""), BARE, True),
        (_caller(forwarded=True), BARE, True),
        (_caller(GATEWAY), STATED, False),
        (_caller(GATEWAY), UNSTATED, True),
        (_caller("127.0.0.1"), UNSTATED, True),  # some engines give everybody loopback
        (_caller(GATEWAY), Surroundings(container=True, published_on=PublishedOn.NETWORK), True),
        (_caller(LAN), STATED, True),
        (_caller(GATEWAY, "192.168.1.5"), STATED, True),
        (_caller(GATEWAY, "rebound.example"), STATED, True),
        (_caller(GATEWAY, forwarded=True), STATED, True),
    ],
)
def test_who_needs_the_setup_code(caller: Caller, place: Surroundings, needed: bool) -> None:
    assert setup_code_needed(caller, place) is needed


# --- after setup ---------------------------------------------------------------------------


@pytest.mark.parametrize("place", [BARE, STATED, UNSTATED])
def test_only_this_computer(place: Surroundings) -> None:
    only = NetworkAccess.THIS_COMPUTER
    assert _refused(_caller(), place, only) is None
    assert _refused(_caller(LAN), place, only) is Refusal.CALLER
    assert _refused(_caller(forwarded=True), place, only) is Refusal.CALLER
    assert _refused(_caller(host="192.168.1.5"), place, only) is Refusal.HOST


def test_the_statement_lets_nobody_in_who_would_be_refused() -> None:
    for caller in (_caller(LAN), _caller(forwarded=True), _caller(host="x.example")):
        for access in NetworkAccess:
            assert _refused(caller, STATED, access) == _refused(caller, UNSTATED, access)


def test_only_this_computer_wins_over_the_old_switch() -> None:
    caller = _caller(host="x.example")
    refused = _refused(caller, BARE, NetworkAccess.THIS_COMPUTER, allow_external_access=True)
    assert refused is Refusal.HOST


@pytest.mark.parametrize("host", ["192.168.1.5:8080", "[fd00::5]:80", "localhost", "NAS.lan"])
def test_the_home_network_gets_in_by_address_or_listed_name(host: str) -> None:
    hosts = [*DEFAULT_HOSTS, "nas.lan"]
    caller = _caller(LAN, host)
    assert _refused(caller, BARE, NetworkAccess.HOME_NETWORK, allowed_hosts=hosts) is None


@pytest.mark.parametrize("host", ["rebound.example", "192.168.1.5.evil.example", ""])
def test_the_home_network_stays_closed_to_rebinding(host: str) -> None:
    assert _refused(_caller(LAN, host), BARE, NetworkAccess.HOME_NETWORK) is Refusal.HOST


def test_an_installation_from_before_the_question_keeps_its_rule() -> None:
    before = NetworkAccess.UNANSWERED
    assert _refused(_caller(LAN), BARE, before) is None
    assert _refused(_caller(LAN, "192.168.1.5"), BARE, before) is Refusal.HOST
    assert _refused(_caller(LAN, "192.168.1.5"), BARE, before, allow_external_access=True) is None


@pytest.mark.parametrize(
    ("access", "account", "address"),
    [
        (NetworkAccess.THIS_COMPUTER, True, LOOPBACK_BIND),
        (NetworkAccess.HOME_NETWORK, True, ALL_ADDRESSES),
        (NetworkAccess.UNANSWERED, False, LOOPBACK_BIND),
        (NetworkAccess.UNANSWERED, True, ALL_ADDRESSES),
    ],
)
def test_the_address_to_listen_on(access: NetworkAccess, account: bool, address: str) -> None:
    assert bind_address(access, account_exists=account) == address


def test_a_name_joins_the_list_once_and_an_address_does_not() -> None:
    assert hosts_with(["localhost"], "nas.lan:8080") == ["localhost", "nas.lan"]
    assert hosts_with(["NAS.lan"], "nas.lan") == ["NAS.lan"]
    assert hosts_with(["localhost"], "192.168.1.5") == ["localhost"]


# --- the system's own files ------------------------------------------------------------------


def test_the_containers_addresses_are_read_from_the_system() -> None:
    fib = (
        "Local:\n  +-- 0.0.0.0/0 3 0 5\n     |-- 10.89.0.0\n        /24 link UNICAST\n"
        "     |-- 10.89.0.2\n        /32 host LOCAL\n     |-- 10.89.0.255\n"
        "        /32 link BROADCAST\n"
    )
    assert network_access._own_addresses(fib) == {OWN}
    route = "Iface\tDestination\tGateway\nwlan\t00000000\t0100590A\neth0\t0000590A\t00000000\n"
    assert network_access._gateways(route) == {"10.89.0.1"}
    hosts = "127.0.0.1 localhost\n192.168.65.254 host.docker.internal # engine\n10.0.0.9 other\n"
    assert network_access._aliases(hosts) == {"192.168.65.254"}
