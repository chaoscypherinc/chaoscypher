# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Which server an OpenAI-style address names."""

from __future__ import annotations

import pytest

from chaoscypher_core.utils.openai_server import is_openai_itself, same_server, server_name


@pytest.mark.parametrize(
    ("address", "name", "openai"),
    [
        (None, "api.openai.com", True),
        ("", "api.openai.com", True),
        ("https://api.openai.com/v1/", "api.openai.com", True),
        ("https://API.OpenAI.com:443", "api.openai.com", True),
        ("https://api.openai.com.example.com/v1", "api.openai.com.example.com", False),
        ("https://user@example.com/api.openai.com", "example.com", False),
        ("http://127.0.0.1:8000/v1", "127.0.0.1:8000", False),
        ("http://[::1]:8000/v1", "[::1]:8000", False),
        ("http://localhost:port/v1", "http://localhost:port/v1", False),
    ],
)
def test_the_server_an_address_names(address: str | None, name: str, openai: bool) -> None:
    assert server_name(address) == name
    assert is_openai_itself(address) is openai


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("https://API.openai.com:443/v1", "https://api.openai.com", True),
        ("http://127.0.0.1:8000/v1", "http://127.0.0.1:8000", True),
        ("http://127.0.0.1:8000/v1", "http://127.0.0.1:9000/v1", False),
        ("http://example.com/v1", "https://example.com/v1", False),
    ],
)
def test_two_addresses_are_one_server_whatever_the_path(one: str, other: str, same: bool) -> None:
    assert same_server(one, other) is same
