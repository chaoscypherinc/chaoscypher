# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Delete the files of a source whose row is gone.

A source has up to two folders in its database's folder, each named after its id:
the uploaded file (``<database>/sources/``) and the page images made from it
(``<database>/images/``). Versions up to 0.8.0 also kept the text as it was read, in
``<data_dir>/sources/<id>/original.txt``, a folder shared by every database.
"""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING, NamedTuple

import structlog

from chaoscypher_core.utils.safe_paths import PathOutsideSandboxError


if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


logger = structlog.get_logger(__name__)


class SourceFilesDeletion(NamedTuple):
    """What deleting the files of one source did."""

    deleted: bool = False
    """Files were there, and all of them are gone."""
    left: bool = False
    """Some could not be deleted."""
    text_deleted: bool = False
    """The text an older version kept was there, and is gone."""


def _another_database_has(source_id: str, databases_dir: Path, database_name: str) -> bool:
    """Whether another database has an upload of this id (a database folder copied by hand)."""
    if not databases_dir.is_dir():
        return False
    return any(
        entry.name != database_name and os.path.lexists(entry / "sources" / source_id)
        for entry in databases_dir.iterdir()
    )


def _delete_folder(folder: Path) -> bool:
    """Delete a folder, or the link in its place; False when there is none."""
    if not os.path.lexists(folder):
        return False
    if folder.is_symlink():
        folder.unlink()
    else:
        shutil.rmtree(folder)
    return True


def _delete_text(text: Path) -> bool:
    """Delete the text an older version kept, and its folder once empty; False when there is none.

    Nothing else in the shared folder is touched.
    """
    folder = text.parent
    if folder.is_symlink():
        folder.unlink()
        return True
    if not os.path.lexists(text):
        return False
    text.unlink()
    if not any(folder.iterdir()):
        folder.rmdir()
    return True


def delete_source_folders(
    source_id: str, *, staging_dir: Path, data_dir: Path, database_name: str
) -> SourceFilesDeletion:
    """Delete the files of one source. Call it after the row's delete is committed.

    Only what is named after the id is touched, never the row's ``filepath``: that
    can name a file of the person's own, read in place. A link is removed, not
    followed. The old text is shared by every database, so it stays while another
    database has an upload of the same id; the last one to go takes it.

    The upload folder goes last, and only when the rest is gone: the sweep
    (``cleanup_orphan_source_files``) finds what is left by that folder.

    Args:
        source_id: The deleted source's id.
        staging_dir: The database's upload folder (``<database>/sources``).
        data_dir: The application's data folder.
        database_name: The database the source was in.

    Returns:
        What was deleted and whether files are left.

    """
    from chaoscypher_core.operations.importing.indexing_handler import vision_images_dir
    from chaoscypher_core.services.sources.management.paths import get_original_text_path

    try:
        # Refuses an id that is not one plain folder name.
        images = vision_images_dir(data_dir, database_name, source_id)
    except PathOutsideSandboxError:
        logger.warning(
            "source_folders_refused_unsafe_id", source_id=source_id, database_name=database_name
        )
        return SourceFilesDeletion(left=True)

    text_deleted = False
    try:
        images_deleted = _delete_folder(images)
        if not _another_database_has(source_id, images.parents[2], database_name):
            text_deleted = _delete_text(get_original_text_path(source_id, data_dir))
        upload_deleted = _delete_folder(staging_dir / source_id)
    except OSError as exc:
        logger.warning(
            "source_folder_delete_failed",
            source_id=source_id,
            path=str(exc.filename),
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        return SourceFilesDeletion(left=True, text_deleted=text_deleted)
    return SourceFilesDeletion(
        deleted=images_deleted or text_deleted or upload_deleted, text_deleted=text_deleted
    )


def delete_folders_of_sources(
    source_ids: Iterable[str] | None, *, staging_dir: Path, data_dir: Path, database_name: str
) -> dict[str, int | None]:
    """Delete the files of every source a reset has removed.

    Never raises for a file: the rows are gone, so running the reset again would not
    find these sources. The worker's sweep deletes what is left.

    Args:
        source_ids: The ids, or None when the reset could not list them.
        staging_dir: The database's upload folder (``<database>/sources``).
        data_dir: The application's data folder.
        database_name: The database the sources were in.

    Returns:
        ``uploads_deleted`` and ``uploads_left``, each a number of sources, and
        ``old_texts_deleted``, the number of texts an older version had kept. All
        None when the ids are not known: files may remain, and nobody knows how many.

    """
    if source_ids is None:
        logger.warning("source_folders_not_looked_up", database_name=database_name)
        return {"uploads_deleted": None, "uploads_left": None, "old_texts_deleted": None}
    results = [
        delete_source_folders(
            source_id, staging_dir=staging_dir, data_dir=data_dir, database_name=database_name
        )
        for source_id in source_ids
    ]
    deleted = sum(result.deleted for result in results)
    left = sum(result.left for result in results)
    texts = sum(result.text_deleted for result in results)
    logger.info(
        "source_folders_deleted",
        database_name=database_name,
        deleted_count=deleted,
        left_count=left,
        old_texts_count=texts,
    )
    return {"uploads_deleted": deleted, "uploads_left": left, "old_texts_deleted": texts}
