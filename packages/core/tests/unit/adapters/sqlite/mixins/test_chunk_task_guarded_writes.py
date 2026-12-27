# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A completed chunk keeps its entities: late failures and requeues are refused.

The finalizer reads completed rows only. A second delivery of a chunk (a crash
re-delivery, a recovery pass) that failed after the first had finished wrote
``failed`` or ``queued`` over the completed row, and its entities were gone.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import ChunkExtractionJob, ChunkExtractionTask


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)), checkfirst=True)
    a = SqliteAdapter(str(db_path), database_name="test")
    a.connect()
    a.create_source(
        {
            "id": "src",
            "database_name": "test",
            "filename": "a.pdf",
            "filepath": "/tmp/a.pdf",
            "file_type": "pdf",
            "file_size": 1,
            "content_hash": "h",
            "status": "extracting",
        }
    )
    with a.transaction():
        a.session.add(
            ChunkExtractionJob(id="job", database_name="test", source_id="src", status="running")
        )
    with a.transaction():
        for tid, status in (("done", "completed"), ("live", "running")):
            a.session.add(
                ChunkExtractionTask(
                    id=tid,
                    database_name="test",
                    job_id="job",
                    chunk_index=0 if tid == "done" else 1,
                    status=status,
                    raw_entities=[{"name": "Pierre"}],
                )
            )
    yield a
    a.disconnect()


def test_a_late_error_leaves_a_completed_chunk_alone(adapter: SqliteAdapter) -> None:
    assert adapter.fail_chunk_task("done", "late", "TimeoutError", attempt=0) == 0

    row = adapter.get_chunk_task("done")
    assert row is not None
    assert (row["status"], row["error_message"], row["retry_count"]) == ("completed", None, 0)
    assert row["raw_entities"] == [{"name": "Pierre"}]


def test_a_running_chunk_fails(adapter: SqliteAdapter) -> None:
    assert adapter.fail_chunk_task("live", "boom", "ValueError", attempt=0) == 1

    row = adapter.get_chunk_task("live")
    assert row is not None
    assert (row["status"], row["error_message"], row["retry_count"]) == ("failed", "boom", 1)


def test_an_unknown_chunk_is_not_counted_as_failed(adapter: SqliteAdapter) -> None:
    assert adapter.fail_chunk_task("gone", "boom", attempt=0) == 0


def test_a_completed_chunk_is_not_requeued(adapter: SqliteAdapter) -> None:
    assert adapter.requeue_chunk_task("done", attempt=0, error_message="cancelled") == 0
    row = adapter.get_chunk_task("done")
    assert row is not None and row["status"] == "completed"


def test_one_attempt_is_requeued_once(adapter: SqliteAdapter) -> None:
    updates = {"decode_fallback": {"step": 1}}
    assert adapter.requeue_chunk_task("live", attempt=0, error_message="r1", updates=updates) == 1
    assert adapter.requeue_chunk_task("live", attempt=0, error_message="r1") == 0

    row = adapter.get_chunk_task("live")
    assert row is not None
    assert (row["status"], row["retry_count"], row["queue_task_id"]) == ("queued", 1, None)
    assert row["decode_fallback"] == {"step": 1}


def test_one_attempt_fails_once(adapter: SqliteAdapter) -> None:
    """Two deliveries of one attempt that both fail count one failed chunk."""
    assert [adapter.fail_chunk_task("live", "boom", attempt=0) for _ in range(2)] == [1, 0]

    row = adapter.get_chunk_task("live")
    assert row is not None and row["retry_count"] == 1


def test_a_late_failure_leaves_a_requeued_chunk_queued(adapter: SqliteAdapter) -> None:
    assert adapter.requeue_chunk_task("live", attempt=0, error_message="r1") == 1
    assert adapter.fail_chunk_task("live", "late", attempt=0) == 0

    row = adapter.get_chunk_task("live")
    assert row is not None
    assert (row["status"], row["retry_count"]) == ("queued", 1)
