# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Two releases of the extraction slot queue the waiting source once.

A cancel and the job's own end can release the slot together. Both read the
oldest waiter and both queued it, so one source was extracted twice.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.operations.extraction.extraction_finalizer import (
    trigger_next_waiting_extraction,
)
from chaoscypher_core.operations.importing.import_service import (
    ImportOperationsService,
    _try_claim_or_wait,
)


_QUEUE = "chaoscypher_core.operations.queue_utils.queue_import_analysis"


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)), checkfirst=True)
    a = SqliteAdapter(str(db_path), database_name="test")
    a.connect()
    yield a
    a.disconnect()


def _wait(adapter: SqliteAdapter, source_id: str, **columns: object) -> None:
    adapter.create_source(
        {
            "id": source_id,
            "database_name": "test",
            "filename": "a.pdf",
            "filepath": "/tmp/a.pdf",
            "file_type": "pdf",
            "file_size": 1,
            "content_hash": source_id,
            "status": "indexed",
            **columns,
        }
    )
    adapter.mark_extraction_waiting(source_id, {"analysis_depth": "quick"})


@pytest.mark.asyncio
async def test_a_second_release_does_not_queue_the_same_source(adapter: SqliteAdapter) -> None:
    _wait(adapter, "a")
    with patch(_QUEUE, new=AsyncMock()) as queue:
        await trigger_next_waiting_extraction(adapter, "test", MagicMock())
        await trigger_next_waiting_extraction(adapter, "test", MagicMock())

    assert [c.kwargs["file_id"] for c in queue.await_args_list] == ["a"]
    assert queue.await_args.kwargs["analysis_depth"] == "quick"


def test_two_readers_of_one_waiter_only_one_takes_it(adapter: SqliteAdapter) -> None:
    _wait(adapter, "a")
    assert [adapter.take_waiting_extraction("a") for _ in range(2)] == [True, False]


@pytest.mark.asyncio
async def test_a_source_that_could_not_be_queued_waits_on(adapter: SqliteAdapter) -> None:
    _wait(adapter, "a")
    with (
        patch(_QUEUE, new=AsyncMock(side_effect=ConnectionError("queue away"))),
        pytest.raises(ConnectionError),
    ):
        await trigger_next_waiting_extraction(adapter, "test", MagicMock())

    waiting = adapter.get_oldest_waiting_extraction("test")
    assert waiting is not None
    assert waiting["extraction_pending_file_info"] == {"analysis_depth": "quick"}


def _line(adapter: SqliteAdapter) -> list[str]:
    """The waiters in the order they are taken."""
    line = []
    while waiter := adapter.get_oldest_waiting_extraction("test"):
        assert adapter.take_waiting_extraction(waiter["id"])
        line.append(waiter["id"])
    return line


def test_a_source_marked_again_keeps_its_place(adapter: SqliteAdapter) -> None:
    for source_id in ("a", "b", "c"):
        _wait(adapter, source_id)
    adapter.mark_extraction_waiting("a", {"analysis_depth": "full"})

    assert _line(adapter) == ["a", "b", "c"]


async def _take_next(adapter: SqliteAdapter) -> dict[str, Any]:
    """Release the slot once and return what the next analysis task carries."""
    with patch(_QUEUE, new=AsyncMock()) as queue:
        await trigger_next_waiting_extraction(adapter, "test", MagicMock())
    return dict(queue.await_args.kwargs)


@pytest.mark.asyncio
async def test_a_taken_source_that_finds_the_slot_busy_keeps_its_place(
    adapter: SqliteAdapter,
) -> None:
    for source_id in ("a", "b", "c"):
        _wait(adapter, source_id)
    task = await _take_next(adapter)
    _wait(adapter, "busy", status="extracting")

    result = _try_claim_or_wait(
        adapter=adapter,
        file_id=task["file_id"],
        database_name="test",
        analysis_depth=task["analysis_depth"],
        generate_embeddings=task["generate_embeddings"],
        file_info=task["file_info"],
    )

    assert result is not None and result["status"] == "waiting"
    assert _line(adapter) == ["a", "b", "c"]


async def _analysis(adapter: SqliteAdapter, task: dict[str, Any]) -> dict[str, Any]:
    service = ImportOperationsService(
        graph_repository=MagicMock(),
        config_manager=MagicMock(),
        source_manager=MagicMock(),
        trigger_service=MagicMock(),
        llm_service=MagicMock(),
        source_repository=adapter,
        chunking_service=MagicMock(),
        indexing_service=MagicMock(),
    )
    settings = MagicMock(current_database="test")
    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch.object(service, "_resolve_engine_settings"),
    ):
        return await service._import_analysis_handler(
            task_id="this-task",
            data={
                key: task[key]
                for key in ("file_id", "file_info", "analysis_depth", "generate_embeddings")
            },
        )


