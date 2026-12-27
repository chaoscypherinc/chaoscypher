# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Shared fixtures and helpers for MCP extraction unit tests."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from chaoscypher_core.services.llm.configured import SETUP_ENV_VAR
from chaoscypher_core.testing.database_copy import (  # noqa: F401 — autouse: a new database is copied
    migrated_database,
    new_databases_copied,
)
from chaoscypher_core.testing.fake_web import fake_site  # noqa: F401 — the site tools' fake web
from tests.unit.mcp.memory_processes import servers  # noqa: F401 — the memory server processes


if TYPE_CHECKING:
    from chaoscypher_core.mcp.extraction import ExtractionOrchestrator


@pytest.fixture(autouse=True)
def model_set_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Setup has been done: with it not done, no memory is ever linked."""
    monkeypatch.setenv(SETUP_ENV_VAR, "ollama")


def install_chunk_indices_shortcut(orchestrator: ExtractionOrchestrator) -> None:
    """Patch ``_get_expected_indices`` to honor an in-source-dict cache.

    Tests inject ``_test_expected_chunk_indices: [0, 1, ...]`` into mock
    source dicts as a fixture shortcut: it spares the test from mocking
    the entire ``_build_source_groups`` chain (storage adapter, domain
    content filters, token-budget grouping).

    The key is deliberately NOT the pre-0030 column name
    (``extraction_chunk_indices``): migration 0030 dropped that column, a
    real ``source`` returned by storage never carries it, and CC049 bans
    any remaining reference to it. The underscore prefix marks this as a
    test-harness-only key with no storage counterpart. The production
    code path always re-derives via ``_get_group_indices``; this helper
    installs the shortcut *only on the test instance* so tests stay
    readable without polluting production.

    Call once per orchestrator instance, after construction.
    """
    original = orchestrator._get_expected_indices

    def _shortcut(source: dict[str, Any]) -> set[int]:
        cached = source.get("_test_expected_chunk_indices")
        if cached is not None:
            return set(cached)
        return original(source)

    # Bound-method replacement — assigning to the instance attribute
    # shadows the class method without mutating the class.
    orchestrator._get_expected_indices = _shortcut  # type: ignore[method-assign]
