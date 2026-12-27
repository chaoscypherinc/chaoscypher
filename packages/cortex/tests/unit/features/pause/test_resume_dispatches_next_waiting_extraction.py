# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A resume queues the next source that waits for the extraction slot.

A waiter has no queue task, only its place in line, and the reconciler leaves
an indexed source alone when its ``auto_analyze`` is off. When the last release
of the slot fell in a pause, nothing queued the waiter after the resume.
"""

from collections.abc import Generator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.services.sources.recovery import SourceRecovery
from chaoscypher_cortex.features.pause.repository import PauseRepository
from chaoscypher_cortex.features.pause.service import PauseService


_QUEUE = "chaoscypher_core.operations.queue_utils.queue_import_analysis"


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)), checkfirst=True)
    a = SqliteAdapter(str(db_path), database_name="test")
    a.connect()
    yield a
    a.disconnect()


def _paused_waiter(adapter: SqliteAdapter, *, auto_analyze: bool) -> None:
    adapter.create_source(
        {
            "id": "a",
            "database_name": "test",
            "filename": "a.pdf",
            "filepath": "/tmp/a.pdf",
            "file_type": "pdf",
            "file_size": 1,
            "content_hash": "a",
            "status": "indexed",
            "auto_analyze": auto_analyze,
        }
    )
    adapter.mark_extraction_waiting("a", {"analysis_depth": "quick"})


def _service(adapter: SqliteAdapter, queue_client: MagicMock) -> PauseService:
    return PauseService(
        repository=PauseRepository(adapter=adapter),
        source_recovery=SourceRecovery(adapter=adapter, queue_client=queue_client),
        adapter=adapter,
        settings=MagicMock(current_database="test"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["source", "sources", "system"])
async def test_a_resume_queues_the_waiting_source(adapter: SqliteAdapter, scope: str) -> None:
    _paused_waiter(adapter, auto_analyze=False)
    service = _service(adapter, MagicMock())
    with patch(_QUEUE, new=AsyncMock()) as queue:
        if scope == "source":
            await service.pause_source(source_id="a", database_name="test", reason=None)
            await service.resume_source(source_id="a", database_name="test")
        elif scope == "sources":
            await service.pause_sources(source_ids=["a"], database_name="test", reason=None)
            await service.resume_sources(source_ids=["a"], database_name="test")
        else:
            await service.pause_system(reason=None)
            await service.resume_system()

    assert [c.kwargs["file_id"] for c in queue.await_args_list] == ["a"]


@pytest.mark.asyncio
async def test_a_resumed_source_is_queued_once(adapter: SqliteAdapter) -> None:
    """The recovery of the same resume sees the task and queues no second one."""
    _paused_waiter(adapter, auto_analyze=True)
    client = MagicMock(enqueue=AsyncMock())
    service = _service(adapter, client)
    await service.pause_source(source_id="a", database_name="test", reason=None)
    with patch(_QUEUE, new=AsyncMock()) as queue:
        client.task_exists_for_source = AsyncMock(side_effect=lambda **_: queue.await_count > 0)
        await service.resume_source(source_id="a", database_name="test")

    assert queue.await_count == 1
    client.enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_resume_succeeds_when_the_next_source_cannot_be_queued(
    adapter: SqliteAdapter,
) -> None:
    _paused_waiter(adapter, auto_analyze=False)
    service = _service(adapter, MagicMock())
    await service.pause_system(reason=None)
    with patch(_QUEUE, new=AsyncMock(side_effect=ConnectionError("queue away"))):
        await service.resume_system()

    assert adapter.get_oldest_waiting_extraction("test") is not None
