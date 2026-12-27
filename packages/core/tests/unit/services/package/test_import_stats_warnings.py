# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A warning that repeats once per item is named 20 times, then counted."""

from __future__ import annotations

from chaoscypher_core.services.package.importer.models import MAX_NAMED_WARNINGS, ImportStats


def test_a_repeating_warning_is_capped_per_kind() -> None:
    stats = ImportStats()
    for index in range(MAX_NAMED_WARNINGS + 5):
        stats.warn_repeating("dangling edges skipped", f"edge {index}")
    stats.warn_repeating("references kept as property values", "reference 0")
    stats.close_repeating_warnings()

    named = [f"edge {index}" for index in range(MAX_NAMED_WARNINGS)]
    assert stats.warnings == [*named, "reference 0", "... and 5 more dangling edges skipped"]


def test_exactly_the_cap_adds_no_more_line() -> None:
    stats = ImportStats()
    for index in range(MAX_NAMED_WARNINGS):
        stats.warn_repeating("dangling edges skipped", f"edge {index}")
    stats.close_repeating_warnings()

    assert len(stats.warnings) == MAX_NAMED_WARNINGS
