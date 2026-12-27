# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Cortex serves without the libraries only some requests use."""

from __future__ import annotations

from typing import TYPE_CHECKING

from chaoscypher_core.testing.entry_points import HEAVY_LIBRARIES, loaded_after


if TYPE_CHECKING:
    from pathlib import Path


START = """
from fastapi.testclient import TestClient
from chaoscypher_cortex.main import app

with TestClient(app) as client:
    print("health", client.get("/health").status_code)
"""


def test_cortex_starts_without_a_heavy_library(tmp_path: Path) -> None:
    loaded, output = loaded_after(START, HEAVY_LIBRARIES, home=tmp_path)
    assert loaded == []
    assert "health 200" in output