@pytest.mark.asyncio
async def test_a_taken_source_skipped_by_a_pause_waits_on_in_its_place(
    adapter: SqliteAdapter,
) -> None:
    _wait(adapter, "a", auto_analyze=False)
    _wait(adapter, "b")
    task = await _take_next(adapter)
    adapter.set_system_paused(is_paused=True, reason="test", paused_by="user")

    assert await _analysis(adapter, task) == {"skipped": "paused"}

    adapter.set_system_paused(is_paused=False, reason=None, paused_by=None)
    waiting = adapter.get_oldest_waiting_extraction("test")
    assert waiting is not None and waiting["id"] == "a"
    assert waiting["extraction_pending_file_info"] == {
        "analysis_depth": "quick",
        "generate_embeddings": True,
    }


@pytest.mark.asyncio
async def test_a_pause_puts_no_source_in_line_that_is_past_indexed(adapter: SqliteAdapter) -> None:
    _wait(adapter, "a")
    task = await _take_next(adapter)
    adapter.update_file("a", database_name="test", updates={"status": "extracting"})
    adapter.set_system_paused(is_paused=True, reason="test", paused_by="user")

    assert await _analysis(adapter, task) == {"skipped": "paused"}

    source = adapter.get_source("a", "test")
    assert source is not None and source["extraction_queued_at"] is None


@pytest.mark.asyncio
async def test_a_paused_waiter_keeps_its_place_and_lets_the_next_go(
    adapter: SqliteAdapter,
) -> None:
    _wait(adapter, "paused", is_paused=True)
    _wait(adapter, "next")
    with patch(_QUEUE, new=AsyncMock()) as queue:
        await trigger_next_waiting_extraction(adapter, "test", MagicMock())

    assert [c.kwargs["file_id"] for c in queue.await_args_list] == ["next"]
    paused = adapter.get_source("paused", "test")
    assert paused is not None and paused["extraction_queued_at"] is not None


@pytest.mark.asyncio
async def test_nobody_is_taken_while_the_system_is_paused(adapter: SqliteAdapter) -> None:
    _wait(adapter, "a")
    adapter.set_system_paused(is_paused=True, reason="test", paused_by="user")
    with patch(_QUEUE, new=AsyncMock()) as queue:
        await trigger_next_waiting_extraction(adapter, "test", MagicMock())

    queue.assert_not_awaited()
    assert adapter.get_oldest_waiting_extraction("test") is not None


async def _recover(adapter: SqliteAdapter, *, queued: bool = False) -> AsyncMock:
    """One recovery pass; ``queued`` says whether the source has a live task."""
    from chaoscypher_core.services.sources.recovery import SourceRecovery

    queue = AsyncMock()
    queue.task_exists_for_source = AsyncMock(return_value=queued)
    recovery = SourceRecovery(adapter=adapter, queue_client=queue, stalled_threshold_seconds=0)
    await recovery.reconcile_database("test")
    return queue


@pytest.mark.asyncio
async def test_a_source_taken_by_a_killed_worker_is_queued_again(adapter: SqliteAdapter) -> None:
    """Killed between the take and the queue, and the user turned auto-analysis off."""
    _wait(adapter, "a", auto_analyze=False)
    assert adapter.take_waiting_extraction("a")

    (await _recover(adapter, queued=True)).enqueue.assert_not_awaited()
    queue = await _recover(adapter)

    call = queue.enqueue.await_args.kwargs
    assert (call["operation"], call["data"]["file_id"]) == ("import_analysis", "a")
    assert call["data"]["analysis_depth"] == "quick"
    (await _recover(adapter)).enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_source_recovery_queues_again_keeps_its_place(adapter: SqliteAdapter) -> None:
    for source_id in ("a", "b"):
        _wait(adapter, source_id)
    assert adapter.take_waiting_extraction("a")
    _wait(adapter, "busy", status="extracting")

    sent = [call.kwargs["data"] for call in (await _recover(adapter)).enqueue.await_args_list]
    task = next(data for data in sent if data["file_id"] == "a")
    assert (await _analysis(adapter, task))["status"] == "waiting"

    assert _line(adapter) == ["a", "b"]


@pytest.mark.asyncio
async def test_a_queued_source_is_no_lost_one(adapter: SqliteAdapter) -> None:
    _wait(adapter, "a", auto_analyze=False)
    await _take_next(adapter)
    (await _recover(adapter)).enqueue.assert_not_awaited()


