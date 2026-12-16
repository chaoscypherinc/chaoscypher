# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A move and a job change, remembered as facts, close the old edge through the real commit.

"Where do I live now" and "where do I work" read the open fact: the fact extractor's
``lives_in`` and ``employee_of`` edges go through the commit's supersession step like any
memory's, since both labels are in the built-in single-valued set. A pack's own
``single_valued`` flag is not read yet (``internal/TODO.md``), so a pack label outside that
set (``works_as``) keeps every value open.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest

from chaoscypher_core.services.graph.memory.supersession import MEMORY_SINGLE_VALUED
from tests.unit.mcp.memory_facts_world import FactLLM, cleanup, facts, facts_world
from tests.unit.mcp.memory_world import call


@pytest.fixture(autouse=True)
def _registry() -> Generator[None]:
    yield
    cleanup()


LLM = FactLLM(
    extract={
        "I live in Porto.": "F|user|lives_in|Porto|1",
        "I moved to Lisbon.": "F|user|lives_in|Lisbon|1",
        "I work at Acme.": "F|user|employee_of|Acme|1",
        "I started at Globex.": "F|user|employee_of|Globex|1",
    }
)


def test_the_built_in_set_holds_the_move_and_the_job_labels() -> None:
    assert {"lives_in", "employee_of", "located_in"} <= MEMORY_SINGLE_VALUED


@pytest.mark.parametrize(
    ("first", "second", "label", "old", "new"),
    [
        ("User: I live in Porto.", "User: I moved to Lisbon.", "lives_in", "Porto", "Lisbon"),
        ("User: I work at Acme.", "User: I started at Globex.", "employee_of", "Acme", "Globex"),
    ],
    ids=["a move", "a job change"],
)
async def test_a_later_fact_closes_the_earlier_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
    second: str,
    label: str,
    old: str,
    new: str,
) -> None:
    world = facts_world(tmp_path, monkeypatch, FactLLM(extract=dict(LLM.extract)))
    try:
        await call(
            world.server, "remember", {"text": first, "by": "alice", "valid_from": "2026-03-01"}
        )
        text = await call(
            world.server, "remember", {"text": second, "by": "alice", "valid_from": "2026-10-01"}
        )
        assert facts(world) == sorted([("alice", label, old, False), ("alice", label, new, True)])
        assert f"Changed: alice {label} {old} [alice 2026-03-01] -> {new}" in text
    finally:
        world.engine.close()
