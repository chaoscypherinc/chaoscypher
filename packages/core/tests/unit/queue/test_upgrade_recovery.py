# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Contract tests for the upgrade-time recovery dispatcher.

When a worker dequeues a task with an unsupported ``payload_version``
the worker calls ``apply_upgrade_recovery`` to transition the owning
resource (source row, chat) to a user-visible "interrupted by upgrade"
state so the user can retry. These tests pin the dispatch rules and
the resource-state contracts.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import Chat, SourceRow
from chaoscypher_core.constants import (
    OP_CHAT_BACKGROUND,
    OP_CLEANUP_ORPHANS,
    OP_EMBED_CHUNKS,
    OP_EXTRACT_CHUNK,
    OP_FETCH_URL,
    OP_FINALIZE_EXTRACTION,
    OP_IMPORT_ANALYSIS,
    OP_IMPORT_COMMIT,
    OP_IMPORT_INDEXING,
    OP_INDEX_DOCUMENT,
    OP_INDEX_IMPORTED_SOURCE,
    OP_VISION_FINALIZE,
    OP_VISION_PAGE,
    OPERATION_QUEUE_ROUTING,
)
from chaoscypher_core.models import SourceStatus
from chaoscypher_core.queue.upgrade_recovery import (
    OPERATION_RECOVERY_CATEGORY,
    SOURCE_STATUSES_WAITING_ON,
    apply_upgrade_recovery,
)


@pytest.fixture
def db_adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    """Real file-backed SqliteAdapter scoped to tmp_path."""
    db_dir = tmp_path / "ccx-test"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "app.db"
    engine = get_engine(str(db_path))
    SQLModel.metadata.create_all(engine, checkfirst=True)
    adapter = SqliteAdapter(str(db_path), database_name="default")
    adapter.connect()
    yield adapter
    adapter.disconnect()


@pytest.fixture
def patched_adapter_factory(db_adapter: SqliteAdapter):
    """Route ``get_sqlite_adapter`` through the in-memory adapter for the test."""

    def _factory(database_name: str) -> SqliteAdapter:
        assert database_name == "default"
        return db_adapter

    with patch(
        "chaoscypher_core.database.adapter_factory.get_sqlite_adapter",
        side_effect=_factory,
    ):
        # The recovery module imports adapter_factory lazily, so we also need
        # to patch ``disconnect`` to a no-op — disconnecting the shared adapter
        # mid-test would close the SQLite file before assertions run.
        with patch.object(db_adapter, "disconnect", lambda: None):
            yield


# ---------------------------------------------------------------------------
# Registry completeness
# ---------------------------------------------------------------------------


def test_every_routed_operation_has_a_recovery_category() -> None:
    """Every op in OPERATION_QUEUE_ROUTING must be categorized for recovery.

    Catching a missing entry here at test time is cheaper than discovering
    in production that the new OP_FOO falls through to drop_and_log and
    silently leaves users wondering why their import disappeared.
    """
    missing = sorted(set(OPERATION_QUEUE_ROUTING) - set(OPERATION_RECOVERY_CATEGORY))
    assert missing == [], (
        f"Operations registered in OPERATION_QUEUE_ROUTING but missing from "
        f"OPERATION_RECOVERY_CATEGORY: {missing}. Add each to the recovery "
        f"registry — see queue/upgrade_recovery.py contract docstring."
    )


def test_all_source_bound_ops_are_indexed_as_source_bound() -> None:
    """Spot-check: the indexing/extraction/commit/embedding/vision ops are source_bound."""
    expected_source_bound = {
        OP_IMPORT_INDEXING,
        OP_IMPORT_ANALYSIS,
        OP_EXTRACT_CHUNK,
        OP_FINALIZE_EXTRACTION,
        OP_VISION_PAGE,
        OP_VISION_FINALIZE,
        OP_IMPORT_COMMIT,
        OP_INDEX_DOCUMENT,
        OP_EMBED_CHUNKS,
    }
    for op in expected_source_bound:
        assert OPERATION_RECOVERY_CATEGORY[op] == "source_bound", op


def test_chat_background_is_chat_bound() -> None:
    assert OPERATION_RECOVERY_CATEGORY[OP_CHAT_BACKGROUND] == "chat_bound"


