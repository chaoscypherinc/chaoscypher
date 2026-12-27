# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Which build of an embedder a kept index was made with.

A model id does not name its weights: after the embedder is pulled again, an
index kept from the old weights would be searched with vectors from the new
ones, and no field of the row would say so.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.adapters.embedding.factory import resolve_ollama_base_url
from chaoscypher_core.benchmark.reference import split_model_id


if TYPE_CHECKING:
    from chaoscypher_core.settings import EngineSettings


logger = structlog.get_logger(__name__)

CURRENT_BUILD = "embedder_build"
"""A row's ``extras`` field: the build that embedded its questions; None when the host told none."""

INDEX_BUILD = "index_embedder_build"
"""A row's ``extras`` field: the build the searched index says it was made with."""

UNRECORDED = "unrecorded"
"""What :data:`INDEX_BUILD` holds for an index that does not name its build."""


def build_extras(current: str | None, index: str | None) -> dict[str, Any]:
    """What a row records about the embedder: its build now, and what the index itself says.

    Two fields, because an index that names no build is served to every build
    (:func:`same_build`): the current one says nothing about its vectors.
    """
    return {CURRENT_BUILD: current, INDEX_BUILD: index or UNRECORDED}


def no_builds() -> dict[str, Any]:
    """The same fields for a row that searched no index (a pinned run, one that failed first)."""
    return {CURRENT_BUILD: None, INDEX_BUILD: None}


async def embedder_build(embedder: str, settings: EngineSettings) -> str | None:
    """The digest of ``embedder`` (``provider/model``) on the embedding host; None when unknown.

    Only Ollama reports one, and a host that cannot be asked reports none.
    """
    from chaoscypher_core.adapters.llm.providers.ollama_provider import ollama_model_build

    provider, model = split_model_id(embedder)
    if provider != "ollama":
        return None
    build = await ollama_model_build(resolve_ollama_base_url(settings), model, parameters=False)
    digest = build.get("digest")
    return str(digest) if digest else None


def same_build(recorded: str | None, current: str | None, *, index: str) -> bool:
    """Whether an index recorded with build ``recorded`` serves an embedder of build ``current``.

    An index kept from before builds were recorded is served, with a warning:
    rebuilding it would leave every pin made from it behind.
    """
    if recorded is None and current is not None:
        logger.warning("benchmark_index_embedder_build_unrecorded", index=index)
    return recorded is None or current is None or recorded == current


__all__ = [
    "CURRENT_BUILD",
    "INDEX_BUILD",
    "UNRECORDED",
    "build_extras",
    "embedder_build",
    "no_builds",
    "same_build",
]
