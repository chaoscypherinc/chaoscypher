# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""What a memory answer may show: nothing of a switched-off memory, nothing of another scope."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.mcp.memory_world import build_world, call, memory_sources


LYON = "Pierre Bezukhov moved to Lyon."
PARIS = "Pierre Bezukhov moved to Paris."
ANNA = "Pierre Bezukhov befriended Anna."
BORIS = "Pierre Bezukhov befriended Boris."
KYIV = "Pierre Bezukhov moved to Kyiv."
SCRIPT = {
    KYIV: (
        "E|Pierre Bezukhov|Person|Pierre|0.9|S1|A count\nE|Kyiv|Location||0.9|S1|A city\n",
        "R|0|1|located_in|0.9|S1|Pierre Bezukhov moved to Kyiv\n",
    ),
    LYON: (
        "E|Pierre Bezukhov|Person|Pierre|0.9|S1|A count\nE|Lyon|Location||0.9|S1|A city\n",
        "R|0|1|located_in|0.9|S1|Pierre Bezukhov moved to Lyon\n",
    ),
    PARIS: (
        "E|Pierre Bezukhov|Person|Pierre|0.9|S1|A count\nE|Paris|Location||0.9|S1|A city\n",
        "R|0|1|located_in|0.9|S1|Pierre Bezukhov moved to Paris\n",
    ),
    ANNA: (
        "E|Pierre Bezukhov|Person|Pierre|0.9|S1|A count\nE|Anna|Person||0.9|S1|A hostess\n",
        "R|0|1|friend_of|0.9|S1|Pierre Bezukhov befriended Anna\n",
    ),
    BORIS: (
        "E|Pierre Bezukhov|Person|Pierre|0.9|S1|A count\nE|Boris|Person||0.9|S1|An officer\n",
        "R|0|1|friend_of|0.9|S1|Pierre Bezukhov befriended Boris\n",
    ),
}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    w = build_world(tmp_path, monkeypatch, script=SCRIPT)
    yield w
    w.engine.close()


async def _remember(
    world: SimpleNamespace, text: str, by: str, day: str, scope: str | None = None
) -> str:
    args = {"text": text, "by": by, "valid_from": day}
    return await call(world.server, "remember", args | ({"scope": scope} if scope else {}))


def _switch_off(world: SimpleNamespace, day: str) -> None:
    row = next(r for r in memory_sources(world.storage) if r["valid_from"] == day)
    world.storage.update_source(row["id"], {"enabled": False})


async def test_a_switched_off_memory_is_not_listed(world: SimpleNamespace) -> None:
    await _remember(world, PARIS, "alice", "2026-03-01")
    await _remember(world, LYON, "bob", "2026-10-01")
    _switch_off(world, "2026-03-01")
    assert await call(world.server, "list_memories", {}) == f'[bob 2026-10-01] "{LYON}"'
    about = await call(world.server, "list_memories", {"about": "Pierre Bezukhov"})
    assert about == f'[bob 2026-10-01] "{LYON}"'
    _switch_off(world, "2026-10-01")
    assert await call(world.server, "list_memories", {}) == "Nothing remembered yet."


async def test_the_digest_reads_no_switched_off_memory(world: SimpleNamespace) -> None:
    await _remember(world, PARIS, "alice", "2026-03-01")
    await _remember(world, LYON, "bob", "2026-10-01")
    assert "Replaced:\n" in await call(world.server, "digest", {})
    _switch_off(world, "2026-03-01")
    text = await call(world.server, "digest", {})
    assert ": 1 memories, 1 facts added." in text.splitlines()[0]
    assert "alice" not in text and "Paris" not in text
    assert "Replaced: none" in text


async def test_the_digest_shows_no_closing_by_a_switched_off_memory(world: SimpleNamespace) -> None:
    await _remember(world, PARIS, "alice", "2026-03-01")
    await _remember(world, LYON, "bob", "2026-10-01")
    _switch_off(world, "2026-10-01")
    text = await call(world.server, "digest", {})
    assert "bob" not in text and "Lyon" not in text and "2026-10-01" not in text
    assert "located_in Paris [alice 2026-03-01]" in text


