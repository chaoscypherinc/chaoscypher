# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Re-import a site page whose text changed, in place (spec 2026-10-22, decision 7).

The page keeps its source id. In one transaction, under the writer lock from its
first read, its graph rows go through the existing release path,
``force_re_extract`` (the source's memberships released and the nodes and edges
only it attested deleted, survivors rebuilt from their other sources, the
extraction reset), the new content is staged over the page's file and the row
goes back to ``pending``. A failure in there leaves the page as it was: its
file, its row and its facts. A process killed in there leaves the file's copy
beside it, and the page's next check puts it back
(:func:`put_back_page_file`).

Then comes the post-release refresh, the old chunk vectors leave the search
index, and indexing is queued exactly as an upload queues it, so the page runs
the whole pipeline again under its stored upload options (in a process with no
queue the page is left ``pending`` for that process's pipeline). A refresh that
fails or is cancelled never keeps the page from the queue: what it had left goes
to the queue as well. A page that cannot be queued is put in error, as an upload is.
"""

from __future__ import annotations

import contextlib
import glob
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import ConflictError, ExternalServiceError, NotFoundError
from chaoscypher_core.models import SourceErrorStage, SourceStatus
from chaoscypher_core.operations.sources.url_fetch_handler import page_suffix
from chaoscypher_core.services.graph.management.release import (
    LazyEmbedder,
    refresh_after_release,
)
from chaoscypher_core.services.graph.management.source import (
    remove_chunk_vectors,
    source_chunk_ids,
)
from chaoscypher_core.services.sources.management.re_extraction import force_re_extract
from chaoscypher_core.services.sources.web import FetchedPage, page_names
from chaoscypher_core.utils.file_hash import file_sha256
from chaoscypher_core.utils.id import generate_hex_id


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
    from chaoscypher_core.models import ReleasedRows
    from chaoscypher_core.ports.embedding import EmbeddingProviderProtocol
    from chaoscypher_core.ports.search import SearchRepositoryProtocol
    from chaoscypher_core.ports.storage_sites import SitePageRecord
    from chaoscypher_core.settings import EngineSettings


logger = structlog.get_logger(__name__)


class PageChangedMeanwhileError(ConflictError):
    """The page's row is no longer the one the check compared: another run has it."""


def _release_embedder(engine_settings: EngineSettings | None) -> LazyEmbedder:
    """The provider the post-release refresh re-embeds with, built only if a node went stale.

    Built through ``embedding_provider_for``: None with vector search off, and
    the refresh then re-indexes the stale nodes for keywords only.
    """

    def build() -> EmbeddingProviderProtocol | None:
        from chaoscypher_core.adapters.embedding import embedding_provider_for

        if engine_settings is None:
            raise ExternalServiceError("embedding", "no engine settings to build a provider from")
        return embedding_provider_for(engine_settings)

    return LazyEmbedder(build=build, owned=True)


def _leftovers(path: Path, source_id: str) -> list[Path]:
    """What a killed re-import left beside ``path``, the page's file.

    The copy it took (``<file>.<id>.kept``), a text half written
    (``<file>.<id>.new``), and the same page under another extension: the new
    file before its commit, the old one after it. That last one is looked for
    only in the page's own staging folder, named by its id: elsewhere it could
    be another page's file.
    """
    name = path.stem if path.parent.name == source_id else path.name
    return sorted(found for found in path.parent.glob(f"{glob.escape(name)}.*") if found != path)


def _file_hash(path: Path) -> str | None:
    """The sha256 ``SourceRow.content_hash`` stores for the file, or None when it is not there."""
    return file_sha256(path) if path.is_file() else None


def _settle_file(source_id: str, path: Path, content_hash: str | None) -> None:
    """Make the page's file the one its row names again, and drop what a killed re-import left.

    Called under the writer lock, so no re-import that is still running owns
    these files. The row decides: a copy goes back only when it is the text the
    row names and the file is not (killed before the commit); beside a file the
    row names (killed after it), the copy is only removed.
    """
    leftovers = _leftovers(path, source_id)
    if leftovers and content_hash and _file_hash(path) != content_hash:
        for copy in leftovers:
            if copy.suffix == ".kept" and _file_hash(copy) == content_hash:
                copy.replace(path)
                logger.warning("site_page_file_put_back", source_id=source_id)
                break
    for leftover in leftovers:
        leftover.unlink(missing_ok=True)


def put_back_page_file(storage: SqliteAdapter, source_id: str, database_name: str) -> None:
    """Undo a file change whose re-import never committed; nothing left over, nothing locked."""
    row = storage.get_source(source_id, database_name)
    if row is None or not row["filepath"]:
        return
    if not _leftovers(Path(row["filepath"]), source_id):
        return
    with storage.write_locked():
        row = storage.get_source(source_id, database_name)
        if row is not None and row["filepath"]:
            _settle_file(source_id, Path(row["filepath"]), row["content_hash"])


def _replace_page(
    seen: SitePageRecord,
    page: FetchedPage,
    *,
    storage: SqliteAdapter,
    with_chunk_ids: bool,
    engine_settings: EngineSettings | None,
    settings: Any,
    database_name: str,
) -> tuple[ReleasedRows, list[str]]:
    """Release the page's facts and stage its new text, all or nothing: (what went, its old chunks' ids).

    The page's file is copied first, so a disk with no room for the copy fails
    before anything is changed; putting it back is a rename, which needs no room
    and happens under the lock. A page whose Content-Type now has another loader
    is staged under that loader's extension (``page_suffix``), beside the old
    file, which goes once the new row is in.
    """
    source_id = seen["id"]
    kept: Path | None = None
    try:
        with storage.write_locked():
            row = storage.get_source(source_id, database_name)
            if row is None or not row["filepath"]:
                raise NotFoundError("Source", source_id)
            if (row["status"], row["content_hash"]) != (seen["status"], seen["content_hash"]):
                msg = "The page changed while it was being checked"
                raise PageChangedMeanwhileError(msg, details={"source_id": source_id})
            path = Path(row["filepath"])
            _settle_file(source_id, path, row["content_hash"])
            chunk_ids = (
                source_chunk_ids(storage, source_id, engine_settings) if with_chunk_ids else []
            )
            staged = path.with_suffix(page_suffix(page))
            if path.is_file():
                kept = path.with_name(f"{path.name}.{generate_hex_id()}.kept")
                shutil.copy2(path, kept)
            try:
                released = force_re_extract(
                    source_id=source_id,
                    database_name=database_name,
                    storage_adapter=storage,
                    settings=engine_settings,
                )
                storage.restage_site_page(
                    source_id,
                    database_name,
                    payload=page.payload,
                    content_hash=page.content_hash,
                    title=page_names(page.title, settings).title,
                    suffix=staged.suffix,
                )
            except BaseException:
                if kept is not None:
                    kept.replace(path)
                if staged != path:
                    staged.unlink(missing_ok=True)
                raise
    except BaseException:
        # The copy or the commit itself failed: the row says which file is right.
        with contextlib.suppress(Exception):
            put_back_page_file(storage, source_id, database_name)
        raise
    if kept is not None:
        kept.unlink(missing_ok=True)
    if staged != path:
        path.unlink(missing_ok=True)
    return released, chunk_ids


async def _refresh_search(
    released: ReleasedRows,
    *,
    storage: SqliteAdapter,
    operations_manager: Any,
    search_repository: SearchRepositoryProtocol | None,
    engine_settings: EngineSettings | None,
    settings: Any,
    database_name: str,
) -> bool:
    """The post-release refresh; what a failed or cancelled one left goes to the queue.

    The deleted nodes' search rows go here all the same, and the surviving nodes
    are queued to be embedded and indexed again. With no queue (or one that
    refused them) the rebuilt nodes lose their old vectors, which a rebuild of
    the search index would keep otherwise. Only a cancel is raised again.

    Returns:
        Whether the search index is up to date, or its rest is queued; False
        when only a rebuild (``site_runs.search_behind_line``) finishes it.
    """
    done = True
    try:
        await refresh_after_release(
            storage,
            database_name,
            released,
            embedder=_release_embedder(engine_settings),
            search=search_repository,
        )
    except BaseException as exc:
        nodes = sorted(released.stale_node_ids | released.resolve_node_ids)
        logger.exception("site_page_search_refresh_failed", nodes=len(nodes))
        try:
            if search_repository is not None and released.deleted_node_ids:
                search_repository.delete_nodes_batch(sorted(released.deleted_node_ids))
        except Exception:
            done = False
            logger.exception(
                "site_page_deleted_nodes_left_in_search", nodes=len(released.deleted_node_ids)
            )
        queued = not nodes
        if nodes and operations_manager is not None:
            try:
                await operations_manager.queue_index_imported_nodes(
                    nodes,
                    database_name=database_name,
                    priority=settings.priorities.background,
                    reembed=True,
                )
                queued = True
            except Exception:
                logger.exception("site_page_search_refresh_not_queued", nodes=len(nodes))
        if not queued:
            done = False
            _forget_vectors(storage, database_name, released)
        if not isinstance(exc, Exception):
            raise
    return done


def _forget_vectors(storage: SqliteAdapter, database_name: str, released: ReleasedRows) -> None:
    """Clear the vectors of the nodes whose text the release changed: they embed the old text.

    ``rebuild-search --embed-missing`` then embeds these nodes; it skips a node with a vector.
    """
    from chaoscypher_core.repo_factories import get_transaction_graph_repository

    try:
        get_transaction_graph_repository(storage, database_name).clear_node_embeddings(
            sorted(released.stale_node_ids)
        )
    except Exception:
        logger.exception("site_page_old_vectors_kept", nodes=len(released.stale_node_ids))


async def _queue_indexing(
    source_id: str,
    *,
    storage: SqliteAdapter,
    operations_manager: Any,
    settings: Any,
    database_name: str,
) -> None:
    """Queue the page's indexing as an upload does; one that cannot be queued is put in error."""
    row = storage.get_source(source_id, database_name)
    if row is None:
        raise NotFoundError("Source", source_id)
    if operations_manager is None:
        return
    try:
        await operations_manager.queue_import_indexing(
            file_id=source_id,
            file_info={**row, "generate_embeddings": True},
            database_name=database_name,
            priority=settings.priorities.background,
        )
    except Exception as exc:
        # No hash: the next check finds the page changed and sends it again.
        storage.update_file(
            source_id,
            database_name,
            {
                "status": SourceStatus.ERROR,
                "error_message": f"Failed to queue indexing: {exc!s}",
                "error_stage": SourceErrorStage.INDEXING,
                "content_hash": None,
            },
        )
        raise ExternalServiceError(
            service_name="Valkey", reason="Failed to queue indexing task"
        ) from exc


async def reimport_page_in_place(
    seen: SitePageRecord,
    page: FetchedPage,
    *,
    storage: SqliteAdapter,
    operations_manager: Any,
    search_repository: SearchRepositoryProtocol | None,
    engine_settings: EngineSettings | None,
    settings: Any,
    database_name: str,
) -> bool:
    """Replace a page's content with ``page`` and run it through the pipeline again.

    Args:
        seen: The page as the check read it (it keeps its id). Its status and
            hash are compared again under the writer lock.
        page: The page as fetched now (its hash differs from the row's).
        storage: The SQLite adapter (``force_re_extract`` needs its
            ``transaction()``).
        operations_manager: What queues indexing (``queue_import_indexing``),
            the upload path's own; ``None`` in a process with no queue (the
            CLI, the MCP server), which leaves the page ``pending`` for its
            own pipeline, as ``upload_file`` does there.
        search_repository: The search index (the refresh and the old chunk
            vectors); ``None`` skips both.
        engine_settings: The engine settings the release reads the graph's
            naming conventions under.
        settings: App settings (``paths`` for the title, ``priorities``).
        database_name: The database the page lives in.

    Returns:
        False when the search index still holds what the old text said and only
        a rebuild puts it right (see :func:`_refresh_search`), True otherwise.

    Raises:
        PageChangedMeanwhileError: Another run took the page since; nothing was changed.
        NotFoundError: The page is gone, or has no staged file.
        ExternalServiceError: Its new content is in, but indexing it could not be
            queued; the page is in error, saying so.
        Exception: Whatever stopped the replacement; the page is as it was.
    """
    source_id = seen["id"]
    released, chunk_ids = _replace_page(
        seen,
        page,
        storage=storage,
        with_chunk_ids=search_repository is not None,
        engine_settings=engine_settings,
        settings=settings,
        database_name=database_name,
    )
    if search_repository is not None:
        remove_chunk_vectors(search_repository, source_id, chunk_ids)

    async def queue_indexing() -> None:
        """Queue the page's indexing."""
        await _queue_indexing(
            source_id,
            storage=storage,
            operations_manager=operations_manager,
            settings=settings,
            database_name=database_name,
        )

    # Now, not at the next commit: the re-extraction reset the commit
    # counters, so that commit skips its own cleanup and never sees this release.
    try:
        search_done = await _refresh_search(
            released,
            storage=storage,
            operations_manager=operations_manager,
            search_repository=search_repository,
            engine_settings=engine_settings,
            settings=settings,
            database_name=database_name,
        )
    except BaseException:
        # Cancelled: the page is pending, and nothing else would send it on.
        with contextlib.suppress(Exception):
            await queue_indexing()
        raise
    await queue_indexing()
    logger.info(
        "site_page_reimported",
        source_id=source_id,
        nodes_deleted=len(released.deleted_node_ids),
        nodes_kept=len(released.touched_node_ids),
    )
    return search_done


__all__ = ["PageChangedMeanwhileError", "put_back_page_file", "reimport_page_in_place"]
