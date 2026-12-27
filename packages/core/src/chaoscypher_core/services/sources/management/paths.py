# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Where versions up to 0.8.0 kept the text of each source as it was read.

Nothing writes or reads the file any more: the text is in ``sources.full_text``. The
path is still needed to delete the old files with their sources
(``services/sources/source_folders.py``).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from chaoscypher_core.exceptions import NotFoundError
from chaoscypher_core.utils.safe_paths import PathOutsideSandboxError, resolve_within


if TYPE_CHECKING:
    from chaoscypher_core.settings import PathSettings


def get_original_text_path(source_id: str, data_dir: Path) -> Path:
    """Return where an older version kept a source's text as it was read.

    Layout::

        <data_dir>/sources/<source_id>/original.txt

    The folder is shared by every database.

    Args:
        source_id: The source UUID (used as the sub-directory name).
        data_dir: Application data root (``settings.data_dir``).

    Returns:
        ``Path`` object for the text file, whether it exists or not.

    """
    return Path(data_dir) / "sources" / source_id / "original.txt"


def resolve_source_file(
    filepath: str | None, *, source_id: str, paths: PathSettings, database_name: str
) -> str:
    """The file of a source, once it is known to lie in one of the upload folders.

    Those are the database's own ``sources`` folder, where every upload is staged, and
    the MCP folder, whose files an agent's import reads in place. A worker reads what
    this returns into chunks a caller can fetch, so nothing else in the data directory
    (the secrets, another database) may pass, by a ``..`` or a link either.

    Args:
        filepath: The path on the source row.
        source_id: The source, for the message when it has no file.
        paths: The path settings the folders come from.
        database_name: The database that holds the source.

    Returns:
        The file's own path, with every link followed: the one that was checked.

    Raises:
        NotFoundError: The source has no file, or it is gone.
        PathOutsideSandboxError: The file lies outside the upload folders.

    """
    if not filepath:
        msg = "Source file"
        raise NotFoundError(msg, source_id)
    file = Path(filepath).absolute()
    staging = Path(paths.data_dir) / paths.databases_subdir / database_name / "sources"
    roots = (staging, paths.mcp_dir)
    if ".." not in file.parts and not file.exists():
        lexical = file.resolve()
        if any(lexical.is_relative_to(root.resolve()) for root in roots):
            msg = "Source file"
            raise NotFoundError(msg, file.name)
    for root in roots:
        try:
            return str(resolve_within(root, file))
        except PathOutsideSandboxError:
            continue
    raise PathOutsideSandboxError(filepath, str(staging))
