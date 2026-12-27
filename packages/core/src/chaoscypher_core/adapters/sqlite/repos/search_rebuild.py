# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The vector half of a full index rebuild: read ahead of the lock, replaced under it.

A rebuild replaces the vec0 rows of nodes, chunks and templates with the
embeddings stored on their own tables. Decoding those is most of the work, so
:func:`read_ahead` does it with no lock held, and :func:`replace_vectors`,
inside the caller's write transaction, streams the stored embeddings again and
decodes only what a writer changed in between. Nothing is taken from the first
read on trust: a row committed meanwhile is indexed as it is, a deleted one is
not. An exception leaves through the caller's transaction, which rolls back to
the index as it was.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np
import structlog


if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

logger = structlog.get_logger(__name__)

_BATCH = 500


def _from_json(raw: Any) -> list[float]:
    """Decode a vector stored as a JSON list; empty when there is none."""
    return json.loads(raw) or []


def _from_base64(raw: Any) -> list[float]:
    """Decode a vector stored as base64 of float32 values."""
    vector: list[float] = np.frombuffer(base64.b64decode(raw), dtype=np.float32).tolist()
    return vector


@dataclass(frozen=True)
class VectorSource:
    """Where one item type's vectors are stored, and how.

    ``rows_sql`` yields ``(item_id, embedding, wanted)``. A row that is not
    ``wanted`` (a chunk of a source not yet committed) keeps a vector the
    index already holds, because its writer indexed it, and gets no new one.
    """

    item_type: str
    owner: str
    rows_sql: str
    decode: Callable[[Any], list[float]]


VECTOR_SOURCES: tuple[VectorSource, ...] = (
    VectorSource(
        "node",
        "graph_nodes",
        "SELECT id, embedding, 1 FROM graph_nodes WHERE embedding IS NOT NULL",
        _from_json,
    ),
    VectorSource(
        "chunk",
        "document_chunks",
        "SELECT 'chunk:' || c.id, c.embedding, coalesce(s.processing_status = 'committed', 0) "
        "FROM document_chunks c LEFT JOIN sources s ON s.id = c.source_id "
        "WHERE c.embedding IS NOT NULL",
        _from_base64,
    ),
    VectorSource(
        "template",
        "graph_templates",
        "SELECT 'template:' || id, embedding, 1 FROM graph_templates WHERE embedding IS NOT NULL",
        _from_json,
    ),
)


@dataclass
class ReadAhead:
    """The vectors of one item type, decoded: ``item_id`` to (hash of the stored value, vec0 blob).

    The blob is None for a row that cannot be indexed. ``skipped`` names those
    that do store something: an unreadable vector or one of another dimension.
    """

    dim: int
    serialize: Callable[[list[float]], bytes]
    vectors: dict[str, tuple[int, bytes | None]] = field(default_factory=dict)
    skipped: set[str] = field(default_factory=set)

    def blob(self, source: VectorSource, item_id: str, raw: Any) -> bytes | None:
        """The vec0 blob of a stored embedding, decoded unless this very value already was."""
        stamp = hash(raw)
        known = self.vectors.get(item_id)
        if known is not None and known[0] == stamp:
            return known[1]
        self.skipped.discard(item_id)
        blob: bytes | None = None
        try:
            vector = source.decode(raw)
            if vector and len(vector) == self.dim:
                blob = self.serialize(vector)
            elif vector:
                self.skipped.add(item_id)
        except Exception as e:  # any stored shape: one bad row must not cost the whole index
            self.skipped.add(item_id)
            logger.warning(
                "rebuild_embedding_unreadable", item_id=item_id, error_type=type(e).__name__
            )
        self.vectors[item_id] = (stamp, blob)
        return blob


def read_ahead(conn: Connection, source: VectorSource, ahead: ReadAhead) -> None:
    """Decode every stored vector of ``source`` into ``ahead``; no lock is needed."""
    for item_id, raw, _wanted in conn.exec_driver_sql(source.rows_sql):
        ahead.blob(source, item_id, raw)


def replace_vectors(conn: Connection, source: VectorSource, table: str, ahead: ReadAhead) -> int:
    """Make ``table`` hold exactly the vectors stored now, inside the caller's write transaction.

    Returns:
        The number of vectors written.
    """
    held = {item_id for (item_id,) in conn.exec_driver_sql(f"SELECT item_id FROM {table}")}
    conn.exec_driver_sql(f"DELETE FROM {table}")
    seen: set[str] = set()

    def rows() -> Iterator[tuple[str, bytes]]:
        for item_id, raw, wanted in conn.exec_driver_sql(source.rows_sql):
            if not wanted and item_id not in held:
                continue
            seen.add(item_id)
            blob = ahead.blob(source, item_id, raw)
            if blob is not None:
                yield item_id, blob

    written = 0
    batch: list[tuple[str, bytes]] = []
    insert = f"INSERT INTO {table}(item_id, embedding) VALUES (?, ?)"
    for row in rows():
        batch.append(row)
        if len(batch) == _BATCH:
            conn.exec_driver_sql(insert, batch)
            written += len(batch)
            batch = []
    if batch:
        conn.exec_driver_sql(insert, batch)
        written += len(batch)
    ahead.skipped &= seen
    return written
