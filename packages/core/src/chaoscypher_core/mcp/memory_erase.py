# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""What ``forget`` erases beyond the memory's rows, and what its answer says is left.

Deleting a memory clears the database's own traces of it on every delete path
(``SourceService.delete_source``: the graph snapshot, the full-text indexes, the log).
What only ``forget`` clears is the LLM cache (:func:`erase_cached`): the answers a build that
still cached them left there, found by when the memory was made and linked, and the vectors
made outside a memory's own calls (a re-embed of the whole database), found by its text. That
runs before the delete: stopped in between, the memory is still there to be forgotten again.

Copies made before (backups, exports, chats, workflow runs) are other records and stay:
:data:`COPIES_STAY`, in every confirmed answer.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import structlog

from chaoscypher_core.cache import wiring
from chaoscypher_core.services.search.engine.index import chunk_embedding_text
from chaoscypher_core.services.sources.engine.deduplication.embedding_generator import (
    node_embedding_text,
)
from chaoscypher_core.utils.logging.privacy import log_failure


if TYPE_CHECKING:
    from collections.abc import Iterable

    from chaoscypher_core.adapters.sqlite.repos.memory_link import LinkRow
    from chaoscypher_core.bootstrap import Engine

logger = structlog.get_logger(__name__)

COPIES_STAY = "Backups, exports and chats made before keep their copies."
CACHE_LEFT = "Not erased: its answers in the LLM cache. Clear the cache to erase them."
INDEX_LEFT = "Not erased yet: its words in the search index. The next memory call erases them."
LOG_LEFT = (
    "Not erased yet: old pages in the database's log, which another process is using. "
    "The next memory call erases them."
)
FREE_SPACE_LEFT = (
    "Not erased: copies an older version may have left in the database file. "
    "Run `chaoscypher db compact` once to erase them."
)
OLD_PAGES_LEFT = (
    "Not erased yet: copies an older version may have left in the database file. "
    "Close the other program that is using the database; the next memory call then erases them."
)
_LEFT = {
    "index": INDEX_LEFT,
    "log": LOG_LEFT,
    "free_space": FREE_SPACE_LEFT,
    "old_pages": OLD_PAGES_LEFT,
}

_OWED_WAIT_MS = 100
"""A memory call that pays an owed erase waits this long for other processes, then goes on."""


def _embedded_texts(engine: Engine, source_id: str) -> set[str]:
    """What a memory's vectors were made from: its chunks, and the names it states as they read now."""
    page_size = engine.settings.batching.chunk_fetch_limit
    texts: set[str] = set()
    page = 1
    while True:
        chunks, total = engine.storage_adapter.get_chunks_by_source(
            source_id, page=page, page_size=page_size
        )
        texts.update(chunk_embedding_text(chunk) for chunk in chunks)
        if not chunks or page * page_size >= total:
            break
        page += 1
    graph = engine.graph_repository
    for node_id in graph.member_node_ids(source_id):
        node = graph.get_node(node_id, include_embedding=False)
        if node is not None:
            texts.add(node_embedding_text(node))
    return texts


async def erase_cached(engine: Engine, row: LinkRow | None) -> bool:
    """Erase what the caches stored during a memory's link, and the vectors of its text.

    Args:
        engine: The engine of the memory's database.
        row: The memory's link row; None when it could not be read, so nothing says when.

    Returns:
        Whether nothing of it is left in the caches.
    """
    if row is None or row.created_at is None:
        return False
    source_id = row.id
    start = row.created_at.timestamp()
    end = (row.linked_at or datetime.now(UTC)).timestamp()

    async def answers() -> bool:
        return await asyncio.to_thread(wiring.erase_between, engine.settings, start, end)

    async def vectors() -> bool:
        texts = _embedded_texts(engine, source_id)
        return await asyncio.to_thread(wiring.erase_vectors, engine.settings, texts)

    erased = True
    for erase in (answers, vectors):  # one that fails never keeps the other from running
        try:
            erased = await erase() and erased
        except Exception as error:  # nor the memory from going
            log_failure(logger, "memory_cache_erase_failed", error, source_id=source_id)
            erased = False
    return erased


def left_lines(*, cached_erased: bool, left_on_disk: Iterable[str]) -> list[str]:
    """One line per place that still holds something of the forgotten memory."""
    return [*([] if cached_erased else [CACHE_LEFT]), *(_LEFT[part] for part in left_on_disk)]


async def pay_owed(engine: Engine) -> None:
    """Finish what an earlier forget could not erase (each memory call asks; usually nothing)."""
    search = engine.search_repository
    try:
        if search.erase_owed:
            await asyncio.to_thread(search.erase_deleted_text, wait_ms=_OWED_WAIT_MS)
    except Exception as error:  # the call itself goes on, and the debt stays
        log_failure(logger, "memory_owed_erase_failed", error)


__all__ = [
    "CACHE_LEFT",
    "COPIES_STAY",
    "FREE_SPACE_LEFT",
    "INDEX_LEFT",
    "LOG_LEFT",
    "OLD_PAGES_LEFT",
    "erase_cached",
    "left_lines",
    "pay_owed",
]
