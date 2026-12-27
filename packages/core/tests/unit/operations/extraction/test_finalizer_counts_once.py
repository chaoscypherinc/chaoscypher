# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The queue's finalize writes the source's counters once, after the result is stored.

A finalize that fails or is cancelled is put back on the queue and runs again
whole, so what an unstored run counted would be counted twice.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from chaoscypher_core.operations.extraction import extraction_finalizer
from chaoscypher_core.settings import EngineSettings


def _adapter() -> MagicMock:
    """One completed chunk: a repeated name, and a relationship to nowhere."""
    adapter = MagicMock()
    adapter.get_extraction_job.return_value = {"detected_domain": None, "forced_domain": None}
    adapter.get_chunk_tasks_by_job.return_value = [{"id": "t1", "status": "completed"}]
    adapter.get_completed_chunk_results.return_value = [
        {
            "id": "t1",
            "chunk_index": 0,
            "raw_entities": [
                {"name": name, "type": kind, "confidence": 0.9, "sent_ref": "S1"}
                for name, kind in (
                    ("Napoleon", "Person"),
                    ("Napoleon", "Person"),
                    ("Moscow", "Place"),
                )
            ],
            "raw_relationships": [
                {"source": 0, "target": 9, "type": "occupied", "confidence": 0.9, "sent_ref": "S1"}
            ],
        }
    ]
    adapter.get_chunks_for_extraction.return_value = []
    adapter.compute_llm_summary.return_value = None
    adapter.get_file.return_value = {"filename": "doc.txt", "chunk_count": 1}
    return adapter


@pytest.mark.asyncio
async def test_a_finalize_tried_again_counts_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first run fails while storing the result; only the second one counts."""
    down = MagicMock(batch_embed=AsyncMock(side_effect=RuntimeError("embedder down")))
    monkeypatch.setattr("chaoscypher_core.repo_factories.get_embedding_service", lambda: down)
    no_vectors = AsyncMock(return_value=None)
    monkeypatch.setattr(extraction_finalizer, "_ensure_chunk_embeddings", no_vectors)
    monkeypatch.setattr(extraction_finalizer, "_queue_commit_phase", AsyncMock())
    monkeypatch.setattr(extraction_finalizer, "trigger_next_waiting_extraction", AsyncMock())
    adapter = _adapter()

    async def _finalize() -> dict[str, Any]:
        return await extraction_finalizer._finalize_extraction_inner(
            graph_repository=MagicMock(),
            llm_service=MagicMock(),
            chunk_extraction_service=MagicMock(),
            adapter=adapter,
            data={},
            job_id="job-1",
            source_id="src-1",
            database_name="default",
            generate_embeddings=False,
            settings=MagicMock(),
            engine_settings=EngineSettings(),
        )

    adapter.complete_extraction.side_effect = RuntimeError("disk")
    with pytest.raises(RuntimeError, match="disk"):
        await _finalize()
    adapter.increment_source_counter.assert_not_called()

    adapter.complete_extraction.side_effect = None
    assert (await _finalize())["success"] is True
    calls = adapter.increment_source_counter.call_args_list
    assert sorted((c.kwargs["column"], c.kwargs["n"]) for c in calls) == [
        ("aggregator_relationships_dropped", 1),
        ("dedup_entities_merged", 1),
        ("semantic_dedup_fallbacks", 1),
    ]
