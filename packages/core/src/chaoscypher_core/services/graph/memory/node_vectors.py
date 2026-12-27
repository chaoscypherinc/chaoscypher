# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Embedding stored nodes again without caching what a memory says.

A node's text holds the names and descriptions its sources wrote. When a memory is one of
them the text is a person's words, and a cached vector of it would outlive the memory's
forget; the vectors of the other nodes stay cached.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from chaoscypher_core.models import is_memory_source
from chaoscypher_core.ports.search import attesting_sources
from chaoscypher_core.services.embedding_skips import SkippedText, embed_readable, tell_skipped
from chaoscypher_core.services.sources.engine.deduplication.embedding_generator import (
    node_embedding_text,
)
from chaoscypher_core.utils.logging.privacy import private_text_if


if TYPE_CHECKING:
    from collections.abc import Sequence

    from chaoscypher_core.models import Node
    from chaoscypher_core.ports.embedding import EmbeddingProviderProtocol
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol


async def embed_node_texts(
    repo: GraphRepositoryProtocol,
    nodes: Sequence[Node],
    provider: EmbeddingProviderProtocol,
    *,
    skipped: list[SkippedText] | None = None,
) -> list[list[float]]:
    """The vector of each node's text (:func:`node_embedding_text`), in the order of ``nodes``.

    The nodes a memory attests are embedded in a call of their own, as private text. In a
    mixed batch a vector the provider left out reads ``[]``; else the provider's list is
    returned as it is. A node whose text is longer than the model may read gets ``[]`` and
    goes into ``skipped``; left out, the person is told here (:func:`tell_skipped`).
    """
    sources = [attesting_sources(node) for node in nodes]
    named = {source_id for ids in sources for source_id in ids}
    fields = repo.memory_source_fields(named) if named else {}
    memories = {source_id for source_id in named if is_memory_source(fields.get(source_id, {}))}
    private = [not memories.isdisjoint(ids) for ids in sources]
    vectors: list[list[float]] = [[] for _ in nodes]
    too_long: list[SkippedText] = []
    for part in sorted(set(private)):
        rows = [i for i, is_private in enumerate(private) if is_private is part]
        texts = [node_embedding_text(nodes[i]) for i in rows]
        with private_text_if(part):
            embedded, refused = await embed_readable(provider, texts)
        too_long += [
            SkippedText.of("node", nodes[rows[k]].id, nodes[rows[k]].label, texts[k], reason)
            for k, reason in refused.items()
        ]
        if len(rows) == len(nodes):
            vectors = embedded
            break
        for i, vector in zip(rows, embedded, strict=False):
            vectors[i] = vector
    if skipped is None:
        tell_skipped(too_long)
    else:
        skipped.extend(too_long)
    return vectors


__all__ = ["embed_node_texts"]
