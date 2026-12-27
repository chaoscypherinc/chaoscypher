# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Shared utilities for quality CLI commands.

This module provides common functions used across quality CLI commands
to avoid code duplication.
"""

from typing import TYPE_CHECKING, Any

import structlog

# Every batch quality command wants the whole source set; see the constant's docstring.
from chaoscypher_core.constants import SOURCE_FETCH_LIMIT
from chaoscypher_core.services.quality import build_entity_chunk_mentions


if TYPE_CHECKING:
    from chaoscypher_cli.context import CLIContext

logger = structlog.get_logger(__name__)


__all__ = [
    "SOURCE_FETCH_LIMIT",
    "build_entity_chunk_mentions",
    "get_quality_config",
    "load_source_extraction",
]


def get_quality_config(domain: str | None, ctx: CLIContext) -> dict[str, Any]:
    """Load the quality configuration of the source's stack (``quality_config_of``).

    Args:
        domain: The source's ``extraction_domain`` (a pack's name or the packs' label), or None.
        ctx: The command's context: its settings name the folder of the user's own packs.

    Returns:
        Quality scoring configuration dict, or empty dict if not found.
    """
    from chaoscypher_core.services.sources.engine.extraction.domain_resolver import (
        quality_config_of,
    )

    return quality_config_of(domain, settings=ctx.settings, database_name=ctx.database_name)


def load_source_extraction(
    adapter: Any, source_id: str, database_name: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load a source's extracted entities and relationships.

    Per-source extraction rows live in the dedicated ``source_entities`` /
    ``source_relationships`` tables (the old ``sources.extraction_results``
    JSON column no longer exists), so read them through the adapter's
    table-backed accessors — the same surface Cortex and Neuron score from.

    Args:
        adapter: Storage adapter exposing ``list_source_entities`` /
            ``list_source_relationships``.
        source_id: Source to load.
        database_name: Database scope.

    Returns:
        Tuple of ``(entities, relationships)`` in extraction order.
    """
    entities = adapter.list_source_entities(source_id, database_name)
    relationships = adapter.list_source_relationships(source_id, database_name)
    return entities, relationships
