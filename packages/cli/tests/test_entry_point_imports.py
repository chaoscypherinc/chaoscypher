# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The CLI starts without the libraries its command does not use."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from chaoscypher_core.testing.entry_points import HEAVY_LIBRARIES, loaded_after


if TYPE_CHECKING:
    from pathlib import Path


def _chaoscypher(*args: str) -> str:
    """Code that runs ``chaoscypher ARGS`` as the console script does."""
    return (
        f"sys.argv = {['chaoscypher', *args]!r}\nfrom chaoscypher_cli.__main__ import main\nmain()"
    )


def test_help_loads_neither_the_libraries_nor_the_database(tmp_path: Path) -> None:
    listed = (*HEAVY_LIBRARIES, "alembic", "mcp", "numpy", "sqlalchemy")
    loaded, output = loaded_after(_chaoscypher("--help"), listed, home=tmp_path)
    assert loaded == []
    assert "Usage: chaoscypher" in output


def test_a_plain_command_loads_no_heavy_library(tmp_path: Path) -> None:
    listed = (*HEAVY_LIBRARIES, "fastapi", "mcp")
    loaded, output = loaded_after(
        _chaoscypher("source", "list", "--format", "json"), listed, home=tmp_path
    )
    assert loaded == []
    assert "[]" in output


def test_the_mcp_server_answers_without_a_heavy_library(tmp_path: Path) -> None:
    hello = {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    }
    said = [
        {"id": 1, "method": "initialize", "params": hello},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list", "params": {}},
    ]
    lines = "".join(json.dumps({"jsonrpc": "2.0", **message}) + "\n" for message in said)
    loaded, output = loaded_after(
        _chaoscypher("mcp"), (*HEAVY_LIBRARIES, "fastapi"), home=tmp_path, stdin=lines
    )
    assert loaded == []
    answers = {answer.get("id"): answer for answer in map(json.loads, output.splitlines())}
    assert answers[1]["result"]["serverInfo"]


def test_langchain_deprecations_stay_off_the_terminal_whenever_it_loads(tmp_path: Path) -> None:
    code = """
import warnings
import chaoscypher_cli.__main__
sys.stderr = sys.stdout
from langchain_core._api.deprecation import LangChainDeprecationWarning
warnings.warn("for developers", LangChainDeprecationWarning)
warnings.warn("for everyone", UserWarning)
"""
    _, output = loaded_after(code, (), home=tmp_path)
    assert "for developers" not in output
    assert "for everyone" in output
