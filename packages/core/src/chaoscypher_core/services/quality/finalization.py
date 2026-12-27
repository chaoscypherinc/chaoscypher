# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The counters a source's finalize writes, whichever path ran it.

The queue's finalizer and the shared ``ExtractionService`` finalize (the CLI and
MCP extraction) run the same filters, so both count them here, read straight from
the filtering log the UI's "Filtering" tab shows.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from chaoscypher_core.services.quality import counters
from chaoscypher_core.services.quality.counters import QualityCounter


if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


def finalization_counts(
    stages: Sequence[Mapping[str, Any]], *, structural_filtered: int = 0
) -> dict[QualityCounter, int]:
    """What each finalize counter counts, over a filtering log's ``stages``.

    A stage's ``removed_count`` is a carry field where the stage's name says so: the
    direction corrections and the type check's rescues remove nothing. Neither do the
    type check (since 2026-10-08) and the caps (since 2026-10-07): their counters count
    the edges kept flagged.

    Args:
        stages: The merged log's stages: deduplication, then the cross-chunk filters.
        structural_filtered: Entities the structural filter removed (it logs no stage).

    Returns:
        A count per counter, zeros included.
    """
    from chaoscypher_core.services.sources.engine.deduplication.service import REMAP_STAGE
    from chaoscypher_core.services.sources.engine.extraction.utils.entity_cleaner import (
        TYPE_MISMATCH_STAGE_COUNT,
        UNMATCHED_LABEL_STAGE_COUNT,
        capped_relationships,
        type_constraint_flags,
    )

    def _removed(*names: str) -> int:
        """The ``removed_count`` of the stages named ``names``, summed."""
        return sum(int(s.get("removed_count", 0) or 0) for s in stages if s.get("stage") in names)

    flags = type_constraint_flags(stages)
    return {
        QualityCounter.DEDUP_ENTITIES_MERGED: _removed(
            "exact_entity_dedup", "semantic_entity_dedup"
        ),
        # Malformed indices, repeats and the self-loops a merge makes; the type check has
        # counters of its own.
        QualityCounter.RELATIONSHIPS_DROPPED_INVALID: _removed(
            "relationship_index_validation", "relationship_dedup", REMAP_STAGE
        ),
        QualityCounter.RELATIONSHIPS_DROPPED_TYPE_UNMATCHED: sum(flags.values()),
        QualityCounter.RELATIONSHIPS_UNMATCHED_LABEL_KEPT: flags[UNMATCHED_LABEL_STAGE_COUNT],
        QualityCounter.RELATIONSHIPS_TYPE_MISMATCH_KEPT: flags[TYPE_MISMATCH_STAGE_COUNT],
        QualityCounter.RELATIONSHIPS_DROPPED_CAPPED: capped_relationships(stages),
        QualityCounter.RELATIONSHIPS_DIRECTION_CORRECTED: _removed(
            "relationship_direction_corrected"
        ),
        QualityCounter.RELATIONSHIPS_TYPE_FUZZY_MATCHED: _removed(
            "relationship_type_fuzzy_matched"
        ),
        QualityCounter.RELATIONSHIPS_TYPE_FELL_THROUGH: _removed("relationship_type_fell_through"),
        QualityCounter.STRUCTURAL_ENTITIES_FILTERED: structural_filtered,
    }


async def record_counts(
    counts: Mapping[QualityCounter, int], *, adapter: Any, source_id: str, database_name: str
) -> None:
    """Add ``counts`` to the source's counters; a zero writes nothing. Best effort."""
    for counter, n in counts.items():
        if n > 0:
            await counters.increment_quality_counter(
                adapter=adapter,
                source_id=source_id,
                database_name=database_name,
                counter=counter,
                n=n,
            )


__all__ = ["finalization_counts", "record_counts"]
