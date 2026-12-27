# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A scoped search stays fast when the tables outgrew the statistics the planner read at open.

A bulk import into a running server left the planner reading a table of thousands of rows as one
of two: it scanned the chunk rows and probed the text index once per row, so a search scoped to
5,000 memories took 8.6 s against 0.14 s unscoped.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from sqlalchemy import create_engine

from chaoscypher_core.adapters.sqlite.engine import (
    evict_engine,
    get_engine,
    refresh_statistics,
)
from chaoscypher_core.adapters.sqlite.repos.search import (
    _KEYWORD_ID,
    _KEYWORD_SQL,
    SearchRepository,
    _scope_clause,
)
from tests.unit.adapters.sqlite.repos.conftest import open_search_repo


def _add(db: Path, start: int, stop: int) -> list[str]:
    """One ``falcon`` chunk for each new source id, written past the repository's connection."""
    ids = [f"s{i:05d}" for i in range(start, stop)]
    with sqlite3.connect(db) as con:
        con.executemany(
            "INSERT INTO document_chunks (id, database_name, source_id, chunk_index, content, "
            "status, created_at, citation_offset_method) "
            "VALUES (?, 'db', ?, 0, 'falcon notes', 'indexed', '2026-11-03', 'none')",
            [(f"c-{sid}", sid) for sid in ids],
        )
    return ids


def _plan(repo: SearchRepository, source_ids: list[str]) -> list[str]:
    """How the repository's own connection would run a chunk search in that scope."""
    join, condition, params = _scope_clause("chunk", _KEYWORD_ID["chunk"], source_ids)
    sql = _KEYWORD_SQL["chunk"].format(scope_join=join, scope_where=f"AND {condition} ")
    with repo._engine.connect() as conn:
        raw = conn.connection.driver_connection
        assert raw is not None
        rows = raw.execute(
            "EXPLAIN QUERY PLAN " + sql, {"query": "falcon", "limit": 5, **params}
        ).fetchall()
    return [str(row[3]) for row in rows]


def _measured_when_tiny(db: Path) -> tuple[SearchRepository, list[str]]:
    """A repository whose connection measured two chunks, over a table of 3,000."""
    ids = _add(db, 0, 2)
    open_search_repo(db)
    evict_engine(db)
    repo = open_search_repo(db)  # its connection measures the two at its open
    with repo._engine.connect():
        pass
    return repo, ids + _add(db, 2, 3000)


def test_a_search_after_a_bulk_import_looks_rows_up_instead_of_scanning_them(db: Path) -> None:
    repo, ids = _measured_when_tiny(db)
    if sqlite3.sqlite_version_info >= (3, 46):  # an older one measures no table at the open,
        # and without a measure it looks the rows up from the start
        assert any(step.startswith("SCAN scope_item") for step in _plan(repo, ids))

    hits = repo.keyword_search("falcon", limit=5, item_type="chunk", source_ids=ids)

    assert [i for i, _ in hits] == [f"chunk:c-{sid}" for sid in sorted(ids)[:5]]
    plan = _plan(repo, ids)
    assert plan[0].startswith("SCAN fi VIRTUAL TABLE")  # the text match first
    assert not [step for step in plan if step in ("SCAN r", "SCAN scope_item")]


def test_the_text_match_runs_first_even_on_old_statistics(db: Path) -> None:
    repo, ids = _measured_when_tiny(db)
    assert _plan(repo, ids)[0].startswith("SCAN fi VIRTUAL TABLE")


def test_a_search_never_waits_for_a_writer_to_renew_statistics(db: Path) -> None:
    repo, ids = _measured_when_tiny(db)
    writer = sqlite3.connect(db, isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        hits = repo.keyword_search("falcon", limit=5, item_type="chunk", source_ids=ids[:20])
        waited = time.monotonic() - started
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    assert len(hits) == 5
    assert waited < 3  # the busy timeout is a minute
    with get_engine(db).connect() as conn:  # and the connection waits as before
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() > 1000


def test_a_database_opened_read_only_is_never_written(db: Path) -> None:
    repo, ids = _measured_when_tiny(db)
    repo._engine.dispose()
    before = db.read_bytes()
    read_only = create_engine(f"sqlite:///file:{db}?mode=ro&uri=true")
    try:
        with read_only.connect() as conn:
            refresh_statistics(conn)  # no error either
            held = conn.exec_driver_sql("SELECT count(*) FROM document_chunks").scalar()
    finally:
        read_only.dispose()
    assert held == len(ids)
    assert db.read_bytes() == before
