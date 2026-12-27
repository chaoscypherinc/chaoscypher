# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A template's search rows follow its graph row, whichever way that row changes.

Every delete left the template's vector behind (and a forced one its nodes'
rows too), where each search spent one of its k answers on it; a rename kept
the vector of the old text.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import GraphNode, GraphTemplate
from chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository import GraphRepository
from chaoscypher_core.adapters.sqlite.repos.search import SearchRepository
from chaoscypher_core.models import Node, TemplateUpdate
from chaoscypher_core.services.reset.graph_cleanup import GraphCleanupService


VECTOR = [0.5] * 8


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)), checkfirst=True)
    a = SqliteAdapter(str(db_path), database_name="test")
    a.connect()
    yield a
    a.disconnect()


@pytest.fixture
def search(adapter: SqliteAdapter) -> SearchRepository:
    return SearchRepository(get_engine(adapter.db_path), vector_dim=len(VECTOR))


@pytest.fixture
def repo(adapter: SqliteAdapter, search: SearchRepository) -> GraphRepository:
    """Templates ``used`` (node ``n1``), ``free`` and ``other`` (node ``n2``), all in the search index."""
    session = adapter.session
    assert session is not None
    graph = GraphRepository(session, database_name="test")
    for tid in ("used", "free", "other"):
        session.add(
            GraphTemplate(
                id=tid, database_name="test", name=tid, description="text", template_type="node"
            )
        )
    session.maybe_commit()
    for nid, tid in (("n1", "used"), ("n2", "other")):
        session.add(
            GraphNode(
                id=nid, label=nid, template_id=tid, database_name="test", graph_name="knowledge"
            )
        )
        search_node = Node(id=nid, label=nid, template_id=tid, properties={}, embedding=VECTOR)
        session.maybe_commit()
        search.index_node(search_node)
    for tid in ("used", "free", "other"):
        graph.update_template(
            tid, {"embedding": VECTOR, "embedding_model": "m", "embedding_dimensions": len(VECTOR)}
        )
        search.index_template(tid, VECTOR)
    return graph


def rows(repo: GraphRepository) -> dict[str, set[str]]:
    """What the search index holds."""
    queries = {
        "templates": "SELECT item_id FROM vec_search_templates",
        "nodes": "SELECT item_id FROM vec_search_nodes",
        "words": "SELECT node_id FROM fulltext_content",
    }
    return {
        name: {r[0].removeprefix("template:") for r in repo.session.connection().execute(text(sql))}
        for name, sql in queries.items()
    }


ALL = {"templates": {"used", "free", "other"}, "nodes": {"n1", "n2"}, "words": {"n1", "n2"}}


@pytest.mark.parametrize(
    "delete",
    [
        lambda repo: repo.delete_template("free"),
        lambda repo: repo.delete_templates_batch(template_ids=["free"]),
    ],
    ids=["one", "batch"],
)
def test_a_deleted_template_leaves_the_index(
    repo: GraphRepository, delete: Callable[[GraphRepository], Any]
) -> None:
    assert rows(repo) == ALL

    delete(repo)

    assert rows(repo) == {**ALL, "templates": {"used", "other"}}


def test_a_forced_delete_takes_its_nodes_out_of_the_index(repo: GraphRepository) -> None:
    repo.delete_template("used", force=True)

    assert rows(repo) == {"templates": {"free", "other"}, "nodes": {"n2"}, "words": {"n2"}}


def test_a_delete_that_rolls_back_keeps_the_index(
    adapter: SqliteAdapter, repo: GraphRepository
) -> None:
    """The search rows go in the delete's own transaction."""

    def delete_then_fail() -> None:
        with adapter.transaction():
            repo.delete_template("used", force=True)
            msg = "later step"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="later step"):
        delete_then_fail()

    assert rows(repo) == ALL
    assert repo.get_template("used") is not None


def test_a_released_sources_template_leaves_the_index(
    adapter: SqliteAdapter, repo: GraphRepository
) -> None:
    adapter.create_source(_source("s1"))
    _own(repo, "free", "s1")

    with adapter.transaction():
        repo.release_source("s1")

    assert repo.get_template("free") is None
    assert rows(repo) == {**ALL, "templates": {"used", "other"}}