def test_fetch_url_and_cleanup_are_drop_and_log() -> None:
    """OP_FETCH_URL has no source yet; cleanup ops are idempotent."""
    assert OPERATION_RECOVERY_CATEGORY[OP_FETCH_URL] == "drop_and_log"
    assert OPERATION_RECOVERY_CATEGORY[OP_CLEANUP_ORPHANS] == "drop_and_log"


# ---------------------------------------------------------------------------
# Source-bound recovery
# ---------------------------------------------------------------------------


def test_source_bound_recovery_marks_source_error(
    db_adapter: SqliteAdapter, patched_adapter_factory: None
) -> None:
    """Source in EXTRACTING flips to ERROR with the upgrade-interruption message."""
    src_id = "src_upgrade_test"
    with db_adapter.transaction():
        session = db_adapter.session
        assert session is not None
        session.add(
            SourceRow(
                id=src_id,
                database_name="default",
                filename="test.pdf",
                filepath="/tmp/test.pdf",
                file_type="pdf",
                status=SourceStatus.EXTRACTING,
            )
        )

    apply_upgrade_recovery(
        operation=OP_EXTRACT_CHUNK,
        data={"source_id": src_id, "database_name": "default"},
        metadata={},
        task_id="tsk_old",
        payload_version=0,
    )

    with db_adapter.transaction():
        session = db_adapter.session
        assert session is not None
        row = session.get(SourceRow, src_id)
        assert row is not None
        assert row.status == SourceStatus.ERROR
        assert row.error_message is not None
        assert "upgrade" in row.error_message.lower()
        assert row.error_stage == "upgrade_recovery"


def test_source_bound_recovery_picks_up_database_name_from_metadata(
    db_adapter: SqliteAdapter, patched_adapter_factory: None
) -> None:
    """When data lacks database_name, metadata is the fallback."""
    src_id = "src_md_fallback"
    with db_adapter.transaction():
        session = db_adapter.session
        assert session is not None
        session.add(
            SourceRow(
                id=src_id,
                database_name="default",
                filename="x.pdf",
                filepath="/tmp/x.pdf",
                file_type="pdf",
                status=SourceStatus.EXTRACTING,
            )
        )

    apply_upgrade_recovery(
        operation=OP_EXTRACT_CHUNK,
        data={"source_id": src_id},  # no database_name
        metadata={"database_name": "default"},
        task_id="tsk_md",
        payload_version=0,
    )

    with db_adapter.transaction():
        session = db_adapter.session
        assert session is not None
        row = session.get(SourceRow, src_id)
        assert row is not None
        assert row.status == SourceStatus.ERROR


@pytest.mark.parametrize(
    ("operation", "data"),
    [
        # queue_import_indexing (queue_utils.py) — same shape as
        # OP_IMPORT_ANALYSIS / OP_IMPORT_COMMIT: source_id in metadata only.
        (OP_INDEX_DOCUMENT, {"file_id": "src_producer", "file_info": {"filename": "d.pdf"}}),
        # queue_chunk_extraction (chunk_extraction_service.py).
        (OP_EXTRACT_CHUNK, {"chunk_task_id": "ct_1", "job_id": "job_1", "chunk_index": 0}),
    ],
)
def test_source_bound_recovery_producer_payload_metadata_source_id(
    db_adapter: SqliteAdapter,
    patched_adapter_factory: None,
    operation: str,
    data: dict[str, object],
) -> None:
    """Real producer payloads carry source_id in metadata only.

    Recovery must fall back to metadata and still flip the source to ERROR
    with the retry message.
    """
    src_id = "src_producer"
    with db_adapter.transaction():
        session = db_adapter.session
        assert session is not None
        session.add(
            SourceRow(
                id=src_id,
                database_name="default",
                filename="d.pdf",
                filepath="/tmp/d.pdf",
                file_type="pdf",
                status=(
                    SourceStatus.PENDING
                    if operation == OP_INDEX_DOCUMENT
                    else SourceStatus.EXTRACTING
                ),
            )
        )

    apply_upgrade_recovery(
        operation=operation,
        data=data,
        metadata={
            "database_name": "default",
            "operation_type": operation,
            "source_id": src_id,
        },
        task_id="tsk_producer",
        payload_version=0,
    )

    with db_adapter.transaction():
        session = db_adapter.session
        assert session is not None
        row = session.get(SourceRow, src_id)
        assert row is not None
        assert row.status == SourceStatus.ERROR
        assert row.error_message is not None
        assert "Retry" in row.error_message


