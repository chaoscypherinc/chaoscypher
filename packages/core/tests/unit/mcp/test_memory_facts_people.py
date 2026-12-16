# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The user and the people a memory names, through the real remember handler, link and commit.

The 2026-12-14 review: the user's node merged with a namesake (Denis and the cousin Denis
Petrov), and two people sharing a first name became one (the sister Ana and the boss Ana
Lopez). A person joins another node only under the same whole name; the known-people list
shows whole names, and the prompt asks for the whole name the chat writes.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest

from tests.unit.mcp.memory_facts_world import (
    FactLLM,
    cleanup,
    facts,
    facts_world,
    no_borrowed_names,
)
from tests.unit.mcp.memory_world import call


@pytest.fixture(autouse=True)
def _registry() -> Generator[None]:
    yield
    cleanup()


async def _remember(world: object, text: str, by: str, valid_from: str) -> str:
    return await call(
        world.server,  # type: ignore[attr-defined]
        "remember",
        {"text": text, "by": by, "valid_from": valid_from},
    )


async def test_the_user_is_never_merged_with_a_namesake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review's case: the user Denis and the cousin Denis Petrov became one node."""
    llm = FactLLM(
        extract={
            "I like chess.": "F|user|likes|chess|1",
            "cousin Denis Petrov": "F|Denis Petrov|lives_in|Riga|1",
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I like chess.", "Denis", "2026-12-01")
        await _remember(world, "User: My cousin Denis Petrov lives in Riga.", "Denis", "2026-12-02")
        assert sorted(facts(world)) == [
            ("Denis", "likes", "chess", True),
            ("Denis Petrov", "lives_in", "Riga", True),
        ]
        no_borrowed_names(world)
    finally:
        world.engine.close()


async def test_people_merge_only_on_their_whole_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review's case: the sister Ana and the boss Ana Lopez became one node."""
    llm = FactLLM(
        extract={
            "sister Ana": "F|Ana|lives_in|Porto|1",
            "boss Ana Lopez": "F|Ana Lopez|lives_in|Madrid|1",
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: My sister Ana lives in Porto.", "alice", "2026-12-01")
        await _remember(world, "User: My boss Ana Lopez lives in Madrid.", "alice", "2026-12-02")
        assert sorted(facts(world)) == [
            ("Ana", "lives_in", "Porto", True),
            ("Ana Lopez", "lives_in", "Madrid", True),
        ]
        no_borrowed_names(world)
        [*_, last] = [p for p in llm.prompts if "CHAT:" in p]
        # the known-people list shows whole names (labels), never a name word or an alias
        known = last.split("PEOPLE ALREADY KNOWN", 1)[1].split("\n\n", 1)[0]
        assert known.splitlines()[-1] == "Ana"
        # and the rule asks for the whole name the chat writes
        assert "'Ana Lopez', never just 'Ana'" in last
    finally:
        world.engine.close()