def test_the_orphan_cleanup_takes_what_it_deletes_out_of_the_index(
    adapter: SqliteAdapter, repo: GraphRepository
) -> None:
    """Its nodes too: the cleanup is the one node delete no search step follows."""
    with get_engine(adapter.db_path).connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.exec_driver_sql("UPDATE graph_templates SET source_id='gone' WHERE id='free'")
        conn.exec_driver_sql("UPDATE graph_nodes SET source_id='gone' WHERE id='n1'")
        conn.commit()
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")

    with (
        patch(
            "chaoscypher_core.services.reset.graph_cleanup.get_sqlite_adapter",
            return_value=adapter,
        ),
        patch.object(adapter, "disconnect"),
    ):
        stats = GraphCleanupService("test").cleanup_orphaned_items()

    assert (stats["nodes_removed"], stats["templates_removed"]) == (1, 1)
    assert rows(repo) == {"templates": {"used", "other"}, "nodes": {"n2"}, "words": {"n2"}}


@pytest.mark.parametrize(
    "change", [{"name": "Renamed"}, {"description": "New words"}, {"name": "Free"}]
)
def test_new_words_drop_the_old_words_vector(repo: GraphRepository, change: dict[str, str]) -> None:
    repo.update_template("free", TemplateUpdate(**change))

    row = repo.session.get(GraphTemplate, "free")
    assert row is not None
    assert (row.embedding, row.embedding_model, row.embedding_dimensions) == (None, None, None)
    assert rows(repo)["templates"] == {"used", "other"}


@pytest.mark.parametrize(
    "change",
    [{"icon": "Star"}, {"name": "free", "description": "text"}, {"description": " text\n"}],
)
def test_a_change_that_leaves_the_words_keeps_the_vector(
    repo: GraphRepository, change: dict[str, str]
) -> None:
    repo.update_template("free", TemplateUpdate(**change))

    row = repo.session.get(GraphTemplate, "free")
    assert row is not None
    assert row.embedding == VECTOR
    assert rows(repo) == ALL


def test_an_empty_description_reads_like_none(repo: GraphRepository) -> None:
    """The template editor saves "" where the row holds null."""
    row = repo.session.get(GraphTemplate, "free")
    assert row is not None
    row.description = None
    repo.session.add(row)
    repo.session.maybe_commit()

    repo.update_template("free", TemplateUpdate(description=""))

    assert rows(repo) == ALL


@pytest.mark.parametrize("missing", ["fulltext_content", "vec_search_nodes"])
def test_a_forced_delete_works_with_one_index_table_missing(
    repo: GraphRepository, missing: str
) -> None:
    repo.session.connection().execute(text(f"DROP TABLE {missing}"))
    repo.session.maybe_commit()

    assert repo.delete_template("used", force=True) is True

    left = "SELECT count(*) FROM " + (
        "vec_search_nodes WHERE item_id = 'n1'"
        if missing == "fulltext_content"
        else "fulltext_content WHERE node_id = 'n1'"
    )
    assert repo.session.connection().execute(text(left)).scalar() == 0


def test_a_database_without_a_search_index_deletes_and_renames(tmp_path: Path) -> None:
    """The index tables are the search repository's to create."""
    db_path = tmp_path / "bare.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)), checkfirst=True)
    adapter = SqliteAdapter(str(db_path), database_name="test")
    adapter.connect()
    try:
        assert adapter.session is not None
        repo = GraphRepository(adapter.session, database_name="test")
        adapter.session.add(
            GraphTemplate(id="t", database_name="test", name="t", template_type="node")
        )
        adapter.session.maybe_commit()
        repo.update_template("t", TemplateUpdate(name="u"))
        assert repo.delete_template("t") is True
    finally:
        adapter.disconnect()


def _source(source_id: str) -> dict[str, Any]:
    return {
        "id": source_id,
        "database_name": "test",
        "filename": f"{source_id}.pdf",
        "filepath": f"/tmp/{source_id}.pdf",
        "file_type": "pdf",
        "file_size": 100,
        "content_hash": f"hash-{source_id}",
        "status": "committed",
    }


def _own(repo: GraphRepository, template_id: str, source_id: str) -> None:
    row = repo.session.get(GraphTemplate, template_id)
    assert row is not None
    row.source_id = source_id
    repo.session.add(row)
    repo.session.maybe_commit()
