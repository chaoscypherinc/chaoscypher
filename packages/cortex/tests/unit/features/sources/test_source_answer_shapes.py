# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The answers of the source routes: every declared field is filled, every answer has a schema."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_cortex.features.sources.chunks_api import router as chunks_router
from chaoscypher_cortex.features.sources.extraction_api import router as extraction_router
from chaoscypher_cortex.features.sources.models import SourceSummaryResponse


def test_the_list_reads_every_column_its_answer_declares(tmp_path: Path) -> None:
    """A column the query leaves out answers null for every source, whatever it holds."""
    path = str(tmp_path / "test.db")
    SQLModel.metadata.create_all(get_engine(path), checkfirst=True)
    adapter = SqliteAdapter(path, database_name="default")
    adapter.connect()
    try:
        adapter.upload_source(
            source_id="src1",
            database_name="default",
            filename="x.txt",
            file_content=b"x",
            staging_dir=str(tmp_path),
        )
        adapter.update_source_columns(
            source_id="src1",
            database_name="default",
            updates={
                "domain_version": "1.2.0",
                "domain_content_hash": "abc",
                "cached_quality_grade": 82.5,
                "cached_quality_label": "Excellent",
            },
        )
        rows, _total = adapter.list_sources()
    finally:
        adapter.disconnect()

    declared = set(SourceSummaryResponse.model_fields) & set(SourceRow.model_fields)
    assert sorted(declared - set(rows[0])) == []
    # Not a field of the answer, but ``domain_changed_since_extraction`` is worked out from it.
    assert rows[0]["domain_content_hash"] == "abc"

    answer = SourceSummaryResponse(**rows[0])
    assert (answer.domain_version, answer.cached_quality_grade, answer.cached_quality_label) == (
        "1.2.0",
        82.5,
        "Excellent",
    )


@pytest.mark.parametrize(
    ("method", "path", "status", "fields"),
    [
        ("post", "/{source_id}/extraction", "202", {"source_id", "status"}),
        ("post", "/{source_id}/confirmation", "202", {"source_id", "status"}),
        ("post", "/{source_id}/reclassify", "202", {"source_id", "status"}),
        ("get", "/{source_id}/chunks/batch", "200", {"chunks"}),
    ],
)
def test_the_answer_has_a_schema(method: str, path: str, status: str, fields: set[str]) -> None:
    app = FastAPI()
    app.include_router(extraction_router, prefix="/sources")
    app.include_router(chunks_router, prefix="/sources")
    spec = app.openapi()

    answer = spec["paths"][f"/sources{path}"][method]["responses"][status]
    schema = answer["content"]["application/json"]["schema"]
    assert "$ref" in schema, schema
    model = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
    assert set(model["properties"]) == fields
    assert set(model["required"]) == fields
