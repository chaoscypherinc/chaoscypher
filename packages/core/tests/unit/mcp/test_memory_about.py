# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``remember``'s ``about`` names: kept on the memory's row, so every link reads them.

The names are offered first to the extraction as known entities. They reached only the link
``remember`` starts, so a memory linked later (a relink after a failure, or one stored for a
nightly link) lost them; the row keeps them now (migration 0029, spec 2026-12-15 § 12.3).
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from sqlmodel import Session

from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_core.exceptions import LLMError
from chaoscypher_core.mcp.memory_link import LinkOutcome, link_db, link_memory
from chaoscypher_core.mcp.memory_relink import relink_pending
from chaoscypher_core.models import MEMORY_SOURCE_TYPE, MemoryLinkState
from tests.unit.mcp.memory_world import WORLD_SCRIPT, build_world, call, memory_sources


if TYPE_CHECKING:
    from tests.fakes.scripted_llm import Script


ANNA = "Anna Pavlovna moved to Paris."
BEES = "She keeps bees."
SCRIPT: dict[str, Script] = {
    ANNA: WORLD_SCRIPT[ANNA],
    BEES: ("E|Anna Pavlovna|Person|Anna|0.9|S1|A hostess\n", ""),
}


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    w = build_world(tmp_path, monkeypatch, script=SCRIPT)
    await call(w.server, "remember", {"text": ANNA, "by": "alice"})  # the Anna node
    w.llm.prompts.clear()
    yield w
    w.engine.close()


def _about(world: SimpleNamespace, source_id: str) -> list[str] | None:
    with Session(link_db(world.engine)) as session:
        row = session.get(SourceRow, source_id)
    assert row is not None
    return row.memory_about


async def test_the_names_are_kept_on_the_row_and_reach_the_prompt(world: SimpleNamespace) -> None:
    await call(world.server, "remember", {"text": BEES, "about": "Anna Pavlovna, "})
    [row] = [r for r in memory_sources(world.storage) if r["id"] != _first_id(world)]
    assert _about(world, row["id"]) == ["Anna Pavlovna"]
    assert _offered(world) == [True]


async def test_no_names_keep_null(world: SimpleNamespace) -> None:
    await call(world.server, "remember", {"text": BEES})
    [row] = [r for r in memory_sources(world.storage) if r["id"] != _first_id(world)]
    assert _about(world, row["id"]) is None
    assert _offered(world) == [False]


async def test_a_relink_after_a_failure_offers_the_same_names(world: SimpleNamespace) -> None:
    world.llm.raise_on[BEES] = LLMError("the model is not answering")
    await call(world.server, "remember", {"text": BEES, "about": "Anna Pavlovna"})
    world.llm.raise_on.clear()
    world.llm.prompts.clear()
    report = await relink_pending(world.engine, honour_backoff=False)
    assert report.linked == 1
    assert _offered(world) == [True]


async def test_a_link_reads_the_names_from_the_row(world: SimpleNamespace) -> None:
    result = await world.engine.process_document(
        BEES,
        filename="memory-pending.txt",
        forced_domain="generic",
        source_type=MEMORY_SOURCE_TYPE,
        source_fields={
            "memory_by": "alice",
            "valid_from": "2026-12-01",
            "full_text": BEES,
            "memory_link_state": MemoryLinkState.PENDING.value,
            "memory_about": ["Anna Pavlovna"],
        },
        extract=False,
    )
    assert await link_memory(world.engine, result.source_id) is LinkOutcome.LINKED
    assert _offered(world) == [True]


def _offered(world: SimpleNamespace) -> list[bool]:
    """Per entity-pass prompt, whether it offers Anna (the relationship pass lists what was found)."""
    return ["Anna Pavlovna" in p for p in world.llm.prompts if p.startswith("Extract entities")]


def _first_id(world: SimpleNamespace) -> str:
    """The fixture's own memory (the oldest one stored)."""
    rows = memory_sources(world.storage)
    return str(min(rows, key=lambda r: str(r.get("created_at")))["id"])
