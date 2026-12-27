# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``forget``: a preview with handles, a confirmed release with lineage, an audit row without text."""

from __future__ import annotations

import re
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from chaoscypher_core.adapters.sqlite.models import MemoryAuditRow, SourceRow
from chaoscypher_core.mcp.memory import (
    HANDLE_MIN,
    REMEMBERED_HANDLE_MIN,
    memory_handle,
    resolve_handle,
)
from tests.unit.mcp.memory_world import build_world, call, call_raw, memory_sources
from tests.unit.mcp.test_memory_supersession import LYON, PARIS, SCRIPT


MOSCOW = {
    "text": "Pierre Bezukhov was born in Moscow.",
    "by": "alice",
    "valid_from": "2026-10-19",
}


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    w = build_world(tmp_path, monkeypatch, script=SCRIPT)
    await call(w.server, "remember", PARIS)
    await call(w.server, "remember", LYON)
    await call(w.server, "remember", MOSCOW)
    await w.engine.process_document("Pierre Bezukhov was born in Moscow.", filename="book.txt")
    yield w
    w.engine.close()


def _handle_of(world: SimpleNamespace, text: str) -> str:
    rows = memory_sources(world.storage)
    ids = [r["id"] for r in rows]
    for r in rows:
        chunks, _ = world.storage.get_chunks_by_source(r["id"], page_size=1)
        if chunks and chunks[0]["content"] == text:
            return memory_handle(r["id"], ids)
    raise AssertionError(text)


def test_handles_are_the_shortest_unique_prefix_of_at_least_six() -> None:
    ids = ["abcdef0123", "abcdef9999", "0123456789"]
    assert memory_handle("0123456789", ids) == "012345"
    assert memory_handle("abcdef0123", ids) == "abcdef0"
    assert resolve_handle("012345", ids) == "0123456789"
    assert resolve_handle("abcdef", ids) == "Handle abcdef is ambiguous; use 7 characters."
    assert resolve_handle("zzzzzz", ids) == "No memory has handle zzzzzz."


HANDLE = re.compile(r" \(memory ([0-9a-f]{6,})\)$")


async def test_remembers_handle_forgets_the_memory_it_just_stored(world: SimpleNamespace) -> None:
    """A1: the receipt names the memory's forget handle; forgetting it replaces the chat."""
    text = await call(
        world.server, "remember", {"text": "Pierre Bezukhov moved to Moscow.", "by": "alice"}
    )
    found = HANDLE.search(text.splitlines()[0])
    assert found is not None, text
    handle = found.group(1)
    # the receipt's handle is kept by its caller: twelve characters at least, not six
    assert len(handle) == REMEMBERED_HANDLE_MIN
    short = _handle_of(world, "Pierre Bezukhov moved to Moscow.")
    assert handle.startswith(short)
    preview = await call(world.server, "forget", {"handle": handle})
    assert preview.splitlines()[0].startswith(f"1. {short} [alice ")  # the list's own handle
    done = await call(world.server, "forget", {"handle": handle, "confirm": True})
    assert done.startswith(f"Forgotten {handle}: ")
    assert len(memory_sources(world.storage)) == 3  # the three of the world stay


