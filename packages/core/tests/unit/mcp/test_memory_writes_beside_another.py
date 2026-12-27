# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A memory is stored however close another process's commit falls to its writes.

Two servers on one database lost memories at once, without waiting (GitHub job of PR #1187,
2026-12-24): the chunk store's DELETE read before it asked for the writer lock, failed, and
left its transaction open on that old read, so the link's DELETE and the next memory's INSERT
failed after it. ``tests/fakes/other_writer.py`` puts the other process's commit at that
moment, so each of the three is met every time.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.exc import OperationalError
from sqlmodel import col, delete

from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import DocumentChunk
from chaoscypher_core.mcp.memory import UNINDEXED_LINE
from chaoscypher_core.mcp.memory_link import LinkOutcome, link_memory, link_repository
from chaoscypher_core.mcp.memory_relink import relink_pending
from tests.fakes.other_writer import OtherWriter, writes_beside_another_process
from tests.unit.mcp.memory_processes import KYIV, LYON, ROME, WRITERS_SCRIPT, db_path
from tests.unit.mcp.memory_world import (
    build_world,
    call,
    memory_sources,
    settings,
    store_pending,
)


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.repos.memory_link import LinkRow

SHORT_WAIT_MS = 3000


@pytest.fixture(params=[True, False], ids=["vectors", "keyword-only"])
async def world(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SimpleNamespace]:
    """The memory world with one memory in it, its engine waiting a moment for the lock."""
    get_engine(db_path(tmp_path), busy_timeout_ms=SHORT_WAIT_MS, connection_timeout=3)
    w = build_world(tmp_path, monkeypatch, script=WRITERS_SCRIPT, s=settings(vectors=request.param))
    try:
        await call(w.server, "remember", LYON)
        yield w
    finally:
        await w.linker.close()
        w.engine.close()


@pytest.fixture
def other(tmp_path: Path, world: SimpleNamespace) -> Iterator[OtherWriter]:
    writer = OtherWriter(db_path(tmp_path))
    try:
        yield writer
    finally:
        writer.close()


def _chunk(source_id: str) -> dict[str, Any]:
    """One stored chunk of ``source_id``."""
    return {
        "id": f"chunk-{source_id}",
        "source_id": source_id,
        "database_name": "test",
        "chunk_index": 0,
        "content": "Pierre Bezukhov moved to Lyon.",
        "char_start": 0,
        "char_end": 30,
        "status": "staged",
        "created_at": datetime.now(UTC),
    }


def _rome(world: SimpleNamespace) -> LinkRow:
    """The link columns and the text of :data:`ROME`'s row."""
    repo = link_repository(world.engine)
    rows = [repo.read_link_row(r["id"]) for r in memory_sources(world.storage)]
    [rome] = [r for r in rows if r is not None and r.full_text == ROME["text"]]
    return rome


def _driver_with_the_delete_cached(world: SimpleNamespace) -> sqlite3.Connection:
    """The driver's connection the session keeps until its next commit, the chunk DELETE run on it."""
    session = world.storage.session
    session.exec(delete(DocumentChunk).where(col(DocumentChunk.source_id) == "nobody"))
    driver = session.connection().connection.driver_connection
    assert isinstance(driver, sqlite3.Connection)
    driver.rollback()
    return driver


async def test_every_write_of_a_memory_meets_another_commit(
    world: SimpleNamespace, tmp_path: Path
) -> None:
    engine = get_engine(db_path(tmp_path))
    with writes_beside_another_process(engine, db_path(tmp_path)) as other:
        for memory in (ROME, KYIV):
            answer = await call(world.server, "remember", memory)
            assert answer.startswith("Remembered") and "Linked:" in answer, answer
        assert "Forgotten" in await _forget_rome(world)
    assert other.commits_inside > 20
    assert len(memory_sources(world.storage)) == 2


async def _forget_rome(world: SimpleNamespace) -> str:
    return await call(world.server, "forget", {"handle": _rome(world).id, "confirm": True})


