# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Template embedding regeneration handler (LLM queue).

Registers a handler on the LLM queue that regenerates vector embeddings
for graph templates: all of them via ``POST /api/v1/templates/embeddings``
(typically after importing templates or changing the embedding model), or the
ones a save gave a new name or description (``queue_template_embeddings``).
"""

import asyncio
from typing import TYPE_CHECKING, Any

from chaoscypher_core.constants import QUEUE_LLM
from chaoscypher_core.queue import queue_client
from chaoscypher_core.services.graph.management.embedding import embed_template
from chaoscypher_core.utils.logging.app_config import get_logger


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.repos import GraphRepository, SearchRepository
    from chaoscypher_core.app_config import Settings

logger = get_logger(__name__)

__all__ = ["register_template_embedding_handler"]


def register_template_embedding_handler(
    graph_repository: GraphRepository,
    search_repository: SearchRepository,
    settings: Settings,
    current_database: str,
) -> None:
    """Register the template embedding regeneration handler.

    Args:
        graph_repository: Graph repository for template operations.
        search_repository: Search repository for indexing.
        settings: Application settings.
        current_database: Current database name.

    """
    batch_size = settings.batching.template_embedding_batch_size

    async def regenerate_template_embeddings_handler(
        data: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """Regenerate embeddings for all templates, or the ones the task names.

        Args:
            data: Task data containing database_name and, for some templates
                only, template_ids.
            metadata: Task metadata (unused).
            task_id: Task ID from queue.

        Returns:
            Result dictionary with count and status.

        """
        from chaoscypher_core.exceptions import VectorSearchOff
        from chaoscypher_core.repo_factories import get_embedding_service
        from chaoscypher_core.services.graph.management.embedding import TemplateEmbeddingService
        from chaoscypher_neuron.handlers import validate_database_name

        db_name = validate_database_name(data.get("database_name"), current_database)
        logger.info("regenerate_template_embeddings_started", database_name=db_name)

        try:
            # ALL templates, including those of currently-disabled sources:
            # a regeneration pass that skips them leaves old-model vectors
            # behind, and re-enabling the source would then mix embedding
            # models within one search space.
            templates = graph_repository.list_templates(include_disabled_sources=True)
            if (wanted := data.get("template_ids")) is not None:
                templates = [t for t in templates if t.id in wanted]

            if not templates:
                return {
                    "success": True,
                    "count": 0,
                    "message": "No templates found",
                }

            embedding_provider = get_embedding_service()
            if embedding_provider is None:
                # Answered, not raised: a retry would find the switch off again.
                message = VectorSearchOff("Embedding the templates").message
                logger.info("regenerate_template_embeddings_vector_search_off")
                return {"success": False, "count": 0, "message": message}
            template_service = TemplateEmbeddingService(embedding_provider)

            updated = 0
            failed = 0
            last_error: Exception | None = None
            for i, template in enumerate(templates):
                # Yield between batches to avoid blocking LLM queue
                if i > 0 and i % batch_size == 0:
                    logger.debug(
                        "template_embedding_progress",
                        processed=i,
                        total=len(templates),
                    )
                    await asyncio.sleep(0)
                try:
                    if not await embed_template(
                        template,
                        template_service,
                        graph=graph_repository,
                        search=search_repository,
                    ):
                        continue
                    updated += 1
                    logger.debug(
                        "template_embedding_generated",
                        template_id=template.id,
                        template_name=template.name,
                    )
                except Exception as exc:
                    # Per-template isolation: one bad template must not force
                    # a full-batch retry that re-embeds every template that
                    # already succeeded — or, if it keeps failing, dead-letter
                    # the batch with the tail never processed.
                    failed += 1
                    last_error = exc
                    logger.exception(
                        "template_embedding_failed",
                        template_id=template.id,
                        template_name=template.name,
                    )

            if failed and not updated and last_error is not None:
                # Nothing succeeded — systemic failure (provider down, bad
                # credentials). Re-raise the original error so
                # _execute_handler classifies transient vs permanent and the
                # queue retry applies.
                raise last_error

            logger.info(
                "regenerate_template_embeddings_completed",
                database_name=db_name,
                templates_updated=updated,
                templates_failed=failed,
                total_templates=len(templates),
            )

            return {
                "success": True,
                "count": updated,
                "failed": failed,
                "total": len(templates),
                "message": f"Generated embeddings for {updated} templates",
            }

        except Exception as e:
            logger.exception(
                "regenerate_template_embeddings_failed",
                error=str(e),
            )
            # Re-raise so _execute_handler can classify the error and
            # retry transient failures (LLM timeouts, network errors).
            raise

    queue_client.register_handlers(
        QUEUE_LLM, {"regenerate_template_embeddings": regenerate_template_embeddings_handler}
    )