async def test_changed_names_no_fact_of_another_scope(world: SimpleNamespace) -> None:
    await _remember(world, PARIS, "alice", "2026-03-01", scope="diary")
    text = await _remember(world, LYON, "bob", "2026-10-01", scope="work")
    assert "alice" not in text and "Paris" not in text and "Changed:" not in text


async def test_changed_names_a_fact_of_the_same_scope_and_a_writer_without_one_reads_all(
    world: SimpleNamespace,
) -> None:
    await _remember(world, PARIS, "alice", "2026-03-01", scope="diary")
    text = await _remember(world, LYON, "bob", "2026-10-01")
    assert (
        "Changed: Pierre Bezukhov located_in Paris [alice 2026-03-01] -> Lyon [bob 2026-10-01]"
        in text
    )


async def test_noted_names_no_newer_fact_of_another_scope(world: SimpleNamespace) -> None:
    await _remember(world, LYON, "bob", "2026-10-01", scope="work")
    text = await _remember(world, PARIS, "alice", "2026-03-01", scope="diary")
    assert "bob" not in text and "Lyon" not in text and "Noted:" not in text


async def test_changed_names_no_switched_off_fact(world: SimpleNamespace) -> None:
    await _remember(world, PARIS, "alice", "2026-03-01")
    _switch_off(world, "2026-03-01")
    text = await _remember(world, LYON, "bob", "2026-10-01")
    assert "alice" not in text and "Paris" not in text


async def test_forgotten_counts_the_asked_scopes_only(world: SimpleNamespace) -> None:
    receipts = [
        await _remember(world, PARIS, "alice", "2026-03-01", scope="diary"),
        await _remember(world, LYON, "bob", "2026-10-01", scope="work"),
    ]
    for receipt in receipts:
        handle = receipt.split("(memory ")[1].split(")")[0]
        await call(world.server, "forget", {"handle": handle, "confirm": True})

    async def forgotten(args: dict[str, list[str]]) -> str:
        text = await call(world.server, "digest", args)
        return next(line for line in text.splitlines() if line.startswith("Forgotten:"))

    assert await forgotten({"scope": ["diary"]}) == "Forgotten: 1"
    assert await forgotten({"scope": ["elsewhere"]}) == "Forgotten: 0"
    assert await forgotten({"scope": ["diary", "work"]}) == "Forgotten: 2"
    assert await forgotten({}) == "Forgotten: 2"


async def test_facts_are_ordered_by_the_dates_the_reader_sees(world: SimpleNamespace) -> None:
    await _remember(world, BORIS, "alice", "2020-01-01", scope="work")
    await _remember(world, BORIS, "alice", "2026-10-01", scope="diary")
    await _remember(world, ANNA, "alice", "2026-05-01", scope="diary")
    text = await call(world.server, "facts", {"about": "Pierre Bezukhov", "scope": ["diary"]})
    order = [
        name
        for line in text.splitlines()
        for name in ("Anna", "Boris")
        if f"friend_of {name}" in line
    ]
    assert order == ["Boris", "Anna"], text


async def test_changed_names_no_switched_off_fact_that_was_current(world: SimpleNamespace) -> None:
    """Lyon replaced Paris and is switched off: the third move closes it and says nothing of it."""
    await _remember(world, PARIS, "alice", "2026-03-01")
    await _remember(world, LYON, "bob", "2026-06-01")
    _switch_off(world, "2026-06-01")
    text = await _remember(world, KYIV, "carol", "2026-10-01")
    assert "Pierre Bezukhov located_in Kyiv" in text
    assert "bob" not in text and "Lyon" not in text and "Changed:" not in text


async def test_a_scoped_answer_hints_at_no_switched_off_memory_of_another_scope(
    world: SimpleNamespace,
) -> None:
    await _remember(world, PARIS, "alice", "2026-01-01", scope="work")
    await _remember(world, PARIS, "bob", "2026-02-01", scope="diary")
    _switch_off(world, "2026-02-01")
    ask = {"about": "Pierre Bezukhov"}
    assert "switched-off" not in await call(world.server, "facts", ask | {"scope": ["work"]})
    both = await call(world.server, "facts", ask | {"scope": ["work", "diary"]})
    assert "also in a switched-off memory" in both
