# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``GET /sources/{id}/extraction`` declares every field it answers with.

The running chunk reached the page only because its model let undeclared
fields through, so the generated client did not know them; and a ``timing``
block was declared that nothing ever filled. Driven by the real adapter and
service, so a field added to either shows here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_cortex.features.sources.models import ExtractionStatusResponse, RunningChunkTask
from chaoscypher_cortex.features.sources.service import SourceService


if TYPE_CHECKING:
    from pathlib import Path


def test_a_running_extraction_fills_exactly_the_declared_fields(tmp_path: Path) -> None:
    """With a chunk running, answer and model name the same fields."""
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(db_path), checkfirst=True)
    adapter = SqliteAdapter(str(db_path), database_name="default")
    adapter.connect()
    try:
        adapter.create_source(
            {
                "id": "src-1",
                "database_name": "default",
                "filename": "a.txt",
                "filepath": "a.txt",
                "file_type": "txt",
                "file_size": 1,
                "content_hash": "h",
                "status": "extracting",
                "current_extraction_job_id": "job-1",
            }
        )
        adapter.create_extraction_job(job_id="job-1", source_id="src-1", database_name="default")
        adapter.create_chunk_task(
            task_id="task-1",
            job_id="job-1",
            database_name="default",
            chunk_index=0,
            small_chunk_ids=["c0"],
        )
        adapter.start_chunk_task("task-1")
        service = SourceService(
            engine_service=MagicMock(),
            database_name="default",
            settings=MagicMock(),
            storage_adapter=adapter,
        )

        status = service.get_extraction_status("src-1")
    finally:
        adapter.disconnect()

    assert set(status["current_chunk"]) == set(RunningChunkTask.model_fields)
    # `message` is only for a source without a job.
    assert set(status) == set(ExtractionStatusResponse.model_fields) - {"message"}
    assert ExtractionStatusResponse(**status).current_chunk is not None