async def test_a_chunk_store_waits_for_the_lock_another_process_holds(
    world: SimpleNamespace, other: OtherWriter
) -> None:
    """The first of the three: the DELETE that opens the store, compiled again."""
    [source] = memory_sources(world.storage)
    other.have_statements_compiled_again(_driver_with_the_delete_cached(world))
    other.hold_lock()
    let_go = threading.Timer(0.2, other.let_go)
    let_go.start()
    try:
        world.storage.store_chunks_and_groups([_chunk(source["id"])], [])
    finally:
        let_go.join()
    chunks, total = world.storage.get_chunks_by_source(source["id"])
    assert (total, chunks[0]["id"]) == (1, f"chunk-{source['id']}")


@pytest.mark.parametrize("locked", [False, True], ids=["store", "write_locked"])
async def test_a_chunk_store_meets_a_schema_another_process_changed(
    world: SimpleNamespace, other: OtherWriter, locked: bool
) -> None:
    """It failed with "no such table": the full-text table noticed the change half-way."""
    [source] = memory_sources(world.storage)
    other.have_statements_compiled_again(_driver_with_the_delete_cached(world))
    assert other.commit()
    with world.storage.write_locked() if locked else contextlib.nullcontext():
        world.storage.store_chunks_and_groups([_chunk(source["id"])], [])
    assert world.storage.get_chunks_by_source(source["id"])[1] == 1


async def _store_in_vain(world: SimpleNamespace, other: OtherWriter) -> str:
    """A chunk store that waited for the lock in vain; what a caller then reads; a commit elsewhere."""
    waiting = await store_pending(world.engine, ROME["text"])
    other.hold_lock()
    with pytest.raises(OperationalError, match="locked"):
        world.storage.store_chunks_and_groups([_chunk(waiting)], [])
    other.let_go()
    world.storage.get_source(waiting, "test")
    assert other.commit()
    return waiting


async def test_the_next_chunk_store_does_not_build_on_the_one_that_failed(
    world: SimpleNamespace, other: OtherWriter
) -> None:
    """The second: the link stores the chunks again on the session the first store used."""
    waiting = await _store_in_vain(world, other)
    world.storage.store_chunks_and_groups([_chunk(waiting)], [])
    assert world.storage.get_chunks_by_source(waiting)[1] == 1


async def test_the_next_memory_does_not_build_on_the_store_that_failed(
    world: SimpleNamespace, other: OtherWriter
) -> None:
    """The third: the next memory's source row, although it is written under ``write_locked``."""
    await _store_in_vain(world, other)
    await store_pending(world.engine, KYIV["text"])
    assert len(memory_sources(world.storage)) == 3


async def test_a_memory_stored_halfway_says_so_and_the_next_relink_finishes_it(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row is written, its chunks are not, twice: the answer says it, and nothing is lost."""

    def busy(*_: Any, **__: Any) -> None:
        raise OperationalError("DELETE", {}, sqlite3.OperationalError("database is locked"))

    with monkeypatch.context() as broken:
        broken.setattr(world.storage, "store_chunks_and_groups", busy)
        answer = await call(world.server, "remember", ROME)
    assert answer.splitlines()[1:] == [UNINDEXED_LINE]
    rome = _rome(world)
    assert not rome.indexing_complete
    report = await relink_pending(world.engine, honour_backoff=False)
    assert (report.linked, report.left) == (1, 0)
    assert "moved to Rome" in await call(world.server, "recall", {"query": "Rome"})


async def test_a_link_that_cannot_index_is_told_apart_from_a_model_that_failed(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_: Any, **__: Any) -> None:
        raise OperationalError("DELETE", {}, sqlite3.OperationalError("database is locked"))

    monkeypatch.setattr(world.storage, "store_chunks_and_groups", busy)
    with pytest.raises(OperationalError):
        await store_pending(world.engine, ROME["text"])
    rome = _rome(world)
    assert await link_memory(world.engine, rome.id) is LinkOutcome.UNINDEXED
