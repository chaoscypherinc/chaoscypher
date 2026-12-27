# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A move and a job change, remembered as facts, close the old edge through the real commit.

"Where do I live now" and "where do I work" read the open fact: the fact extractor's
``lives_in`` and ``employee_of`` edges go through the commit's supersession step like any
memory's, since both labels are in the built-in single-valued set. A label a pack's
``relation_vocabulary`` declares ``single_valued`` closes the same way; any other label
(the shipped ``works_as``, which declares nothing) keeps every value open.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest

from chaoscypher_core.services.graph.memory.supersession import MEMORY_SINGLE_VALUED
from tests.unit.mcp.memory_facts_world import (
    PACK,
    FactLLM,
    cleanup,
    facts,
    facts_world,
    install_pack,
)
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


@pytest.mark.parametrize("declared", [True, False])
async def test_a_pack_declares_its_own_single_valued_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    """The pack's flag closes the earlier fact, and forgetting the later memory reopens it."""
    entry = {"labels": ["believes"], "words": ["believe"], "single_valued": declared}
    llm = FactLLM(
        extract={
            "I believe in luck.": "F|user|believes|luck|1",
            "I believe in work.": "F|user|believes|work|1",
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    install_pack(tmp_path, PACK | {"relation_vocabulary": {"belief": entry}})
    try:
        for text, day in (
            ("I believe in luck.", "2026-03-01"),
            ("I believe in work.", "2026-10-01"),
        ):
            receipt = await call(
                world.server,
                "remember",
                {"text": f"User: {text}", "by": "alice", "valid_from": day},
            )
        assert facts(world) == [
            ("alice", "believes", "luck", not declared),
            ("alice", "believes", "work", True),
        ]
        handle = receipt.split("(memory ")[1].split(")")[0]
        await call(world.server, "forget", {"handle": handle, "confirm": True})
        assert facts(world) == [("alice", "believes", "luck", True)]
    finally:
        world.engine.close()
