# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A pass over its time limit is warned about and waited for; nothing closes its session.

A loop that gave the pass up closed the session under it. The event loop then stood
still until the running statement ended, a second pass ran beside the first, and the
search sweep deleted the entry of a node whose index write had been rolled back: the
source counted as indexed with nothing indexed.

Real adapter, real session, real database file.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import text
from sqlmodel import SQLModel
from structlog.testing import capture_logs

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import (
    GraphNode,
    GraphTemplate,
    PendingSearchIndex,
    SourceRow,
)
from chaoscypher_core.adapters.sqlite.repos.search import SearchRepository
from chaoscypher_core.app_config import get_settings
from chaoscypher_core.testing.waiting import WAIT_SECONDS, SlowSyncCall
from chaoscypher_neuron import background_pass
from chaoscypher_neuron.search_sweep import _search_sweep_loop
from chaoscypher_neuron.worker import _orphan_files_cleanup_loop, _orphan_task_cleanup_loop


LIMIT = 0.3  # above what a pass that does not hold takes


class _World:
    """The database, and work that stays inside a statement the first time it runs."""

    def __init__(self, tmp_path: Path) -> None:
        engine = get_engine(str(tmp_path / "app.db"))
        SQLModel.metadata.create_all(engine, checkfirst=True)
        self.tmp_path = tmp_path
        self.adapter = SqliteAdapter(str(tmp_path / "app.db"), database_name="default")
        self.adapter.connect()
        self.search = SearchRepository(engine, vector_dim=4)
        self.release = threading.Event()
        self.held = threading.Event()
        self.running = 0
        self.most_at_once = 0
        self.calls = 0
        self.finished = 0

    def hold(self, session: Any) -> None:
        """Hold the pass the first time, until ``release``; the session must live after it."""
        self.calls += 1
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        try:
            session.exec(text("SELECT 1")).all()
            if self.calls == 1:
                self.held.set()
                self.release.wait(60)
            session.exec(text("SELECT 1")).all()
            self.finished += 1
        finally:
            self.running -= 1

    def work(self, *_: Any, **__: Any) -> int:
        self.hold(self.adapter.session)
        return 0

    def seed_pending_nodes(self, *node_ids: str) -> None:
        session = self.adapter.session
        session.add(
            SourceRow(
                id="book",
                database_name="default",
                filename="book.txt",
                filepath="book.txt",
                file_type="text",
                file_size=10,
                content_hash="hash-book",
                status="indexed",
                vector_indexing_status="degraded",
            )
        )
        session.add(
            GraphTemplate(id="t", database_name="default", name="Test", template_type="node")
        )
        session.commit()
        for node_id in node_ids:
            session.add(
                GraphNode(
                    id=node_id,
                    database_name="default",
                    graph_name="knowledge",
                    template_id="t",
                    label=node_id,
                )
            )
            session.add(
                PendingSearchIndex(
                    id=f"node:{node_id}", kind="node", item_id=node_id, source_id="book", attempts=0
                )
            )
        session.commit()

    def hold_index_writes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Each index write runs, then holds before the sweep commits it."""
        real = self.search.index_node

        def index_node(node: Any, *, session: Any) -> None:
            real(node, session=session)
            self.hold(session)

        monkeypatch.setattr(self.search, "index_node", index_node)

    def state(self) -> tuple[set[str], set[str], str]:
        """The nodes still pending, the nodes indexed, the source's search status."""
        # a plain connection: the engine's own waits for the writer when it opens one
        with contextlib.closing(sqlite3.connect(self.tmp_path / "app.db")) as conn:
            pending = {r[0] for r in conn.execute("SELECT item_id FROM pending_search_index")}
            indexed = {r[0] for r in conn.execute("SELECT node_id FROM fulltext_content")}
            ((status,),) = conn.execute("SELECT vector_indexing_status FROM sources")
        return pending, indexed, status


@pytest.fixture
def world(tmp_path: Path) -> Iterator[_World]:
    get_settings()  # the first read is slow: not in a pass's time
    world = _World(tmp_path)
    yield world
    world.release.set()
    world.adapter.disconnect()