def test_source_bound_recovery_missing_source_id_does_not_raise(
    patched_adapter_factory: None,
) -> None:
    """No source_id in the payload → log + swallow, never raise."""
    apply_upgrade_recovery(
        operation=OP_EXTRACT_CHUNK,
        data={"database_name": "default"},
        metadata={},
        task_id="tsk_no_src",
        payload_version=0,
    )  # must not raise


def test_source_bound_recovery_unknown_source_does_not_raise(
    patched_adapter_factory: None,
) -> None:
    """source_id not in DB → log + swallow, never raise."""
    apply_upgrade_recovery(
        operation=OP_EXTRACT_CHUNK,
        data={"source_id": "src_does_not_exist", "database_name": "default"},
        metadata={},
        task_id="tsk_ghost",
        payload_version=0,
    )  # must not raise


# ---------------------------------------------------------------------------
# Chat-bound recovery
# ---------------------------------------------------------------------------


def test_chat_bound_recovery_marks_chat_error(
    db_adapter: SqliteAdapter, patched_adapter_factory: None
) -> None:
    """Chat in 'processing' flips to 'error' for retry UX."""
    chat_id = "chat_upgrade_test"
    with db_adapter.transaction():
        session = db_adapter.session
        assert session is not None
        session.add(
            Chat(
                id=chat_id,
                database_name="default",
                title="Test chat",
                status="processing",
            )
        )

    apply_upgrade_recovery(
        operation=OP_CHAT_BACKGROUND,
        data={"chat_id": chat_id, "database_name": "default"},
        metadata={},
        task_id="tsk_chat_old",
        payload_version=0,
    )

    with db_adapter.transaction():
        session = db_adapter.session
        assert session is not None
        row = session.get(Chat, chat_id)
        assert row is not None
        assert row.status == "error"


def test_chat_bound_recovery_picks_up_chat_id_from_metadata(
    db_adapter: SqliteAdapter, patched_adapter_factory: None
) -> None:
    """When data lacks chat_id, metadata is the fallback (chat send convention)."""
    chat_id = "chat_md_fallback"
    with db_adapter.transaction():
        session = db_adapter.session
        assert session is not None
        session.add(
            Chat(
                id=chat_id,
                database_name="default",
                title="Test",
                status="processing",
            )
        )

    apply_upgrade_recovery(
        operation=OP_CHAT_BACKGROUND,
        data={"database_name": "default"},
        metadata={"chat_id": chat_id},
        task_id="tsk_chat_md",
        payload_version=0,
    )

    with db_adapter.transaction():
        session = db_adapter.session
        assert session is not None
        row = session.get(Chat, chat_id)
        assert row is not None
        assert row.status == "error"


# ---------------------------------------------------------------------------
# Drop-and-log
# ---------------------------------------------------------------------------


def test_drop_and_log_does_not_raise(patched_adapter_factory: None) -> None:
    """System-idempotent ops just log and drop; no state mutation."""
    apply_upgrade_recovery(
        operation=OP_CLEANUP_ORPHANS,
        data={"database_name": "default"},
        metadata={},
        task_id="tsk_idempotent",
        payload_version=0,
    )  # must not raise


def test_unknown_operation_falls_through_to_drop_and_log(
    patched_adapter_factory: None,
) -> None:
    """Unknown op (not in registry) is safe: drop + log."""
    apply_upgrade_recovery(
        operation="op_someone_forgot_to_register",
        data={"source_id": "src_x", "database_name": "default"},
        metadata={},
        task_id="tsk_unknown",
        payload_version=0,
    )  # must not raise


# ---------------------------------------------------------------------------
# site_bound: an interrupted site import fails its site (it never stays "importing")
# ---------------------------------------------------------------------------


def test_import_site_is_site_bound() -> None:
    from chaoscypher_core.constants import OP_IMPORT_SITE

    assert OPERATION_RECOVERY_CATEGORY[OP_IMPORT_SITE] == "site_bound"


