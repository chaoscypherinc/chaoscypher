# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Relationships and answer lines dropped after extraction are counted, never lost in silence.

Three sites dropped without a count: the self-loop a merge makes of an edge
between two names of one entity, an edge whose endpoint has no node at the
commit, and the lines after a loop of invalid indices.
"""

from __future__ import annotations

import pytest

from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_core.services.quality.counters import CounterTally, QualityCounter
from chaoscypher_core.services.quality.finalization import finalization_counts
from chaoscypher_core.services.sources.engine.deduplication.service import (
    EntityProcessor,
)
from chaoscypher_core.services.sources.engine.extraction.extractor import run_deduplication
from chaoscypher_core.services.sources.engine.extraction.utils.filtering_log import FilteringLog
from chaoscypher_core.services.sources.engine.extraction.utils.line_parser import (
    parse_extraction_output,
)
from chaoscypher_core.settings import EngineSettings
from tests.unit.services.sources.commit_wiring import commit_service_on
from tests.unit.services.sources.engine.commit.test_commit_counter_accuracy import (
    _seed_extracted_source,
)


@pytest.mark.asyncio
async def test_an_edge_a_merge_turns_into_a_self_loop_is_logged_and_counted() -> None:
    entities = [
        {"name": "Orsolya Darnell", "type": "Person", "description": "A captain"},
        {"name": "Orsolya Darnell", "type": "Person", "description": "The captain"},
        {"name": "Oswin Kell", "type": "Person", "description": "A margrave"},
    ]
    relationships = [
        {"source": 0, "target": 1, "type": "alias_of", "justification": "She is the captain."},
        {"source": 1, "target": 2, "type": "knows", "justification": "They met."},
    ]
    _, kept, _, log = await run_deduplication(
        entities=entities,
        relationships=relationships,
        detected_domain=None,
        settings=EngineSettings(),
        embedding_service=None,
    )
    assert [(r["source"], r["target"]) for r in kept] == [(0, 1)]
    (stage,) = [s for s in log["stages"] if s["stage"] == "relationship_remap"]
    assert (stage["input_count"], stage["removed_count"]) == (2, 1)
    (item,) = stage["items"]
    assert item["name"] == "Orsolya Darnell -> Orsolya Darnell"
    assert item["details"] == {"justification": "She is the captain."}
    assert item["reason"] == "Self-loop: both endpoints are one entity after the merge"
    assert finalization_counts(log["stages"])[QualityCounter.RELATIONSHIPS_DROPPED_INVALID] == 1


def test_only_a_merge_is_named_as_the_cause_of_a_self_loop() -> None:
    entities = [{"name": "Orsolya Darnell", "type": "Person"}]
    log = FilteringLog()
    kept = EntityProcessor.remap_relationship_indices(
        [{"source": 0, "target": 0, "type": "knows"}, {"source": 0, "target": 1, "type": "knows"}],
        {0: 0, 1: 0},
        entities=[*entities, {"name": "The captain", "type": "Person"}],
        filtering_log=log,
    )
    assert kept == []
    assert [i["reason"] for i in log.to_dict()["stages"][0]["items"]] == [
        "Self-loop: both endpoints are one entity",
        "Self-loop: both endpoints are one entity after the merge",
    ]


def test_the_lines_after_a_run_of_invalid_indices_are_read() -> None:
    """Three wrong entity numbers in a row ended the reading until 2026-12-24."""
    output = (
        "E|Orsolya Darnell|Person||0.9|S1|A captain\n"
        "R|0|7|knows|0.9|S1|a\n"
        "R|0|8|knows|0.9|S1|b\n"
        "\n"
        "some words of its own\n"
        "- R|0|9|knows|0.9|S1|c\n"
        "E|Oswin Kell|Person||0.9|S1|A margrave\n"
    )
    stats: dict[str, int] = {}
    entities, relationships, _ = parse_extraction_output(output, stats=stats)
    assert [e["name"] for e in entities] == ["Orsolya Darnell", "Oswin Kell"]
    assert relationships == []
    assert stats["dropped_lines"] == 3  # the lines with a wrong number, and no other


@pytest.mark.asyncio
async def test_a_relationship_without_a_node_is_counted_at_the_commit(
    adapter_with_default_templates,
) -> None:
    adapter = adapter_with_default_templates
    _seed_extracted_source(adapter, "src_unresolved")
    await commit_service_on(adapter).commit(
        file_id="src_unresolved",
        commit_data={
            "entities": [
                {"name": "Alpha", "type": "Person", "properties": {}},
                {"name": "Beta", "type": "Person", "properties": {}},
            ],
            "relationships": [
                {"source": 0, "target": 1, "type": "serves"},
                {"source": 0, "target": 9, "type": "serves"},
            ],
            "create_templates": False,
            "suggested_templates": [],
            "suggested_edge_templates": [],
        },
        file_info={"id": "src_unresolved", "database_name": adapter.database_name},
    )
    adapter.session.expire_all()
    row = adapter.session.get(SourceRow, "src_unresolved")
    assert row.commit_edges_created == 1
    assert row.relationships_dropped_invalid == 1


def test_a_tally_adds_up_per_counter_and_writes_nowhere() -> None:
    tally = CounterTally()
    for n in (1, 2):
        tally.increment_source_counter(
            source_id="s", database_name="d", column="parser_lines_dropped", n=n
        )
    assert tally.counts == {QualityCounter.PARSER_LINES_DROPPED: 3}