def _task_cleanup(world: _World, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(world.adapter, "cleanup_orphaned_chunk_tasks", world.work)
    return _orphan_task_cleanup_loop(
        adapter=world.adapter,
        retention_days=7,
        interval_seconds=0.01,  # type: ignore[arg-type]
        pass_timeout_seconds=LIMIT,
    )


def _files_cleanup(world: _World, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(
        "chaoscypher_core.services.sources.orphan_files.cleanup_orphan_source_files", world.work
    )
    return _orphan_files_cleanup_loop(
        adapter=world.adapter,
        staging_dir=world.tmp_path,
        data_dir=world.tmp_path,
        database_name="default",
        retention_days=1,
        interval_seconds=0.01,  # type: ignore[arg-type]
        pass_timeout_seconds=LIMIT,  # type: ignore[arg-type]
    )


def _search_sweep(world: _World, monkeypatch: pytest.MonkeyPatch) -> Any:
    world.seed_pending_nodes("anna", "pierre")
    world.hold_index_writes(monkeypatch)
    return _search_sweep_loop(
        adapter=world.adapter,
        search_repo=world.search,
        interval_seconds=0.01,  # type: ignore[arg-type]
        max_attempts=5,
        pass_timeout_seconds=LIMIT,
    )


LOOPS = pytest.mark.parametrize("make_loop", [_task_cleanup, _files_cleanup, _search_sweep])


def _over_time(logs: list[Any]) -> int:
    """How many warnings of a pass over its limit are in ``logs``."""
    return [entry["event"] for entry in logs].count("background_pass_over_time")


async def _until(ready: Callable[[], bool]) -> None:
    async with asyncio.timeout(WAIT_SECONDS):
        while not ready():  # noqa: ASYNC110 - set in a thread, or read from the database
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
@LOOPS
async def test_a_pass_over_its_limit_is_waited_for_alone(
    world: _World, monkeypatch: pytest.MonkeyPatch, make_loop: Callable[..., Any]
) -> None:
    """No second pass starts, one warning; then the loop goes on."""
    with capture_logs() as logs:
        task = asyncio.create_task(make_loop(world, monkeypatch))
        await _until(lambda: _over_time(logs) > 0 and world.held.is_set())
        await asyncio.sleep(LIMIT)
        assert world.calls == 1
        assert _over_time(logs) == 1
        world.release.set()
        await _until(lambda: world.finished >= 2)
        task.cancel()
        await task
    assert world.most_at_once == 1
    assert not [entry for entry in logs if entry["event"].endswith("_loop_error")]


@pytest.mark.asyncio
async def test_a_statement_over_the_limit_leaves_the_event_loop_free(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session is not closed under the statement, which would wait for its end on the loop.

    The statement ends when the loop says so: a loop that stood still never says it.
    """
    world.seed_pending_nodes("anna")  # a row, or the DELETE has nothing to ask about
    inside = SlowSyncCall(returns=1)

    def long_statement(*, older_than_seconds: int) -> int:
        session = world.adapter.session
        session.connection().connection.driver_connection.create_function("inside", 0, inside)
        session.exec(text("DELETE FROM graph_templates WHERE inside() = 0"))
        return 0

    loop = _task_cleanup(world, monkeypatch)
    monkeypatch.setattr(world.adapter, "cleanup_orphaned_chunk_tasks", long_statement)
    with capture_logs() as logs:
        task = asyncio.create_task(loop)
        await _until(lambda: _over_time(logs) > 0 and inside.entered.is_set())
        await asyncio.sleep(0.05)  # whatever the loop does about it, it does now
        inside.release.set()
        await _until(lambda: bool(inside.released))
        task.cancel()
        await task
    assert inside.released[0], "the event loop stood still while the statement ran"


@pytest.mark.asyncio
async def test_a_sweep_over_its_limit_ends_after_its_entry_and_loses_nothing(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entry leaves the queue only with its index write; the rest wait for the next pass."""
    loop = _search_sweep(world, monkeypatch)
    states: list[tuple[set[str], set[str], str]] = []
    with capture_logs() as logs:
        task = asyncio.create_task(loop)
        await _until(world.held.is_set)
        await asyncio.sleep(LIMIT * 3)
        states.append(world.state())
        world.release.set()
        await _until(lambda: not world.state()[0])
        task.cancel()
        await task
    states.append(world.state())
    assert states[0] == ({"anna", "pierre"}, set(), "degraded")
    assert states[1] == (set(), {"anna", "pierre"}, "indexed")
    assert "search_sweep_stopped_early" in [entry["event"] for entry in logs]


@pytest.mark.asyncio
@LOOPS
async def test_a_stopping_worker_does_not_wait_for_a_hung_pass(
    world: _World, monkeypatch: pytest.MonkeyPatch, make_loop: Callable[..., Any]
) -> None:
    """The stop ends in bounded time, and the pass left behind still has its session."""
    monkeypatch.setattr(
        background_pass,
        "get_settings",
        lambda: SimpleNamespace(timeouts=SimpleNamespace(background_pass_shutdown=0.1)),
    )
    task = asyncio.create_task(make_loop(world, monkeypatch))
    await _until(world.held.is_set)
    with capture_logs() as logs:
        task.cancel()
        await task
        assert world.finished == 0  # it is still held: the stop did not wait for it
    assert "background_pass_left_running" in [entry["event"] for entry in logs]
    thread = next(t for t in threading.enumerate() if t.name in _PASS_NAMES)
    assert thread.daemon  # it does not hold the process either
    world.release.set()
    await asyncio.to_thread(thread.join, 5)
    assert (world.calls, world.finished) == (1, 1)
    if make_loop is _search_sweep:
        pending, indexed, _ = world.state()
        assert (len(pending), len(indexed)) == (1, 1)
        assert not pending & indexed


@pytest.mark.asyncio
@LOOPS
async def test_a_worker_started_again_does_not_run_beside_a_pass_left_behind(
    world: _World, monkeypatch: pytest.MonkeyPatch, make_loop: Callable[..., Any]
) -> None:
    """The new worker's passes are skipped, with one line, until the old one has ended."""
    monkeypatch.setattr(
        background_pass,
        "get_settings",
        lambda: SimpleNamespace(timeouts=SimpleNamespace(background_pass_shutdown=0.1)),
    )
    first = asyncio.create_task(make_loop(world, monkeypatch))
    await _until(world.held.is_set)
    first.cancel()
    await first
    monkeypatch.setattr(world, "seed_pending_nodes", lambda *_: None)
    with capture_logs() as logs:
        second = asyncio.create_task(make_loop(world, monkeypatch))
        await asyncio.sleep(LIMIT)
        assert world.calls == 1
        world.release.set()
        await _until(lambda: world.finished >= 2)
        second.cancel()
        await second
    assert world.most_at_once == 1
    assert [entry["event"] for entry in logs].count("background_pass_skipped") == 1


@pytest.mark.asyncio
async def test_a_pass_that_never_ends_is_mentioned_every_hour(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(background_pass, "monotonic", lambda: clock[0], raising=False)

    async def one_pass() -> int | None:
        return await background_pass.run_background_pass(
            world.adapter, world.work, name="orphan_task_cleanup", timeout_seconds=60
        )

    async def lines_after(seconds: float) -> int:
        clock[0] += seconds
        with capture_logs() as logs:
            assert await one_pass() is None
        return [entry["event"] for entry in logs].count("background_pass_skipped")

    stuck = asyncio.create_task(one_pass())
    await _until(world.held.is_set)
    assert [await lines_after(s) for s in (0, 300, 3299, 1, 300, 3300)] == [1, 0, 0, 1, 0, 1]
    world.release.set()
    assert await stuck == 0
    assert await one_pass() == 0  # its turn again


_PASS_NAMES = {"search_sweep", "orphan_files_cleanup", "orphan_task_cleanup"}


@pytest.mark.asyncio
async def test_the_file_cleanup_stops_between_two_sources(tmp_path: Path) -> None:
    """Asked to stop, it leaves the remaining directories for the next pass."""
    from chaoscypher_core.services.sources.orphan_files import cleanup_orphan_source_files

    staging = tmp_path / "sources"
    for name in ("a", "b", "c"):
        (staging / name).mkdir(parents=True)
    answers = iter([False, True])
    deleted = cleanup_orphan_source_files(
        staging_dir=staging,
        data_dir=tmp_path,
        adapter=SimpleNamespace(list_source_ids=lambda _name: set()),
        database_name="default",
        retention_seconds=-60,
        should_stop=lambda: next(answers),
    )
    assert deleted == 1
    assert len(list(staging.iterdir())) == 2