def _abort_then_retry(adapter: SqliteAdapter) -> None:
    adapter.abort_processing("a", "extraction", "stopped by the user")
    adapter.update_file("a", database_name="test", updates={"status": "indexed"})


def _exhausted_then_retry(adapter: SqliteAdapter) -> None:
    adapter.mark_source_exhausted(source_id="a", database_name="test", error_message="x")
    adapter.reset_for_retry("a", "test", "indexed")


def _indexed_again(adapter: SqliteAdapter) -> None:
    adapter.start_indexing("a")
    adapter.complete_indexing("a", 1, "m", 3)


def _extracted_over_mcp_then_released(adapter: SqliteAdapter) -> None:
    indexed, mcp = "indexed", "mcp_extracting"
    assert adapter.transition_source_status("a", indexed, mcp, database_name="test")
    adapter.start_extraction("a")
    adapter.update_source("a", {"status": mcp})
    assert adapter.transition_source_status("a", mcp, indexed, database_name="test")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ends",
    [
        lambda adapter: adapter.cancel_extraction("a"),
        lambda adapter: adapter.reset_to_indexed_for_re_extract("a"),
        lambda adapter: adapter.reset_for_re_extraction(source_id="a", database_name="test"),
        _abort_then_retry,
        _exhausted_then_retry,
        _indexed_again,
        _extracted_over_mcp_then_released,
    ],
    ids=["cancel", "re-extract", "re-extract-committed", "abort", "retry", "reindex", "mcp"],
)
async def test_recovery_starts_no_extraction_that_was_ended(
    adapter: SqliteAdapter, ends: Callable[[SqliteAdapter], None]
) -> None:
    """The mark of a taken waiter outlived what the user did next."""
    _wait(adapter, "a", auto_analyze=False)
    assert adapter.take_waiting_extraction("a")

    ends(adapter)

    source = adapter.get_source("a", "test")
    assert source is not None and source["status"] == "indexed"
    (await _recover(adapter)).enqueue.assert_not_awaited()


def test_clearing_a_taken_source_leaves_one_that_waits_again(adapter: SqliteAdapter) -> None:
    _wait(adapter, "a")
    adapter.clear_taken_extraction("a")
    waiting = adapter.get_oldest_waiting_extraction("test")
    assert waiting is not None and waiting["extraction_pending_file_info"]


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [True, False])
async def test_a_second_analysis_leaves_a_running_extraction_alone(
    adapter: SqliteAdapter, live: bool
) -> None:
    """It claimed the slot again and queued every waiting chunk a second time."""
    _wait(adapter, "a", status="extracting")
    task = {"file_id": "a", "file_info": {}, "analysis_depth": "full", "generate_embeddings": True}
    exists = AsyncMock(return_value=live)
    claim = MagicMock(return_value={"status": "claimed"})
    module = "chaoscypher_core.operations.importing.import_service"
    with (
        patch(f"{module}.queue_client.task_exists_for_source", exists),
        patch(f"{module}._try_claim_or_wait", claim),
    ):
        result = await _analysis(adapter, task)

    # With no other task alive this one resumes what a crash left.
    skipped = {"skipped": "already_extracting", "file_id": "a"}
    assert result == (skipped if live else {"status": "claimed"})
    assert claim.called is not live
    assert exists.await_args.kwargs["except_task_id"] == "this-task"
    assert live or claim.call_args.kwargs["resume"] is True


@pytest.mark.asyncio
async def test_two_processes_do_not_both_claim_one_source(
    adapter: SqliteAdapter, tmp_path: Path
) -> None:
    """The other one claims it after this one read the row and before its claim."""
    _wait(adapter, "a")
    adapter.clear_extraction_waiting("a")
    task = {"file_id": "a", "file_info": {}, "analysis_depth": "full", "generate_embeddings": True}
    other = SqliteAdapter(str(tmp_path / "app.db"), database_name="test")
    other.connect()
    real = adapter.try_claim_extraction

    def beaten(*args: Any, **kwargs: Any) -> bool:
        assert other.try_claim_extraction("a", "test")
        return real(*args, **kwargs)

    try:
        with patch.object(adapter, "try_claim_extraction", beaten):
            result = await _analysis(adapter, task)
    finally:
        other.disconnect()

    assert result == {"skipped": "already_extracting", "file_id": "a"}
    assert _line(adapter) == []
    # What a crash cut off can still be claimed again.
    assert adapter.try_claim_extraction("a", "test", resume=True)
