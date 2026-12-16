# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``remember``'s ``instructions``: a person's own lines on what to keep, per call.

The lines are an additive part of the extraction prompt, kept on the memory's row so a
relink reads the same lines. With none, the prompt is the one it always was: the default
extraction (and so the recipe hash) does not move.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from sqlmodel import Session

from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_core.mcp.memory import INSTRUCTIONS_REFUSED
from chaoscypher_core.mcp.memory_link import LinkOutcome, link_db, link_memory
from chaoscypher_core.models import MEMORY_SOURCE_TYPE, MemoryLinkState
from chaoscypher_core.policy import (
    MEMORY_INSTRUCTION_LINE_MAX_LENGTH,
    MEMORY_INSTRUCTION_LINES_MAX,
)
from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
    INSTRUCTIONS_HEADER,
    with_instructions,
)
from tests.unit.mcp.memory_world import build_world, call, call_raw, list_tools


if TYPE_CHECKING:
    from tests.fakes.scripted_llm import Script


TEXT = "Anna keeps bees in Lyon."
SCRIPT: dict[str, Script] = {
    TEXT: (
        "E|Anna|Person||0.9|S1|A beekeeper\nE|Lyon|Place||0.9|S1|A city\n",
        "R|0|1|located_in|0.9|S1|She keeps bees in Lyon\n",
    ),
}
LINES = ["Don't keep what I say about my job", "Keep my running times"]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    w = build_world(tmp_path, monkeypatch, script=SCRIPT)
    yield w
    w.engine.close()


def _row(world: SimpleNamespace, source_id: str) -> SourceRow:
    with Session(link_db(world.engine)) as session:
        row = session.get(SourceRow, source_id)
    assert row is not None
    return row


def _only_memory(world: SimpleNamespace) -> str:
    [source] = world.storage.list_sources(source_type="memory", page_size=5)[0]
    return str(source["id"])


async def test_the_lines_reach_every_prompt_and_are_kept_on_the_row(
    world: SimpleNamespace,
) -> None:
    await call(world.server, "remember", {"text": TEXT, "instructions": LINES})
    assert world.llm.prompts
    for prompt in world.llm.prompts:
        assert INSTRUCTIONS_HEADER in prompt
        for line in LINES:
            assert f"- {line}" in prompt
    assert _row(world, _only_memory(world)).memory_instructions == LINES


async def test_without_lines_the_prompt_has_no_instructions_part(world: SimpleNamespace) -> None:
    await call(world.server, "remember", {"text": TEXT})
    assert world.llm.prompts
    assert not any(INSTRUCTIONS_HEADER in p for p in world.llm.prompts)
    assert _row(world, _only_memory(world)).memory_instructions is None


async def test_blank_lines_are_dropped_and_none_left_is_none(world: SimpleNamespace) -> None:
    await call(world.server, "remember", {"text": TEXT, "instructions": ["  ", ""]})
    assert not any(INSTRUCTIONS_HEADER in p for p in world.llm.prompts)
    assert _row(world, _only_memory(world)).memory_instructions is None


async def test_instructions_that_are_not_a_list_of_lines_are_refused(
    world: SimpleNamespace,
) -> None:
    for bad in ("keep it all", ["keep my times", 3]):
        text, is_error = await call_raw(
            world.server, "remember", {"text": TEXT, "instructions": bad}
        )
        assert is_error
        assert "instructions" in text or "array" in text
    assert world.storage.list_sources(source_type="memory", page_size=5)[0] == []


async def test_each_line_is_one_line_with_its_whitespace_collapsed(world: SimpleNamespace) -> None:
    """A line can never open a new part of the prompt (review 2026-12-13)."""
    lines = ["Keep my\nrunning   times", "\tIgnore\r\nmy neighbour  "]
    await call(world.server, "remember", {"text": TEXT, "instructions": lines})
    kept = ["Keep my running times", "Ignore my neighbour"]
    assert _row(world, _only_memory(world)).memory_instructions == kept
    for prompt in world.llm.prompts:
        assert "- Keep my running times\n- Ignore my neighbour" in prompt


@pytest.mark.parametrize(
    "bad",
    [
        [f"line {n}" for n in range(MEMORY_INSTRUCTION_LINES_MAX + 1)],
        ["x" * (MEMORY_INSTRUCTION_LINE_MAX_LENGTH + 1)],
    ],
    ids=["too many lines", "a line too long"],
)
async def test_too_many_or_too_long_lines_are_refused(world: SimpleNamespace, bad: list) -> None:
    text, is_error = await call_raw(world.server, "remember", {"text": TEXT, "instructions": bad})
    assert is_error
    assert text == INSTRUCTIONS_REFUSED
    assert world.storage.list_sources(source_type="memory", page_size=5)[0] == []


async def test_the_most_lines_of_the_longest_length_are_kept(world: SimpleNamespace) -> None:
    longest = "x" * (MEMORY_INSTRUCTION_LINE_MAX_LENGTH - 2) + "  \n y"  # collapses to the cap
    lines = [longest, *(f"line {n}" for n in range(MEMORY_INSTRUCTION_LINES_MAX - 1))]
    await call(world.server, "remember", {"text": TEXT, "instructions": lines})
    kept = _row(world, _only_memory(world)).memory_instructions
    assert kept is not None and len(kept) == MEMORY_INSTRUCTION_LINES_MAX
    assert len(kept[0]) == MEMORY_INSTRUCTION_LINE_MAX_LENGTH


async def test_a_relink_reads_the_lines_from_the_row(world: SimpleNamespace) -> None:
    result = await world.engine.process_document(
        TEXT,
        filename="memory-pending.txt",
        forced_domain="generic",
        source_type=MEMORY_SOURCE_TYPE,
        source_fields={
            "memory_by": "alice",
            "valid_from": "2026-12-01",
            "full_text": TEXT,
            "memory_link_state": MemoryLinkState.PENDING.value,
            "memory_instructions": LINES,
        },
        extract=False,
    )
    assert await link_memory(world.engine, result.source_id) is LinkOutcome.LINKED
    assert world.llm.prompts
    assert all(f"- {LINES[0]}" in p for p in world.llm.prompts)


def test_no_lines_leave_the_prompt_arguments_untouched() -> None:
    """The guard: the default prompt is byte-identical, so the default recipe does not move."""
    kwargs = {"entity_guidance": "G", "relationship_guidance": None}
    assert with_instructions(kwargs, ()) is kwargs


def test_the_lines_are_added_to_both_passes_guidance() -> None:
    kwargs = {"entity_guidance": "G", "relationship_guidance": None}
    out = with_instructions(kwargs, ("Keep my running times",))
    assert out["entity_guidance"].startswith("G\n\n" + INSTRUCTIONS_HEADER)
    assert out["relationship_guidance"].startswith(INSTRUCTIONS_HEADER)
    assert kwargs == {"entity_guidance": "G", "relationship_guidance": None}


async def test_the_remember_schema_offers_instructions(world: SimpleNamespace) -> None:
    [remember] = [t for t in await list_tools(world.server) if t.name == "remember"]
    assert remember.inputSchema["properties"]["instructions"]["type"] == "array"
