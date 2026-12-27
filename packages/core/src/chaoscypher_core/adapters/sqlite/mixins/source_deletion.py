# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Source Deletion Orchestrator Mixin for SqliteAdapter.

Coordinates the cross-table cascade that must run when a source is
deleted. Each owning mixin exposes a ``delete_*_for_source(source_id)``
method that deletes only the rows it owns; this orchestrator fans out
to them in FK-safe order and finally removes the ``SourceRow`` itself.

All sibling deletes run through ``_maybe_commit()`` so a surrounding
``adapter.transaction()`` keeps the whole cascade atomic — individual
siblings flush but never commit mid-cascade.
"""

from typing import TYPE_CHECKING, cast

import structlog

from chaoscypher_core.adapters.sqlite.erasure import owe
from chaoscypher_core.adapters.sqlite.mixin_base import SqliteMixinBase
from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_core.adapters.sqlite.repos.graph_snapshot import GraphSnapshotRepository
from chaoscypher_core.models import MEMORY_SOURCE_TYPE


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter

logger = structlog.get_logger(__name__)


class SourceDeletionMixin(SqliteMixinBase):
    """Orchestrator for the source deletion cascade.

    Calls each owning mixin's ``delete_*_for_source`` method in FK-safe
    order, then deletes the ``SourceRow`` itself. Runs inside a single
    ``_maybe_commit()`` boundary so the cascade is atomic when wrapped
    in ``adapter.transaction()``.
    """

    def delete_source_db(self, source_id: str, database_name: str = "") -> bool:
        """SQL cascade delete of source and all related rows.

        Does NOT delete disk files — caller is responsible for files
        so they can be deleted outside the transaction boundary.

        Uses ``_maybe_commit()`` so it participates in enclosing
        ``adapter.transaction()`` contexts.

        Cascade order (respects FK constraints):
        1. SourceCitation + RelationshipCitation (owned by SourceCitationsMixin)
        2. DocumentChunk (owned by SourceChunksMixin)
        3. SourceTagAssignment (owned by SourceTagsMixin)
        4. SourceEntityEmbedding (owned by SourceIndexingMixin)
        5. ChunkExtractionTask (owned by SourceChunkTasksMixin — child of jobs)
        6. ChunkExtractionJob (owned by SourceExtractionJobsMixin)
        7. What it said in edges held to be drawn again (owned by the graph repository)
        8. SourceRow itself (owned by SourcesMixin)

        With a memory go the stored graph snapshot, which lists node names, and a
        record that its words are still to be cleared from the file (:func:`owe`).

        Args:
            source_id: ID of the source to delete
            database_name: Database name for the source

        Returns:
            True if source was deleted, False if not found or wrong database

        """
        self._ensure_connected()
        source = self.session.get(SourceRow, source_id)
        if not source or source.database_name != database_name:
            return False

        logger.info("deleting_source_db_cascade", source_id=source_id)

        # Fan out to owning mixins — each flushes but defers commit when
        # inside an adapter.transaction() boundary.
        self.delete_citations_for_source(source_id)  # type: ignore[attr-defined]
        self.delete_chunks_for_source(source_id)  # type: ignore[attr-defined]
        self.delete_tags_for_source(source_id)  # type: ignore[attr-defined]
        self.delete_entity_embeddings_for_source(source_id)  # type: ignore[attr-defined]
        # Tasks are children of jobs, so delete tasks first then jobs.
        self.delete_tasks_for_source(source_id)  # type: ignore[attr-defined]
        self.delete_extraction_jobs_for_source(source_id)  # type: ignore[attr-defined]

        # Flush before deleting the source row (FK constraints).
        self.session.flush()

        # Here and not in the callers: no way of deleting a source leaves its words behind.
        # Lazy: the factory's module imports the adapter this mixin is part of.
        from chaoscypher_core.repo_factories import get_transaction_graph_repository

        get_transaction_graph_repository(
            cast("SqliteAdapter", self), database_name
        ).forget_in_held_edges(source_id)

        private = source.source_type == MEMORY_SOURCE_TYPE
        self.session.delete(source)
        if private:
            GraphSnapshotRepository.drop(self.session, database_name)
            owe(self.session.connection())
        self._maybe_commit()

        logger.info("source_db_deleted", source_id=source_id)
        return True
