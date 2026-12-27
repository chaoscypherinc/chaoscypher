# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Generate Embedding Plugin - Text/Entity Embedding Generation.

Generates vector embeddings for text or graph entities (nodes/edges). Supports
multiple input modes and auto-updates nodes with generated embeddings.

Extracted from executors/vector_operations.py and converted to plugin architecture.
"""

from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import NotFoundError, OperationError, ValidationError
from chaoscypher_core.models import ElementKind
from chaoscypher_core.services.graph.management.release import reembed_nodes
from chaoscypher_core.services.sources.engine.deduplication.embedding_generator import (
    node_embedding_text,
)
from chaoscypher_core.utils.tool_schema import schema_enum


if TYPE_CHECKING:
    from chaoscypher_core.services.workflows.tools.plugins import ToolExecutionContext

logger = structlog.get_logger(__name__)


class EmbeddingPlugin:
    """Generate Embedding tool plugin.

    Generate embeddings for text or entities. Supports direct text input,
    entity objects, or entity IDs. Automatically updates nodes with embeddings
    when entity_id is provided.
    """

    @property
    def tool_id(self) -> str:
        """Stub implementation - not yet implemented."""
        return "ai.generate_embedding"

    @property
    def category(self) -> str:
        """Stub implementation - not yet implemented."""
        return "ai"

    @property
    def icon(self) -> str:
        """MUI icon name for UI display."""
        return "Hub"

    @property
    def name(self) -> str:
        """Stub implementation - not yet implemented."""
        return "Generate Embedding"

    @property
    def description(self) -> str:
        """Stub implementation - not yet implemented."""
        return "Generate vector embedding for text or graph entity"

    @property
    def input_schema(self) -> dict[str, Any]:
        """Stub implementation - not yet implemented."""
        return {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Direct text to embed"},
                "entity": {
                    "type": "object",
                    "description": "Entity object to embed (node or edge)",
                },
                "entity_id": {"type": "string", "description": "Entity ID to fetch and embed"},
                "entity_type": {
                    "type": "string",
                    "enum": schema_enum(ElementKind),
                    "description": "Type of entity (required with entity or entity_id)",
                },
            },
            "anyOf": [
                {"required": ["text"]},
                {"required": ["entity", "entity_type"]},
                {"required": ["entity_id", "entity_type"]},
            ],
        }

    @property
    def output_schema(self) -> dict[str, Any]:
        """Output schema for Generate Embedding tool."""
        return {
            "type": "object",
            "properties": {
                "embedding": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Vector embedding array",
                },
                "model": {
                    "type": "string",
                    "description": "Model used for embedding generation",
                },
                "text": {
                    "type": "string",
                    "description": "Text that was embedded",
                },
                "success": {
                    "type": "boolean",
                    "description": "Whether the operation succeeded (when updating entity)",
                },
                "message": {
                    "type": "string",
                    "description": "Status message (when updating entity)",
                },
            },
            "required": ["embedding", "model"],
        }

    async def execute(
        self, inputs: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        """Generate embedding for text or entity.

        Args:
            inputs: Tool inputs (text, entity, or entity_id)
            context: Execution context with services

        Returns:
            Dictionary with embedding and metadata

        Raises:
            OperationError: If engine settings not provided in context
            VectorSearchOff: If no provider is injected and vector search is off
            NotFoundError: If requested entity is not found
            ValidationError: If required input fields are missing or invalid

        """
        node_id = inputs.get("entity_id") if inputs.get("entity_type") == "node" else None
        text = self._extract_text_from_inputs(inputs, context.graph_manager)

        # Prefer the port injected on the context; fall back to a one-shot
        # build from settings for non-Engine callers, through the one reader
        # of the vector switch. The factory import is allowlisted under CC012.
        provider = context.embedding_provider
        if provider is None:
            settings = context.settings
            if not settings:
                raise OperationError(
                    "Engine settings not provided in context - required for embedding",
                    operation="ai.generate_embedding",
                )
            from chaoscypher_core.adapters.embedding import (
                embedding_provider_for,
                require_embedding_provider,
            )

            provider = require_embedding_provider(embedding_provider_for(settings), "Embedding")

        # A stored node: embed it the way every other path does, and save the vector
        if node_id and not inputs.get("text") and not inputs.get("entity"):
            await reembed_nodes(
                context.graph_manager, [node_id], provider, search=context.search_repository
            )
            saved = context.graph_manager.get_node(node_id, include_embedding=True)
            return {
                "success": True,
                "embedding": saved.embedding if saved else [],
                "model": provider.model_name,
                "text": text,
                "message": f"Embedding generated and saved to node {node_id}",
            }

        embed_result = await provider.embed(text)
        return {"embedding": embed_result.embedding, "model": provider.model_name, "text": text}

    def _extract_text_from_inputs(self, inputs: dict[str, Any], graph_manager: Any) -> str:
        """Extract text to embed from various input formats."""
        from typing import cast

        # Direct text input
        if inputs.get("text"):
            return cast("str", inputs["text"])

        # Entity object input
        if inputs.get("entity"):
            entity = inputs["entity"]
            entity_type = inputs.get("entity_type", "unknown")
            return self._entity_to_text(entity, entity_type)

        # Entity ID input (fetch from database)
        if inputs.get("entity_id") and inputs.get("entity_type"):
            entity_id = inputs["entity_id"]
            entity_type = inputs["entity_type"]

            if entity_type == "node":
                node = graph_manager.get_node(entity_id)
                if not node:
                    raise NotFoundError("Node", entity_id)

                return node_embedding_text(node)

            from typing import cast

            if entity_type == "edge":
                edge = graph_manager.get_edge(entity_id)
                if not edge:
                    raise NotFoundError("Edge", entity_id)
                return cast("str", edge.label)

            msg = f"Unsupported entity_type for entity_id lookup: {entity_type}"
            raise ValidationError(
                msg,
                field="entity_type",
            )

        raise ValidationError(
            "Either 'text', 'entity', or 'entity_id' must be provided",
            field="text",
        )

    def _entity_to_text(self, entity: Any, entity_type: str) -> str:
        """Convert entity object to text for embedding."""
        if entity_type == "node":
            # For nodes, combine label and properties
            parts = []
            if isinstance(entity, dict):
                if "label" in entity:
                    parts.append(f"Label: {entity['label']}")
                if "title" in entity:
                    parts.append(f"Title: {entity['title']}")
                if "properties" in entity and isinstance(entity["properties"], dict):
                    for key, value in entity["properties"].items():
                        if key not in ["embedding", "id", "created_at", "updated_at"]:
                            parts.append(f"{key}: {value}")
            return " | ".join(parts) if parts else str(entity)

        from typing import cast

        if entity_type == "edge":
            # For edges, use the label
            if isinstance(entity, dict):
                return cast("str", entity.get("label", str(entity)))
            return str(entity)

        return str(entity)


__all__ = ["EmbeddingPlugin"]