async def test_remembers_handle_is_unique_over_every_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two memories sharing thirteen characters in two scopes: the receipt's handle tells them
    apart, past its twelve-character floor.
    """
    shared = "abcdef0123456"
    ids = iter([shared + "1" * 19, shared + "2" * 19])
    monkeypatch.setattr("chaoscypher_core.mcp.memory.generate_hex_id", lambda: next(ids))
    w = build_world(tmp_path, monkeypatch, script=SCRIPT)
    try:
        await call(w.server, "remember", {**PARIS, "scope": "travel"})
        text = await call(w.server, "remember", {**LYON, "scope": "estate"})
        assert text.splitlines()[0].endswith(f" (memory {shared}2)")
        done = await call(w.server, "forget", {"handle": shared + "2", "confirm": True})
        assert done.startswith(f"Forgotten {shared}2: ")
        assert [r["id"][:14] for r in memory_sources(w.storage)] == [shared + "1"]
    finally:
        w.engine.close()


async def test_forget_still_takes_six_characters_of_a_remembered_handle(
    world: SimpleNamespace,
) -> None:
    """The receipt prints twelve characters; ``forget`` takes any unique prefix of six or more."""
    text = await call(world.server, "remember", {"text": "Natasha took up the harp."})
    found = HANDLE.search(text.splitlines()[0])
    assert found is not None, text
    short = found.group(1)[:HANDLE_MIN]
    assert resolve_handle(short, [r["id"] for r in memory_sources(world.storage)]).startswith(short)
    done = await call(world.server, "forget", {"handle": short, "confirm": True})
    assert done.startswith(f"Forgotten {short}: ")


async def test_the_preview_lists_matches_with_counts_and_how_to_confirm(
    world: SimpleNamespace,
) -> None:
    text = await call(world.server, "forget", {"query": "Moscow"})
    lines = text.splitlines()
    handle = _handle_of(world, MOSCOW["text"])
    assert lines[0] == (
        f'1. {handle} [alice 2026-10-19] "Pierre Bezukhov was born in Moscow." '
        "- 0 facts go, 1 stays (also stated elsewhere)"
    )
    assert lines[-1] == f'To forget one: forget(handle="{handle}", confirm=true)'


async def test_forgetting_removes_what_only_the_memory_attested_and_keeps_the_rest(
    world: SimpleNamespace,
) -> None:
    handle = _handle_of(world, MOSCOW["text"])
    text = await call(world.server, "forget", {"handle": handle, "confirm": True})
    assert text.splitlines()[0] == f"Forgotten {handle}: 0 facts removed, 1 kept."
    assert len(memory_sources(world.storage)) == 2
    edges = [e.label for e in world.graph.list_edges()]
    assert "born_in" in edges  # the document still states it


async def test_the_previews_counts_equal_what_the_confirm_removes(world: SimpleNamespace) -> None:
    handle = _handle_of(world, LYON["text"])
    preview = await call(world.server, "forget", {"query": "Lyon"})
    assert f"{handle} [alice 2026-10-20]" in preview and "- 1 facts go, 0 stays" in preview
    before = len(world.graph.list_edges())
    text = await call(world.server, "forget", {"handle": handle, "confirm": True})
    assert text.splitlines()[0] == f"Forgotten {handle}: 1 facts removed, 0 kept."
    assert len(world.graph.list_edges()) == before - 1


async def test_forgetting_the_lyon_memory_reopens_paris(world: SimpleNamespace) -> None:
    handle = _handle_of(world, LYON["text"])
    await call(world.server, "forget", {"handle": handle, "confirm": True})
    labels = {n.id: n.label for n in world.graph.list_nodes(include_embedding=False)}
    homes = [
        (labels[e.target_node_id], e.valid_to)
        for e in world.graph.list_edges()
        if e.label == "located_in" and labels.get(e.source_node_id) == "Pierre Bezukhov"
    ]
    assert homes == [("Paris", None)]  # open again, and Lyon is gone
    assert "Lyon" not in await call(world.server, "recall", {"query": "Where does Pierre live?"})


async def test_confirm_without_a_handle_previews_and_deletes_nothing(
    world: SimpleNamespace,
) -> None:
    text, is_error = await call_raw(world.server, "forget", {"query": "Lyon", "confirm": True})
    assert not is_error
    assert text.splitlines()[0] == "Say which: confirm needs a handle."
    assert len(memory_sources(world.storage)) == 3


async def test_an_ambiguous_handle_is_refused(world: SimpleNamespace) -> None:
    """Review Focus 3: two sources sharing a prefix after new memories arrived."""
    handle = _handle_of(world, LYON["text"])
    source_id = resolve_handle(handle, [r["id"] for r in memory_sources(world.storage)])
    session = world.storage.session
    twin = session.get(SourceRow, source_id)
    assert twin is not None
    session.add(
        SourceRow(
            id=source_id[:6] + "f" * (len(source_id) - 6),
            database_name=twin.database_name,
            filename="twin.txt",
            filepath="/twin.txt",
            file_type="txt",
            status="committed",
            source_type="memory",
            memory_by="alice",
            valid_from="2026-10-20",
        )
    )
    session.commit()
    text, is_error = await call_raw(world.server, "forget", {"handle": handle, "confirm": True})
    assert is_error and text.startswith(f"Handle {handle} is ambiguous; use ")
    assert len(memory_sources(world.storage)) == 4


async def test_the_audit_row_has_no_text(world: SimpleNamespace) -> None:
    handle = _handle_of(world, LYON["text"])
    await call(world.server, "forget", {"handle": handle, "confirm": True})
    rows = world.storage.session.exec(select(MemoryAuditRow)).all()
    assert [(r.action, r.handle, r.by, r.scope, r.facts_removed, r.facts_kept) for r in rows] == [
        ("forget", handle, "alice", None, 1, 0)
    ]
    assert "Lyon" not in repr(rows[0]) and "Pierre" not in repr(rows[0])
    digest = await call(world.server, "digest", {})
    assert digest.splitlines()[-1] == "Forgotten: 1"


async def test_a_forgotten_fact_never_comes_back(world: SimpleNamespace) -> None:
    handle = _handle_of(world, LYON["text"])
    await call(world.server, "forget", {"handle": handle, "confirm": True})
    assert "Lyon" not in await call(world.server, "recall", {"query": "Where does Pierre live?"})
    assert not world.search.keyword_search("Lyon", item_type="chunk")
    assert "Lyon" not in await call(world.server, "digest", {})
    assert "Lyon" not in await call(world.server, "list_memories", {})


async def test_a_result_has_no_uuid_and_no_brace(world: SimpleNamespace) -> None:
    text = await call(world.server, "forget", {"query": "Pierre"})
    assert not re.search(r"[0-9a-f]{32}", text) and "{" not in text


async def test_a_short_handle_is_refused_and_deletes_nothing(world: SimpleNamespace) -> None:
    """A preview's line number is no handle: anything under six characters is refused."""
    text, is_error = await call_raw(world.server, "forget", {"handle": "1", "confirm": True})
    assert is_error and text == "Handle 1 is too short; a handle has at least 6 characters."
    assert len(memory_sources(world.storage)) == 3


