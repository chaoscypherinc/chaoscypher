# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A search index rebuild is all or nothing, and indexes what was committed while it ran.

A real engine over a file database: two nodes and one committed chunk with
vectors, one template with a vector. Statements are intercepted on the
connection, so a failure or another writer lands at an exact point.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from sqlalchemy import event

from chaoscypher_core import Engine
from chaoscypher_core.services.graph.management.release import reembed_nodes
from chaoscypher_core.services.search.engine.index import index_source_chunk_vectors
from chaoscypher_core.settings import EngineSettings
from chaoscypher_core.testing.embedding import FakeEmbeddingProvider
from chaoscypher_core.utils.id import generate_hex_id


DIMS = 8


class Indexed:
    """The engine, its database file and the ids it holds."""

    def __init__(self, engine: Engine, path: Path, source_id: str, node_ids: list[str]) -> None:
        self.engine = engine
        self.path = path
        self.source_id = source_id
        self.node_ids = node_ids

    @property
    def search(self):  # type: ignore[no-untyped-def]
        return self.engine.search_repository

    def sql(self, statement: str, *params: object) -> list[tuple]:
        """Run and commit a statement as another process would."""
        with sqlite3.connect(self.path, timeout=1) as con:
            return con.execute(statement, params).fetchall()

    def held(self) -> dict[str, object]:
        """What the indexes answer: vector counts by type, and a keyword search."""
        return {
            **self.search.get_index_stats()["vector"]["by_type"],
            "keyword": sorted(i for i, _ in self.search.keyword_search("Pierre", item_type="node")),
        }

    def nearest(self, vector: list[float], item_type: str) -> str:
        return self.search.vector_search(vector, k=1, item_type=item_type)[0][0]

    def before(self, *prefixes: str, do: Callable[[], None]) -> None:
        """Run ``do`` once, just before the first statement that starts with one of ``prefixes``."""
        fired: list[str] = []

        @event.listens_for(self.search._engine, "before_cursor_execute")
        def _hook(_conn, _cursor, statement, *_rest):  # type: ignore[no-untyped-def]
            if not fired and statement.startswith(prefixes):
                fired.append(statement)
                do()


@pytest.fixture
async def indexed(tmp_path: Path) -> AsyncIterator[Indexed]:
    settings = EngineSettings()
    settings.search.enable_vector_search = True
    settings.search.vector_dimensions = DIMS
    root = tmp_path / "databases" / "test"
    with patch(
        "chaoscypher_core.adapters.embedding.factory.create_embedding_provider",
        return_value=FakeEmbeddingProvider(dimensions=DIMS),
    ):
        engine = Engine(str(root), settings=settings)
    source_id = generate_hex_id()
    await engine.process_document(
        "Pierre Bezukhov moved to Lyon.",
        source_id=source_id,
        filename="memory.txt",
        auto_confirm=True,
        source_type="memory",
        extract=False,
    )
    engine.storage_adapter.update_file(source_id, engine.database_name, {"status": "committed"})
    index_source_chunk_vectors(
        engine.storage_adapter, engine.search_repository, source_id, page_size=100
    )
    ids = [engine.add_node("Person", label).id for label in ("Pierre", "Pierre Bezukhov")]
    await reembed_nodes(
        engine.graph_repository, ids, engine.embedding_service, search=engine.search_repository
    )
    db = next(root.rglob("app.db"))
    world = Indexed(engine, db, source_id, ids)
    template_id = world.sql("SELECT id FROM graph_templates LIMIT 1")[0][0]
    world.sql(
        "UPDATE graph_templates SET embedding = ? WHERE id = ?",
        json.dumps([1.0] * DIMS),
        template_id,
    )
    world.search.index_template(template_id, [1.0] * DIMS)
    assert world.held() == {"node": 2, "chunk": 1, "template": 1, "keyword": sorted(ids)}
    yield world
    engine.close()


def _axis(i: int) -> list[float]:
    return [1.0 if j == i else 0.0 for j in range(DIMS)]


def _fail() -> None:
    msg = "disk I/O error"
    raise sqlite3.OperationalError(msg)


@pytest.mark.parametrize("table", ["vec_search_nodes", "vec_search_chunks", "vec_search_templates"])
def test_a_failure_part_way_raises_and_keeps_the_old_index(indexed: Indexed, table: str) -> None:
    before = indexed.held()
    indexed.before(f"INSERT INTO {table}", do=_fail)

    with pytest.raises(sqlite3.OperationalError):
        indexed.engine.rebuild_indexes()

    assert indexed.held() == before


def test_a_rebuild_drops_stale_rows_and_refills_every_type(indexed: Indexed) -> None:
    before = indexed.held()
    indexed.search.index_node_embedding("gone", _axis(0))
    indexed.search.index_embeddings_batch([("chunk:gone", _axis(0))], item_type="chunk")

    result = indexed.engine.rebuild_indexes()

    assert (result.total_nodes, result.nodes_with_embeddings, result.chunks_indexed) == (2, 2, 1)
    assert indexed.held() == before


