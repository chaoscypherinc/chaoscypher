# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The memory surface's budgets: a short tool list, short answers, no ids unless asked."""

from __future__ import annotations

import json
import re
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaoscypher_core.mcp.tools import MEMORY_TOOL_NAMES
from chaoscypher_core.settings import MemorySettings
from tests.unit.mcp.memory_world import (
    build_world,
    call,
    list_tools,
    remember_three_and_a_document,
    settings,
)


RESULT_CHARS = MemorySettings().result_chars
SCHEMA_CHARS = 2300  # 2000 until facts joined the profile (spec 2026-12-15 § 12.2)
UUID = re.compile(r"[0-9a-f]{32}")

CALLS: tuple[tuple[str, dict[str, object]], ...] = (
    ("remember", {"text": "The weather was grey.", "by": "alice"}),
    ("recall", {"query": "Where does Pierre live?"}),
    ("recall", {"query": "Name everyone Pierre knows."}),
    ("recall", {"query": "How is Pierre connected to Paris?"}),
    ("recall", {"query": "Summarize what you remember."}),
    ("list_memories", {}),
    ("list_memories", {"about": "Anna Pavlovna"}),
    ("digest", {}),
    ("facts", {"about": "Pierre Bezukhov"}),
    ("facts", {"about": "Pierre Bezukhov", "label": "located_in", "more": True}),
)


def test_the_shipped_answer_size_is_where_plain_recall_stops_gaining() -> None:
    """Spec 2026-12-15 § 10: plain recall's contexts held the answer to 28, 32, 33, 34, 35 and 35.

    Of 40 questions, at 1,600, 3,000, 4,000, 5,000, 6,000 and 8,000 characters; 6,000 is the
    smallest size that holds what the whole retrieval holds. Re-rendered with the review
    round's fill (a chat that misses is cut to its best hit when 300 characters are left), the
    counts are the same; 12 of the confirm run's 80 contexts differ, none in whether it holds
    the answer.
    """
    assert RESULT_CHARS == 6000


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    s = settings()
    s.mcp.profile = "memory"
    w = build_world(tmp_path, monkeypatch, s=s)
    await remember_three_and_a_document(w)
    yield w
    w.engine.close()


async def test_the_memory_profiles_tool_list_fits_the_schema_budget(world: SimpleNamespace) -> None:
    tools = await list_tools(world.server)
    assert {t.name for t in tools} == set(MEMORY_TOOL_NAMES)
    payload = json.dumps([t.model_dump(exclude_none=True) for t in tools])
    assert len(payload) <= SCHEMA_CHARS, len(payload)


async def test_remember_tells_the_caller_how_to_quote_a_pasted_chat(
    world: SimpleNamespace,
) -> None:
    """A pasted ``User:`` line is read as the user speaking unless it is quoted with ``> ``."""
    [remember] = [t for t in await list_tools(world.server) if t.name == "remember"]
    text = remember.inputSchema["properties"]["text"]["description"]
    assert "User:" in text and "> " in text


@pytest.mark.parametrize(("name", "args"), CALLS)
async def test_every_answer_is_short_plain_text(
    world: SimpleNamespace, name: str, args: dict
) -> None:
    text = await call(world.server, name, dict(args))
    assert len(text) <= RESULT_CHARS
    assert not UUID.search(text)
    assert "{" not in text and "}" not in text
    assert text.isascii() or all(ord(c) < 0x250 for c in text)  # names may carry accents


def _friend_script(n: int) -> dict[str, tuple[str, str]]:
    return {
        f"Pierre Bezukhov is a friend of Friend{i:02d}.": (
            f"E|Pierre Bezukhov|Person|Pierre|0.9|S1|A count\nE|Friend{i:02d}|Person||0.9|S1|A friend\n",
            "R|0|1|friend_of|0.9|S1|They are friends\n",
        )
        for i in range(n)
    }


async def test_a_long_answer_is_cut_on_a_line_and_more_returns_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = settings()
    s.mcp.memory.result_chars = 600  # the block lists at most its row cap; the budget cuts below it
    w = build_world(tmp_path, monkeypatch, script=_friend_script(30), s=s)
    try:
        for i in range(30):
            await call(
                w.server, "remember", {"text": f"Pierre Bezukhov is a friend of Friend{i:02d}."}
            )
        short = await call(w.server, "recall", {"query": "Name everyone Pierre knows."})
        assert len(short) <= 600
        assert short.splitlines()[-1].endswith("more, ask with more=true)")
        more = await call(
            w.server, "recall", {"query": "Name everyone Pierre knows.", "more": True}
        )
        assert len(more.splitlines()) > len(short.splitlines())
    finally:
        w.engine.close()
