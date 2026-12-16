# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Regression: _ABORT_TRANSITIONS collapse preserves error_message for each status."""

from __future__ import annotations

import re
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("status_value", "expected_message"),
    [
        ("pending", "Processing aborted by user"),
        ("indexing", "Indexing aborted by user"),
        ("extracting", "Extraction aborted by user"),
        ("committing", "Commit aborted by user"),
    ],
)
def test_abort_transitions_message_per_status(status_value: str, expected_message: str) -> None:
    from chaoscypher_cortex.features.sources.service import _ABORT_TRANSITIONS

    msg = _ABORT_TRANSITIONS[status_value]
    assert msg == expected_message


def test_abort_transitions_type_is_str_or_none() -> None:
    """Type signature: dict[str, str | None] — no tuple wrapper."""
    from chaoscypher_cortex.features.sources.service import _ABORT_TRANSITIONS

    for key, value in _ABORT_TRANSITIONS.items():
        assert isinstance(key, str)
        assert value is None or isinstance(value, str)


def test_every_abortable_status_has_an_error_stage() -> None:
    """Abort reads both tables for one status: their keys are the same set."""
    from chaoscypher_cortex.features.sources.service import _ABORT_STAGE_MAP, _ABORT_TRANSITIONS

    assert set(_ABORT_STAGE_MAP) == set(_ABORT_TRANSITIONS)


INTERFACE_SOURCE_TYPES = (
    Path(__file__).resolve().parents[5] / "interface" / "src" / "types" / "source.ts"
)


def test_the_interface_offers_stop_on_the_statuses_abort_accepts() -> None:
    """One set in two languages: the interface's ``STOPPABLE_STATUSES`` is abort's.

    The Stop / Pause menu items were offered for ``mcp_extracting``, which
    abort refuses, so every click 400'd.
    """
    from chaoscypher_cortex.features.sources.service import _ABORT_TRANSITIONS

    source = INTERFACE_SOURCE_TYPES.read_text(encoding="utf-8")
    table = source[source.index("const STOPPABLE_STATUSES") :]
    table = table[: table.index("]);")]
    assert set(re.findall(r"'([a-z_]+)'", table)) == {str(s) for s in _ABORT_TRANSITIONS}