def test_what_is_committed_while_it_runs_is_indexed_as_it_is_then(indexed: Indexed) -> None:
    """Between the read ahead and the lock: one node added, one re-embedded, one deleted, a chunk added."""
    changed, deleted = indexed.node_ids

    def _another_writer() -> None:
        with sqlite3.connect(indexed.path, timeout=1) as con:
            con.execute(
                "UPDATE graph_nodes SET embedding = ? WHERE id = ?",
                (json.dumps(_axis(1)), changed),
            )
            con.execute("DELETE FROM graph_nodes WHERE id = ?", (deleted,))
            con.execute(
                "INSERT INTO graph_nodes (id, database_name, graph_name, template_id, label, "
                "properties, embedding, created_at, updated_at) VALUES "
                "('late', 'test', 'knowledge', 't', 'Pierre the late', '{}', ?, "
                "'2026-12-23', '2026-12-23')",
                (json.dumps(_axis(2)),),
            )
            con.execute(
                "INSERT INTO document_chunks (id, database_name, source_id, chunk_index, content, "
                "status, created_at, citation_offset_method, embedding) "
                "VALUES ('late', 'test', ?, 9, 'late words', 'committed', '2026-12-23', 'none', ?)",
                (
                    indexed.source_id,
                    base64.b64encode(np.array(_axis(3), dtype=np.float32).tobytes()),
                ),
            )

    indexed.before("BEGIN IMMEDIATE", "DELETE FROM fulltext_content", do=_another_writer)

    indexed.engine.rebuild_indexes()

    held = indexed.held()
    assert held["keyword"] == sorted([changed, "late"])
    assert (held["node"], held["chunk"]) == (2, 2)
    assert indexed.nearest(_axis(1), "node") == changed
    assert indexed.nearest(_axis(2), "node") == "late"
    assert indexed.nearest(_axis(3), "chunk") == "chunk:late"


def test_no_reader_sees_an_empty_index(indexed: Indexed) -> None:
    before = indexed.held()
    seen: list[dict[str, object]] = []
    # two pooled connections, so the reader does not open one (its PRAGMA optimize waits for the lock)
    with indexed.search._engine.connect(), indexed.search._engine.connect():
        pass
    indexed.before("INSERT INTO vec_search_chunks", do=lambda: seen.append(indexed.held()))

    indexed.engine.rebuild_indexes()

    assert seen == [before]


def test_a_source_not_yet_committed_keeps_the_vectors_it_has_and_gets_no_new_ones(
    indexed: Indexed,
) -> None:
    """Its writer indexes chunks before the status changes; the rebuild must not undo that."""
    indexed.sql("UPDATE sources SET processing_status = 'extracted'")
    indexed.sql(
        "INSERT INTO document_chunks (id, database_name, source_id, chunk_index, content, "
        "status, created_at, citation_offset_method, embedding) "
        "VALUES ('waiting', 'test', ?, 9, 'w', 'indexed', '2026-12-23', 'none', ?)",
        indexed.source_id,
        base64.b64encode(np.array(_axis(3), dtype=np.float32).tobytes()),
    )

    assert indexed.engine.rebuild_indexes().chunks_indexed == 1
    assert indexed.nearest(_axis(3), "chunk") != "chunk:waiting"


def test_vectors_of_another_dimension_are_queued_with_their_text(indexed: Indexed) -> None:
    indexed.sql("UPDATE graph_nodes SET embedding = '[1.0, 2.0]' WHERE id = ?", indexed.node_ids[0])
    indexed.sql("UPDATE document_chunks SET embedding = ?", base64.b64encode(b"\0" * 8))

    result = indexed.engine.rebuild_indexes()

    assert (result.total_nodes, result.nodes_with_embeddings, result.chunks_indexed) == (2, 1, 0)
    queued = {i["item_id"].split(":")[0]: i["text"] for i in indexed.search._reindex_queue}
    assert "Pierre" in queued[indexed.node_ids[0]]
    assert "Lyon" in queued["chunk"]


@pytest.mark.parametrize(
    "stored",
    ["[1.0", "true", *(json.dumps([value] * DIMS) for value in ("a", None, [1.0]))],
    ids=["broken", "true", "strings", "nulls", "nested"],
)
def test_an_unreadable_vector_is_skipped_counted_and_queued(indexed: Indexed, stored: str) -> None:
    """One malformed row must not cost the rebuild of every other."""
    bad, good = indexed.node_ids
    indexed.sql("UPDATE graph_nodes SET embedding = ? WHERE id = ?", stored, bad)
    indexed.sql("UPDATE document_chunks SET embedding = ?", base64.b64encode(b"abc"))

    counts = indexed.search.rebuild_all_indices()

    assert counts == (2, 1, 0, 2)
    assert indexed.nearest(_axis(0), "node") == good
    assert bad in {item["item_id"] for item in indexed.search._reindex_queue}
    assert "2 skipped" in indexed.engine.search_service.rebuild_indexes()["message"]


def test_a_failed_clear_raises(indexed: Indexed) -> None:
    before = indexed.held()
    indexed.before("DELETE FROM vec_search_chunks", do=_fail)

    with pytest.raises(sqlite3.OperationalError):
        indexed.search.clear_all_indices()

    assert indexed.held() == before
