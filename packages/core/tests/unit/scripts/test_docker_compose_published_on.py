# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Where a compose file publishes the port and what it tells the app about it are one fact.

A loopback address in ``CHAOSCYPHER_PUBLISHED_ON`` spares the setup code. Said beside a port
that is open to the network, it would let the first device there create the account.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from chaoscypher_core.utils.network_access import PublishedOn, published_on


_ROOT = Path(__file__).resolve().parents[5]
_STATEMENT = "CHAOSCYPHER_PUBLISHED_ON="
_FILES = [
    path
    for path in _ROOT.glob("packages/docker/**/*.yml")
    if _STATEMENT in path.read_text(encoding="utf-8")
]


def test_the_scan_finds_the_files() -> None:
    assert {path.name for path in _FILES} >= {
        "docker-compose.yml",
        "docker-compose.dev.yml",
        "docker-compose.prod.yml",
    }


@pytest.mark.parametrize("path", _FILES, ids=lambda path: str(path.relative_to(_ROOT)))
def test_the_statement_is_the_address_of_every_published_port(path: Path) -> None:
    services = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]
    stated = {
        str(line).removeprefix(_STATEMENT)
        for service in services.values()
        for line in service.get("environment") or []
        if str(line).startswith(_STATEMENT)
    }
    assert len(stated) == 1
    address = stated.pop()
    ports = [str(port) for service in services.values() for port in service.get("ports") or []]
    assert ports
    assert all(port.startswith(f"{address}:") for port in ports), (address, ports)


def test_compose_is_open_without_an_env_file_and_the_example_is_not() -> None:
    """An update must cut nobody off; a new installation copies the example."""
    compose = (_ROOT / "packages/docker/docker-compose.yml").read_text(encoding="utf-8")
    assert f"{_STATEMENT}${{CHAOSCYPHER_BIND:-0.0.0.0}}" in compose
    example = (_ROOT / "packages/docker/.env.example").read_text(encoding="utf-8")
    value = re.search(r"^CHAOSCYPHER_BIND=(\S+)$", example, re.M)
    assert value is not None
    assert published_on(value[1]) is PublishedOn.THIS_COMPUTER
