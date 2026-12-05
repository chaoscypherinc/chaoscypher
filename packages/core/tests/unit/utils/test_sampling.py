# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Quick-depth sampling reads the whole document, at every site that samples.

The four quick-depth sites (chunk storage, ``get_hierarchical_groups``, the
pipeline's ``apply_depth_strategy`` and the MCP planner) each copied a
``total // count`` step with a head slice, which read only the first half of
a document holding between ``count`` and ``2 * count`` groups. They now share
``evenly_spaced_indices``; these tests drive every real caller.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from chaoscypher_core.mcp.extraction import ExtractionOrchestrator
from chaoscypher_core.services.sources.engine.extraction.orchestration import (
    apply_depth_strategy,
)
from chaoscypher_core.settings import EngineSettings
from chaoscypher_core.utils.chunk import ChunkingService
from chaoscypher_core.utils.sampling import evenly_spaced_indices


@pytest.mark.parametrize(
    ("total", "count", "expected"),
    [
        (9, 5, [0, 2, 4, 6, 8]),
        (14, 5, [0, 3, 7, 10, 13]),
        (12, 5, [0, 3, 6, 8, 11]),
        (3, 5, [0, 1, 2]),
        (7, 1, [0]),
        (0, 5, []),
        (4, 0, []),
    ],
)
def test_evenly_spaced_indices(total: int, count: int, expected: list[int]) -> None:
    assert evenly_spaced_indices(total, count) == expected


@pytest.mark.parametrize("total", range(2, 60))
@pytest.mark.parametrize("count", [2, 3, 5, 8])
def test_sample_is_distinct_and_spans_first_to_last(total: int, count: int) -> None:
    got = evenly_spaced_indices(total, count)
    assert got == sorted(set(got))
    assert len(got) == min(count, total)
    assert got[0] == 0
    assert got[-1] == total - 1


def _groups(n: int) -> list[dict[str, object]]:
    return [{"group_index": i, "small_chunk_ids": [str(i)]} for i in range(n)]


def test_every_quick_depth_site_reads_the_last_group() -> None:
    """Nine groups, sample five: each site picks 0, 2, 4, 6, 8 (was 0-4)."""
    expected = [0, 2, 4, 6, 8]
    groups = _groups(9)

    picked = apply_depth_strategy(groups, "quick", quick_sample_size=5)
    assert [g["group_index"] for g in picked] == expected

    service = ChunkingService(settings=EngineSettings())
    assert service.quick_mode_max_groups == 5
    chunks = [{"id": str(i), "chunk_index": i, "content": f"c{i}"} for i in range(9)]
    # ``_filter_by_depth`` re-numbers what it keeps, so read the chunk ids.
    _, stored_chunks, skipped = service._filter_by_depth(chunks, _groups(9), "quick")
    assert [c["id"] for c in stored_chunks] == [str(i) for i in expected]
    assert skipped == 4

    repo = MagicMock()
    repo.get_hierarchical_groups.return_value = _groups(9)
    service.repository = repo
    picked = service.get_hierarchical_groups("src-1", "quick")
    assert [g["group_index"] for g in picked] == expected

    engine = MagicMock()
    engine.settings.analysis.quick_sample_size = 5
    orchestrator = ExtractionOrchestrator(engine=engine)
    assert orchestrator._sample_quick_indices({10 + i for i in range(9)}) == {
        10 + i for i in expected
    }
