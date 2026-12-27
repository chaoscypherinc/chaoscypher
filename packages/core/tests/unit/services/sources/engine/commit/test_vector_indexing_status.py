# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Workstream 10 - Vector search visibility status transitions.

The commit pipeline owns three transitions on ``SourceRow``:

* ``pending`` is the post-upload default; commit confirms it at the
  start of the post-transaction indexing phase.
* ``indexed`` (with ``vector_indexed_at`` set) when both node and
  chunk vector writes succeed.
* ``degraded`` when an indexing call raises and ``_enqueue_search_retry``
  defers the work to the orphan-sweep worker.

Retry exhaustion (sweep worker reaches ``max_attempts``) flips the
status from ``degraded`` to ``failed``; that path is exercised in
``packages/neuron/tests/unit/test_search_sweep.py``.
"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING
from unittest.mock import patch

import numpy as np
import pytest

from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_core.models import SourceStatus
from tests.unit.services.sources.commit_wiring import VECTOR_DIM, commit_service_on


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter


def _seed_extracted_source(adapter: SqliteAdapter, source_id: str) -> None:
    """Seed an EXTRACTED source row with no entities (commit_empty path)."""
    adapter.create_source(
        {
            "id": source_id,
            "database_name": adapter.database_name,
            "filename": "vec_status.md",
            "filepath": "/tmp/vec_status.md",
            "file_type": "markdown",
            "file_size": 99,
            "content_hash": f"hash-{source_id}",
            "status": SourceStatus.EXTRACTED.value,
        }
    )
    adapter.complete_extraction(
        source_id=source_id,
        entities=[],
        relationships=[],
        forced_domain=None,
        detected_domain=None,
    )


def _seed_embedded_chunk(
    adapter: SqliteAdapter, source_id: str, index: int, dim: int = VECTOR_DIM
) -> str:
    """One chunk with a stored vector of ``dim`` numbers; its id."""
    chunk_id = f"{source_id}-c{index}"
    vector = np.eye(1, dim, index % dim, dtype=np.float32)[0]
    adapter.create_chunk(
        {
            "id": chunk_id,
            "database_name": adapter.database_name,
            "source_id": source_id,
            "chunk_index": index,
            "content": f"chunk {index}",
            "status": "indexed",
            "embedding": base64.b64encode(vector.tobytes()),
        }
    )
    return chunk_id


_EMPTY_COMMIT_DATA: dict[str, object] = {
    "entities": [],
    "relationships": [],
    "create_templates": False,
    "suggested_templates": [],
    "suggested_edge_templates": [],
}


@pytest.mark.asyncio
async def test_commit_marks_indexed_on_success(
    adapter_with_default_templates: SqliteAdapter,
) -> None:
    """A clean commit ends with status='indexed' and vector_indexed_at set."""
    adapter = adapter_with_default_templates
    source_id = "src_vec_indexed"

    _seed_extracted_source(adapter, source_id)
    service = commit_service_on(adapter)

    await service.commit(
        file_id=source_id,
        commit_data=_EMPTY_COMMIT_DATA,
        file_info={"id": source_id, "database_name": adapter.database_name},
    )

    assert adapter.session is not None
    adapter.session.expire_all()
    row = adapter.session.get(SourceRow, source_id)
    assert row is not None
    assert row.vector_indexing_status == "indexed", (
        f"expected 'indexed' after successful commit, got {row.vector_indexing_status!r}"
    )
    assert row.vector_indexed_at is not None, (
        "vector_indexed_at must be timestamped on indexing success"
    )


@pytest.mark.asyncio
async def test_commit_indexes_every_chunk_past_one_page(
    adapter_with_default_templates: SqliteAdapter,
) -> None:
    """A source with more chunks than one read page gets every vector indexed."""
    adapter = adapter_with_default_templates
    source_id = "src_vec_pages"
    _seed_extracted_source(adapter, source_id)
    for index in range(3):
        _seed_embedded_chunk(adapter, source_id, index)
    service = commit_service_on(adapter)
    service.settings.batching.chunk_fetch_limit = 2

    await service.commit(
        file_id=source_id,
        commit_data=_EMPTY_COMMIT_DATA,
        file_info={"id": source_id, "database_name": adapter.database_name},
    )

    assert service.search_repository.count_vectors("chunk") == 3


@pytest.mark.asyncio
async def test_commit_queues_a_chunk_of_another_dimension_with_its_text(
    adapter_with_default_templates: SqliteAdapter,
) -> None:
    """A stored vector the index cannot take is queued for re-embedding, not lost."""
    adapter = adapter_with_default_templates
    source_id = "src_vec_dims"
    _seed_extracted_source(adapter, source_id)
    _seed_embedded_chunk(adapter, source_id, 0)
    odd = _seed_embedded_chunk(adapter, source_id, 1, dim=VECTOR_DIM + 1)
    service = commit_service_on(adapter)

    with patch.object(service.search_repository, "schedule_reindex") as queued:
        await service.commit(
            file_id=source_id,
            commit_data=_EMPTY_COMMIT_DATA,
            file_info={"id": source_id, "database_name": adapter.database_name},
        )

    queued.assert_called_once_with(f"chunk:{odd}", "chunk 1", "chunk")
    assert service.search_repository.count_vectors("chunk") == 1