async def test_a_handle_without_confirm_previews_that_memory(world: SimpleNamespace) -> None:
    handle = _handle_of(world, LYON["text"])
    text = await call(world.server, "forget", {"handle": handle})
    assert text.splitlines()[0].startswith(f"1. {handle} [alice 2026-10-20]")


async def test_no_memory_tool_reads_the_whole_source_rows(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tools chose from every wide row, a page at a time: two such reads took 12 s at 40,000."""

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("a memory tool read the whole source rows")

    monkeypatch.setattr(world.storage, "list_sources", refuse)
    listed = (await call(world.server, "list_memories", {"limit": 50})).splitlines()
    dates = [line.partition("]")[0].split()[-1] for line in listed]
    assert len(dates) == 3
    assert dates == sorted(dates, reverse=True)
    assert "Pierre Bezukhov:" in await call(world.server, "digest", {})
    assert "located_in" in await call(world.server, "facts", {"about": "Pierre Bezukhov"})
    stored = await call(world.server, "remember", {"text": "The weather was grey.", "by": "bob"})
    assert stored.startswith("Remembered [bob ")
    preview = await call(world.server, "forget", {"query": "Paris"})
    assert "moved to Paris" in preview
    handle = preview.split()[1]
    gone = await call(world.server, "forget", {"handle": handle, "confirm": True})
    assert gone.startswith(f"Forgotten {handle}:")
    assert "Paris" not in await call(world.server, "list_memories", {})
