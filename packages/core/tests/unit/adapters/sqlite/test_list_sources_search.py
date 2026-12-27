# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``list_sources(search=...)`` finds a source by title, filename or origin URL,
and ``list_chats(search=...)`` a chat by title: any script's case, literal text.

The chat scope panel filters on the server, so a renamed source must still be
found by the filename it was uploaded under.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine


@pytest.mark.parametrize("search", ["Yearly", "scan-0042", "example.com/reports"])
def test_search_covers_title_filename_and_origin_url(tmp_path: Path, search: str) -> None:
    db_path = str(tmp_path / "app.db")
    SQLModel.metadata.create_all(get_engine(db_path), checkfirst=True)
    adapter = SqliteAdapter(db_path, database_name="default")
    adapter.connect()
    try:
        for source_id, title, filename, url in (
            ("renamed", "Yearly report", "scan-0042.pdf", "https://example.com/reports/1"),
            ("other", "Notes", "notes.txt", None),
        ):
            adapter.create_source(
                {
                    "id": source_id,
                    "database_name": "default",
                    "title": title,
                    "filename": filename,
                    "origin_url": url,
                    "filepath": str(tmp_path / filename),
                    "file_type": "pdf",
                    "file_size": 1,
                    "content_hash": source_id,
                    "status": "committed",
                }
            )

        rows, total = adapter.list_sources(search=search)
    finally:
        adapter.disconnect()

    assert total == 1
    assert [row["id"] for row in rows] == ["renamed"]


# (stored title, search, found)
MATCHES = [
    ("Über den Bericht", "über", True),
    ("Отчёт за год", "отчёт", True),
    ("Straße", "STRASSE", True),
    # A macOS file name spells the accent as a separate combining mark.
    ("U\u0308bersicht", "übersicht", True),
    ("Report", "rEPORT", True),
    # The user's words are text, not a LIKE pattern.
    ("100% cotton", "100%", True),
    ("1000 cotton", "100%", False),
    ("a_b", "a_b", True),
    ("axb", "a_b", False),
    ("C:\\temp", "c:\\t", True),
]


@pytest.mark.parametrize(("title", "search", "found"), MATCHES)
def test_source_and_chat_search_fold_case_and_match_literally(
    tmp_path: Path, title: str, search: str, found: bool
) -> None:
    db_path = str(tmp_path / "app.db")
    SQLModel.metadata.create_all(get_engine(db_path), checkfirst=True)
    adapter = SqliteAdapter(db_path, database_name="default")
    adapter.connect()
    try:
        adapter.create_source(
            {
                "id": "s1",
                "database_name": "default",
                "title": title,
                "filename": "f.pdf",
                "filepath": str(tmp_path / "f.pdf"),
                "file_type": "pdf",
                "file_size": 1,
                "content_hash": "h",
                "status": "committed",
            }
        )
        adapter.create_chat({"id": "c1", "database_name": "default", "title": title})

        _rows, sources = adapter.list_sources(search=search)
        chats = adapter.list_chats("default", search=search)
        chat_count = adapter.count_chats("default", search=search)
    finally:
        adapter.disconnect()

    assert (sources, len(chats), chat_count) == ((1, 1, 1) if found else (0, 0, 0))