def test_an_upgrade_interrupted_site_import_fails_its_site(
    db_adapter: SqliteAdapter, patched_adapter_factory: None
) -> None:
    from chaoscypher_core.constants import OP_IMPORT_SITE
    from chaoscypher_core.operations.sources.site_runs import SITE_RUN_INTERRUPTED_MESSAGE

    db_adapter.create_site(
        site_id="site-1",
        database_name="default",
        url="https://docs.example.com",
        title="Docs",
        status="importing",
        options={},
    )

    apply_upgrade_recovery(
        operation=OP_IMPORT_SITE,
        data={"site_id": "site-1", "refresh": False},
        metadata={"database_name": "default", "site_id": "site-1"},
        task_id="task-1",
        payload_version=99,
    )

    site = db_adapter.get_site("site-1", "default")
    assert site is not None
    assert site["status"] == "failed"
    assert site["error_message"] == SITE_RUN_INTERRUPTED_MESSAGE


# ---------------------------------------------------------------------------
# A leftover task leaves a resource that moved on alone
# ---------------------------------------------------------------------------


def _source(db_adapter: SqliteAdapter, status: str, **columns: object) -> None:
    with db_adapter.transaction():
        assert db_adapter.session is not None
        db_adapter.session.add(
            SourceRow(
                id="src",
                database_name="default",
                filename="a.pdf",
                filepath="/tmp/a.pdf",
                file_type="pdf",
                status=status,
                **columns,
            )
        )


def _recover(operation: str, **data: str) -> None:
    apply_upgrade_recovery(
        operation=operation,
        data={"database_name": "default", **data},
        metadata={},
        task_id="tsk_old",
        payload_version=0,
    )


def test_every_source_bound_op_names_the_statuses_that_wait_for_it() -> None:
    """A new source-bound op says when its source still waits, in real statuses."""
    bound = {op for op, cat in OPERATION_RECOVERY_CATEGORY.items() if cat == "source_bound"}
    assert set(SOURCE_STATUSES_WAITING_ON) == bound
    named = frozenset().union(*SOURCE_STATUSES_WAITING_ON.values())
    assert named <= {status.value for status in SourceStatus}


@pytest.mark.parametrize(
    ("operation", "status"),
    [
        (OP_EXTRACT_CHUNK, "committed"),
        (OP_EXTRACT_CHUNK, "extracted"),
        (OP_INDEX_DOCUMENT, "extracting"),
        (OP_IMPORT_ANALYSIS, "awaiting_confirmation"),
        (OP_IMPORT_ANALYSIS, "extracting"),
        (OP_IMPORT_COMMIT, "committed"),
    ],
)
def test_a_leftover_task_leaves_a_healthy_source_alone(
    db_adapter: SqliteAdapter, patched_adapter_factory: None, operation: str, status: str
) -> None:
    _source(db_adapter, status)
    _recover(operation, source_id="src")

    row = db_adapter.get_source("src", "default")
    assert row is not None
    assert (row["status"], row["error_message"]) == (status, None)


@pytest.mark.parametrize(("job_id", "status"), [("old", "extracting"), ("new", "error")])
def test_a_chunk_task_of_a_replaced_job_leaves_the_new_one_running(
    db_adapter: SqliteAdapter, patched_adapter_factory: None, job_id: str, status: str
) -> None:
    _source(db_adapter, "extracting", current_extraction_job_id="new")
    _recover(OP_EXTRACT_CHUNK, source_id="src", job_id=job_id)

    row = db_adapter.get_source("src", "default")
    assert row is not None and row["status"] == status


def test_an_imported_source_stays_committed_and_shows_its_search_is_degraded(
    db_adapter: SqliteAdapter, patched_adapter_factory: None
) -> None:
    _source(db_adapter, "committed")
    _recover(OP_INDEX_IMPORTED_SOURCE, source_id="src")

    row = db_adapter.get_source("src", "default")
    assert row is not None
    assert (row["status"], row["vector_indexing_status"]) == ("committed", "degraded")


@pytest.mark.parametrize("status", ["active", "completed"])
def test_a_leftover_chat_task_leaves_an_answered_chat_alone(
    db_adapter: SqliteAdapter, patched_adapter_factory: None, status: str
) -> None:
    with db_adapter.transaction():
        assert db_adapter.session is not None
        db_adapter.session.add(Chat(id="chat", database_name="default", title="t", status=status))
    _recover(OP_CHAT_BACKGROUND, chat_id="chat")

    with db_adapter.transaction():
        assert db_adapter.session is not None
        row = db_adapter.session.get(Chat, "chat")
        assert row is not None and row.status == status