@pytest.mark.asyncio
async def test_commit_marks_degraded_on_indexing_failure(
    adapter_with_default_templates: SqliteAdapter,
) -> None:
    """A vector-indexing failure leaves status='degraded' (retry queued)."""
    adapter = adapter_with_default_templates
    source_id = "src_vec_degraded"

    _seed_extracted_source(adapter, source_id)
    service = commit_service_on(adapter)

    # Force the post-transaction chunk indexing to blow up so the commit
    # path lands in the _enqueue_search_retry branch.
    with patch.object(
        service,
        "_index_chunks_to_vector_search",
        side_effect=RuntimeError("vec exploded"),
    ):
        await service.commit(
            file_id=source_id,
            commit_data=_EMPTY_COMMIT_DATA,
            file_info={"id": source_id, "database_name": adapter.database_name},
        )

    assert adapter.session is not None
    adapter.session.expire_all()
    row = adapter.session.get(SourceRow, source_id)
    assert row is not None
    assert row.vector_indexing_status == "degraded", (
        f"expected 'degraded' after retry-queued failure, got {row.vector_indexing_status!r}"
    )
    assert row.vector_indexed_at is None, (
        "vector_indexed_at must remain unset until a successful index lands"
    )


@pytest.mark.asyncio
async def test_retry_exhausted_marks_failed(
    adapter_with_default_templates: SqliteAdapter,
) -> None:
    """The ``mark_search_indexing_failed`` helper flips status to 'failed'."""
    from chaoscypher_core.services.quality.counters import (
        mark_search_indexing_failed,
    )

    adapter = adapter_with_default_templates
    source_id = "src_vec_failed"

    _seed_extracted_source(adapter, source_id)
    service = commit_service_on(adapter)

    # First land in degraded via a real indexing failure on commit.
    with patch.object(
        service,
        "_index_chunks_to_vector_search",
        side_effect=RuntimeError("vec exploded"),
    ):
        await service.commit(
            file_id=source_id,
            commit_data=_EMPTY_COMMIT_DATA,
            file_info={"id": source_id, "database_name": adapter.database_name},
        )

    assert adapter.session is not None
    adapter.session.expire_all()
    row = adapter.session.get(SourceRow, source_id)
    assert row is not None
    assert row.vector_indexing_status == "degraded"

    # Now exhaust retries — this is what the search-sweep worker does
    # when an entry crosses ``max_attempts``.
    mark_search_indexing_failed(
        adapter=adapter,
        source_id=source_id,
        database_name=adapter.database_name,
    )

    adapter.session.expire_all()
    row = adapter.session.get(SourceRow, source_id)
    assert row is not None
    assert row.vector_indexing_status == "failed", (
        f"expected 'failed' after retry exhaustion, got {row.vector_indexing_status!r}"
    )


@pytest.mark.asyncio
async def test_failed_retry_enqueue_still_marks_degraded(
    adapter_with_default_templates: SqliteAdapter,
) -> None:
    """An exception inside _enqueue_search_retry must not escape the commit.

    The enqueue opens a fresh transaction right after a rollback, under the
    same lock contention that just broke indexing. Unguarded, its exception
    escaped _commit_impl AFTER commit_complete was already set — the
    DbLockRetryPolicy retry then hit the commit_complete early-return, so
    the source was left stuck at vector_indexing_status='pending' with no
    retry row, no degraded badge, and no path to recovery.
    """
    adapter = adapter_with_default_templates
    source_id = "src_vec_enqueue_fails"

    _seed_extracted_source(adapter, source_id)
    service = commit_service_on(adapter)

    with (
        patch.object(
            service,
            "_index_chunks_to_vector_search",
            side_effect=RuntimeError("vec exploded"),
        ),
        patch.object(
            service,
            "_enqueue_search_retry",
            side_effect=RuntimeError("database is locked"),
        ),
    ):
        # Must not raise — the enqueue failure is contained.
        await service.commit(
            file_id=source_id,
            commit_data=_EMPTY_COMMIT_DATA,
            file_info={"id": source_id, "database_name": adapter.database_name},
        )

    assert adapter.session is not None
    adapter.session.expire_all()
    row = adapter.session.get(SourceRow, source_id)
    assert row is not None
    assert row.vector_indexing_status == "degraded", (
        f"expected 'degraded' even when the retry enqueue itself fails, "
        f"got {row.vector_indexing_status!r}"
    )
