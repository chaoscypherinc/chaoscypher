# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Periodic cleanup of the files of sources that no longer exist.

``upload_source`` writes the staged file under ``staging_dir/<source_id>/``
before committing the ``SourceRow``. The in-process ``except`` branch in
``upload_source`` calls ``_cleanup_staged_file`` to remove the file when
an exception fires. But a hard kill (SIGKILL, OOM, container crash)
between the write and the row commit leaves a directory with no matching
row — and these accumulate until they fill disk. A delete or a reset that
could not delete a source's files, or was killed before it did, leaves the
same, and a page rendered while its source is deleted leaves a folder of
page images (``<database>/images/<source_id>/``) with no upload folder.

This module provides the sweep that closes that gap:

1. List every immediate child directory of the upload and the images folder.
2. Diff against ``adapter.list_source_ids(database_name)``.
3. For each unmatched id, age-gate against ``retention_seconds`` (the newest
   mtime of its directories) so in-flight uploads aren't reaped mid-commit.
4. Remove the survivors with ``delete_source_folders``, which also takes the
   text an older version kept of the same source.

Best-effort throughout — a per-directory failure is logged and skipped;
the loop continues so one bad directory doesn't block the rest.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import structlog

from chaoscypher_core.services.sources.source_folders import delete_source_folders


logger = structlog.get_logger(__name__)


def _newest_mtimes(folders: list[Path]) -> dict[str, float]:
    """The source ids that have a directory in ``folders``, each with its newest mtime."""
    newest: dict[str, float] = {}
    for folder in folders:
        if not folder.is_dir():
            continue
        for entry in folder.iterdir():
            if not entry.is_dir():
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError as exc:
                logger.warning(
                    "orphan_files_stat_failed",
                    path=str(entry),
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )
                mtime = float("inf")  # age unknown: keep it for now
            newest[entry.name] = max(mtime, newest.get(entry.name, 0.0))
    return newest


def cleanup_orphan_source_files(
    *,
    staging_dir: Path,
    data_dir: Path,
    adapter: Any,
    database_name: str,
    retention_seconds: int,
    should_stop: Callable[[], bool] = lambda: False,
) -> int:
    """Remove the files of ids with no matching SourceRow, age-gated.

    Args:
        staging_dir: ``settings.database_dir / "sources"`` for the active
            database. Each top-level entry is expected to be a directory
            named after a SourceRow.id.
        data_dir: The application's data folder, where the database's page
            images are and an older version kept the texts.
        adapter: Storage adapter exposing ``list_source_ids(database_name)``.
        database_name: Active database name (multi-DB isolation).
        retention_seconds: Age threshold. Ids with a directory newer than
            ``now - retention_seconds`` are skipped — this preserves
            in-flight uploads where the file landed but the row hasn't
            committed yet.
        should_stop: Asked before each source's files; True ends the pass
            there and leaves the rest for the next one.

    Returns:
        Number of orphaned sources whose files were removed. Zero is the common case.
    """
    images_dir = Path(data_dir) / "databases" / database_name / "images"
    # Before the ids: a source uploaded in between is then in the ids, not an orphan.
    found = _newest_mtimes([staging_dir, images_dir])
    if not found:
        return 0

    try:
        valid_ids = adapter.list_source_ids(database_name)
    except Exception as exc:
        logger.warning(
            "orphan_files_list_source_ids_failed",
            staging_dir=str(staging_dir),
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        return 0

    now = time.time()
    deleted_count = 0
    old_texts_count = 0

    for source_id, mtime in found.items():
        if should_stop():
            logger.info("orphan_files_cleanup_stopped_early", deleted_count=deleted_count)
            break
        if source_id in valid_ids or mtime > now - retention_seconds:
            continue
        result = delete_source_folders(
            source_id, staging_dir=staging_dir, data_dir=data_dir, database_name=database_name
        )
        old_texts_count += result.text_deleted
        if result.deleted:
            deleted_count += 1
            logger.info(
                "orphan_source_file_removed", source_id=source_id, age_seconds=int(now - mtime)
            )

    if old_texts_count:
        logger.info("orphan_old_texts_removed", database_name=database_name, count=old_texts_count)
    return deleted_count
