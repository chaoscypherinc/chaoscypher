# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Template Embedding Service.

Generates embeddings for templates using the embedding provider.
Enables semantic search over template names and descriptions.
"""

from typing import TYPE_CHECKING

import structlog

from chaoscypher_core.utils.template_words import template_embedding_text


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.repos import GraphRepository, SearchRepository
    from chaoscypher_core.models import Template
    from chaoscypher_core.ports.embedding import EmbeddingProviderProtocol

logger = structlog.get_logger(__name__)


class TemplateEmbeddingService:
    """Generates embeddings for templates.

    Uses the configured embedding provider to create vector representations
    of template names and descriptions for semantic search.
    """

    def __init__(self, embedding_service: EmbeddingProviderProtocol) -> None:
        """Initialize with embedding provider.

        Args:
            embedding_service: Embedding provider for generating vectors.

        """
        self._embedding_service = embedding_service

    async def generate_embedding(self, name: str, description: str | None) -> list[float]:
        """Generate embedding for a template's name and description.

        Args:
            name: Template name.
            description: Optional template description.

        Returns:
            List of floats representing the embedding vector.

        """
        result = await self._embedding_service.embed(template_embedding_text(name, description))

        logger.debug(
            "template_embedding_generated",
            name=name,
            dimensions=len(result.embedding),
        )

        return result.embedding

    def get_embedding_model(self) -> str:
        """Get the name of the configured embedding model.

        Returns:
            Model name string.

        """
        return self._embedding_service.model_name


async def embed_template(
    template: Template,
    embeddings: TemplateEmbeddingService,
    *,
    graph: GraphRepository,
    search: SearchRepository,
) -> bool:
    """Embed one template and store its vector; whether there is one now.

    The graph row and the search row are written in one transaction on the
    graph repository's own session, after the model has answered: an engine's
    storage adapter has another session, and a transaction on that one would
    leave the search row uncommitted. Sharing the session also makes an index failure
    propagate: without one ``index_template`` only logs it, and nothing would
    repair a template with a vector on one side alone. One deleted meanwhile
    gets no search row.
    """
    embedding = await embeddings.generate_embedding(template.name, template.description)
    if not embedding:
        return False
    with graph.write_locked():
        stored = graph.update_template(
            template.id,
            {
                "embedding": embedding,
                "embedding_model": embeddings.get_embedding_model(),
                "embedding_dimensions": len(embedding),
            },
        )
        if stored is None:
            return False
        search.index_template(template.id, embedding, session=graph.session)
    return True


__all__ = ["TemplateEmbeddingService", "embed_template"]
