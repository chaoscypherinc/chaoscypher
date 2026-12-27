# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``mcp.memory.link_on_remember`` off: ``remember`` stores and leaves the memory pending.

The facts are drawn later, by ``chaoscypher memory relink`` from a nightly timer (spec
2026-12-15 § 12.3). Until then the memory is searchable, listed, counted and forgettable
like any memory not linked yet.
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from sqlmodel import Session

from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_core.adapters.sqlite.repos.memory_link import MemoryLinkRepository
from chaoscypher_core.mcp.memory import LATER_LINE, REMEMBERED_HANDLE_MIN, remembered_line
from chaoscypher_core.mcp.memory_link import link_db
from chaoscypher_core.mcp.memory_relink import relink_pending
from chaoscypher_core.mcp.memory_seed import node_by_label
from chaoscypher_core.models import MemoryLinkState
from chaoscypher_core.settings import EngineSettings
from tests.unit.mcp.memory_world import build_world, call, memory_sources, settings


if TYPE_CHECKING:
    from tests.fakes.scripted_llm import Script


LYON = "Pierre Bezukhov moved to Lyon."
PARIS = "Pierre Bezukhov lived in Paris."
SCRIPT: dict[str, Script] = {
    LYON: (
        "E|Pierre Bezukhov|Person|Pierre|0.9|S1|A count\nE|Lyon|Location||0.9|S1|A city\n",
        "R|0|1|located_in|0.9|S1|Pierre Bezukhov moved to Lyon\n",
    ),
    PARIS: (
        "E|Pierre Bezukhov|Person|Pierre|0.9|S1|A count\nE|Paris|Location||0.9|S1|A city\n",
        "R|0|1|located_in|0.9|S1|Pierre Bezukhov lived in Paris\n",
    ),
}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    s = settings()
    s.mcp.memory.link_on_remember = False
    w = build_world(tmp_path, monkeypatch, script=SCRIPT, s=s)
    yield w
    w.engine.close()


def _row(world: SimpleNamespace, source_id: str) -> SourceRow:
    with Session(link_db(world.engine)) as session:
        row = session.get(SourceRow, source_id)
    assert row is not None
    return row


def test_link_on_remember_defaults_to_true() -> None:
    assert EngineSettings().mcp.memory.link_on_remember is True


async def test_remember_stores_pending_and_starts_no_link(world: SimpleNamespace) -> None:
    text = await call(world.server, "remember", {"text": LYON, "by": "alice"})
    today = datetime.now(UTC).date()
    [source] = memory_sources(world.storage)
    first = remembered_line("alice", today, LYON, source["id"][:REMEMBERED_HANDLE_MIN])
    assert text.splitlines() == [first, LATER_LINE]
    assert not world.llm.prompts  # no extraction ran
    assert not world.linker._tasks  # and no link task was left running
    row = _row(world, source["id"])
    assert row.memory_link_state == MemoryLinkState.PENDING.value
    assert row.memory_link_claim is None
    assert world.graph.member_edge_ids(source["id"]) == []


@pytest.mark.parametrize("store_fails", [False, True])
async def test_the_row_is_claimed_while_stored_then_released(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, store_fails: bool
) -> None:
    """A relink while the memory is stored finds it claimed; then it is pending, failed or not.

    Released after the store, the row is unclaimed, so the nightly relink links it.
    """
    store = world.engine.process_document
    during: list[tuple[str | None, bool, int]] = []

    async def storing(*args: Any, **kwargs: Any) -> Any:
        result = await store(*args, **kwargs)
        row = _row(world, kwargs["source_id"])
        report = await relink_pending(world.engine, honour_backoff=False)
        during.append((row.memory_link_state, row.memory_link_claim is not None, report.linked))
        if store_fails:
            raise RuntimeError("the store failed after writing the row")
        return result

    monkeypatch.setattr(world.engine, "process_document", storing)
    text = await call(world.server, "remember", {"text": LYON, "by": "alice"})
    assert text.splitlines()[-1] == LATER_LINE
    assert during == [(MemoryLinkState.LINKING.value, True, 0)]
    [source] = memory_sources(world.storage)
    row = _row(world, source["id"])
    assert (row.memory_link_state, row.memory_link_claim) == (MemoryLinkState.PENDING.value, None)
    monkeypatch.setattr(world.engine, "process_document", store)
    report = await relink_pending(world.engine, honour_backoff=False)
    assert report.linked == 1


async def test_a_failed_release_still_answers_remembered(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memory is stored: the answer says so, and the claim is left to go stale."""

    def boom(*_args: Any) -> bool:
        raise RuntimeError("the database is locked")

    monkeypatch.setattr(MemoryLinkRepository, "release", boom)
    text = await call(world.server, "remember", {"text": LYON, "by": "alice"})
    today = datetime.now(UTC).date()
    [source] = memory_sources(world.storage)
    first = remembered_line("alice", today, LYON, source["id"][:REMEMBERED_HANDLE_MIN])
    assert text.splitlines() == [first, LATER_LINE]
    row = _row(world, source["id"])
    assert row.memory_link_state == MemoryLinkState.LINKING.value
    assert row.memory_link_claim is not None


async def test_a_pending_memory_is_listed_recalled_counted_and_forgettable(
    world: SimpleNamespace,
) -> None:
    await call(world.server, "remember", {"text": LYON, "by": "alice"})
    listed = await call(world.server, "list_memories", {})
    assert listed.endswith(f'"{LYON}" (not linked yet)')
    recalled = await call(world.server, "recall", {"query": "Where does Pierre live?"})
    assert "Lyon" in recalled
    digest = await call(world.server, "digest", {})
    assert digest.splitlines()[-1] == (
        "Not linked yet: 1 (1 pending, 0 linking now, 0 interrupted, 0 no model, 0 failed)"
    )
    preview = await call(world.server, "forget", {"query": "Lyon"})
    handle = preview.splitlines()[0].split()[1]
    gone = await call(world.server, "forget", {"handle": handle, "confirm": True})
    assert gone.splitlines()[0] == f"Forgotten {handle}: 0 facts removed, 0 kept."
    assert memory_sources(world.storage) == []


async def test_a_relink_links_the_pending_memory(world: SimpleNamespace) -> None:
    await call(world.server, "remember", {"text": LYON, "by": "alice"})
    report = await relink_pending(world.engine, honour_backoff=False)
    assert (report.linked, report.left) == (1, 0)
    [source] = memory_sources(world.storage)
    assert _row(world, source["id"]).memory_link_state == MemoryLinkState.LINKED.value
    listed = await call(world.server, "list_memories", {})
    assert listed.endswith(f'"{LYON}"')


async def test_the_link_order_does_not_change_what_is_current(world: SimpleNamespace) -> None:
    """Linked oldest-stored first, the later-dated memory still holds the open fact."""
    await call(world.server, "remember", {"text": LYON, "valid_from": "2026-10-20"})
    await call(world.server, "remember", {"text": PARIS, "valid_from": "2026-01-02"})
    report = await relink_pending(world.engine, honour_backoff=False)
    assert report.linked == 2
    pierre = node_by_label(world.engine, "Pierre Bezukhov")
    assert pierre is not None
    windows = {
        _label(world, e.target_node_id): (e.valid_from, e.valid_to)
        for e in world.graph.edges_from(pierre.id, "located_in")
    }
    assert windows["Lyon"][1] is None
    assert windows["Paris"][1] is not None and windows["Paris"][1].isoformat() == "2026-10-20"


def _label(world: SimpleNamespace, node_id: str) -> str:
    node = world.graph.get_node(node_id, include_embedding=False)
    assert node is not None
    return str(node.label)
