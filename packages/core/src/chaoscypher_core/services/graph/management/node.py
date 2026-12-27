# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Node Service for chaoscypher-engine.

Business logic for node operations with search integration.
"""

from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.constants import SYSTEM_TEMPLATE_IDS
from chaoscypher_core.exceptions import EmbeddingLengthError, NotFoundError, ValidationError
from chaoscypher_core.services.graph.memory.supersession import delete_node
from chaoscypher_core.utils.pagination import page_info


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite import SqliteAdapter
    from chaoscypher_core.models import Node, NodeCreate, NodeUpdate
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol, NodeSort
    from chaoscypher_core.ports.search import SearchRepositoryProtocol
    from chaoscypher_core.ports.storage_sources import SourceStorageProtocol
    from chaoscypher_core.services.sources.engine.deduplication.name_identity import (
        NameConventions,
    )
    from chaoscypher_core.settings import EngineSettings

logger = structlog.get_logger(__name__)


def _node_row(node: Node, *, minimal: bool = False) -> dict[str, Any]:
    """What every answer of this service says of a node.

    ``minimal`` (the graph canvas's list) leaves out the heavy fields:
    properties, embedding and timestamps.
    """
    row: dict[str, Any] = {
        "id": node.id,
        "template_id": node.template_id,
        "label": node.label,
        "position": {"x": node.position.x, "y": node.position.y} if node.position else None,
        "source_id": node.source_id,
        "person_made": node.person_made,
    }
    if not minimal:
        row |= {
            "properties": node.properties,
            "embedding": node.embedding,
            "created_at": node.created_at,
            "updated_at": node.updated_at,
        }
    return row


class _NullSearchRepository:
    """No-op search repository for NodeService.from_adapter() when no SearchRepository is provided."""

    def index_node(self, node: Any) -> None:
        """No-op index."""

    def delete_node(self, node_id: str) -> None:
        """No-op delete."""


class NodeService:
    """Service for node business logic with search integration.

    Orchestrates node CRUD operations across GraphRepository and SearchRepository.
    Provides template validation and automatic search indexing.
    """

    def __init__(
        self,
        graph_repository: GraphRepositoryProtocol,
        search_repository: SearchRepositoryProtocol,
        settings: EngineSettings,
        sources: SourceStorageProtocol | None = None,
    ) -> None:
        """Initialize node service.

        Args:
            graph_repository: GraphRepository implementation
            search_repository: SearchRepository implementation (for auto-indexing)
            settings: Engine settings for pagination configuration
            sources: The source rows, whose packs say how the graph's names are read: what a
                node merged from several sources reads as needs them. Without it, a field of
                such a node that a person changed and sets back stays theirs.

        """
        self.graph_repository = graph_repository
        self.search_repository = search_repository
        self.settings = settings
        self.sources = sources

    @classmethod
    def from_engine(cls, engine: Any) -> NodeService:
        """Create a NodeService wired from an Engine instance.

        Args:
            engine: Engine instance with graph_repository, search_repository,
                and settings.

        Returns:
            NodeService with all dependencies injected.

        """
        return cls(
            graph_repository=engine.graph_repository,
            search_repository=engine.search_repository,
            settings=engine.settings,
            sources=engine.storage_adapter,
        )

    @classmethod
    def from_adapter(
        cls,
        adapter: SqliteAdapter,
        settings: EngineSettings,
        *,
        search_repository: SearchRepositoryProtocol | None = None,
    ) -> NodeService:
        """Create a NodeService from a storage adapter.

        Wires the adapter into graph repository and (optionally) search
        repository slots. For full search integration, pass a
        SearchRepository explicitly.

        Args:
            adapter: SqliteAdapter (or compatible) implementing
                GraphRepositoryProtocol.
            settings: Engine settings.
            search_repository: Optional SearchRepository for auto-indexing.
                When omitted, search indexing is skipped.

        Returns:
            Configured NodeService.

        Example:
            from chaoscypher_core import NodeService, SqliteAdapter, EngineSettings

            adapter = SqliteAdapter("app.db", "default")
            service = NodeService.from_adapter(adapter, EngineSettings())

        """
        from chaoscypher_core.repo_factories import get_transaction_graph_repository

        graph_repo = get_transaction_graph_repository(adapter, settings.current_database)
        search_repo: Any = search_repository or _NullSearchRepository()
        return cls(
            graph_repository=graph_repo,
            search_repository=search_repo,
            settings=settings,
            sources=adapter,
        )

    # ========================================================================
    # Search Index Helpers
    # ========================================================================

    def safe_index_node(self, node_id: str, node: Any) -> None:
        """Index node in search with error handling.

        Args:
            node_id: Node ID
            node: Node object to index

        """
        try:
            self.search_repository.index_node(node)
        except Exception as e:
            logger.warning(
                "failed_to_index_node",
                node_id=node_id,
                error_type=type(e).__name__,
                error_message=str(e),
            )

    def safe_delete_node_index(self, node_id: str) -> None:
        """Remove node from search index with error handling.

        Args:
            node_id: Node ID

        """
        try:
            self.search_repository.delete_node(node_id)
        except Exception as e:
            logger.warning(
                "failed_to_remove_node_from_index",
                node_id=node_id,
                error_type=type(e).__name__,
                error_message=str(e),
            )

    # ========================================================================
    # Node CRUD Operations
    # ========================================================================

    def list_nodes(
        self,
        template_id: str | None = None,
        source_ids: list[str] | None = None,
        page: int = 1,
        page_size: int = 50,
        minimal: bool = False,
        include_embedding: bool = True,
        search: str | None = None,
        *,
        include_system: bool = True,
        sort_by: NodeSort | None = None,
        descending: bool = False,
    ) -> dict[str, Any]:
        """List nodes with pagination.

        Args:
            template_id: Filter by template (optional)
            source_ids: Filter by source document IDs (optional)
            search: Only nodes whose label contains these words (optional)
            page: Page number (1-indexed)
            page_size: Items per page
            minimal: If True, only load essential fields (excludes embedding, properties)
                     for better performance with large graphs
            include_embedding: If True (default), include the embedding vector. List
                     views that never use embeddings pass False to skip loading and
                     serializing them. Ignored when minimal=True.
            include_system: If False, leave out the nodes ChaosCypher keeps for
                     itself (workflows, lenses, tools), from the total too
            sort_by: What the whole list is ordered by before it is cut into pages
            descending: Sort the other way round

        Returns:
            Dict with keys:
                - data: List of node dicts
                - pagination: Pagination metadata

        """
        # Calculate skip from page
        skip = (page - 1) * page_size
        exclude_template_ids = () if include_system else tuple(sorted(SYSTEM_TEMPLATE_IDS))

        # Get total count. list_nodes (below) hides disabled-source rows by
        # default, so the count must do the same or pagination shows phantom
        # trailing pages and a total that ignores source enable/disable.
        total = self.graph_repository.count_nodes(
            include_disabled_sources=False,
            template_id=template_id,
            source_ids=source_ids,
            search=search,
            exclude_template_ids=exclude_template_ids,
        )

        # Get paginated nodes
        nodes = self.graph_repository.list_nodes(
            template_id=template_id,
            source_ids=source_ids,
            search=search,
            skip=skip,
            limit=page_size,
            minimal=minimal,
            include_embedding=include_embedding,
            exclude_template_ids=exclude_template_ids,
            sort_by=sort_by,
            descending=descending,
        )

        return {
            "data": [_node_row(node, minimal=minimal) for node in nodes],
            "pagination": page_info(total=total, page=page, page_size=page_size),
        }

    def get_node(self, node_id: str) -> dict[str, Any]:
        """Get node by ID.

        Args:
            node_id: Node ID

        Returns:
            Node dictionary

        Raises:
            NotFoundError: If node not found

        """
        node = self.graph_repository.get_node(node_id)
        if not node:
            msg = "Node"
            raise NotFoundError(msg, node_id)

        return _node_row(node)

    def _check_embedding(self, embedding: list[float] | None) -> None:
        """Refuse a vector the search index would not take, before anything is written."""
        expected = self.settings.search.vector_dimensions
        if embedding is not None and len(embedding) != expected:
            raise EmbeddingLengthError(len(embedding), expected)

    def create_node(self, node_create: NodeCreate) -> dict[str, Any]:
        """Create new node with template validation and search indexing.

        Args:
            node_create: Node creation data

        Returns:
            Created node dictionary

        Raises:
            NotFoundError: If template not found
            ValidationError: If the template is not a node template
            EmbeddingLengthError: If the embedding is not as long as the search's vectors

        """
        self._check_embedding(node_create.embedding)

        # Validate template exists
        template = self.graph_repository.get_template(node_create.template_id)
        if not template:
            msg = "Template"
            raise NotFoundError(msg, node_create.template_id)

        # Validate template is a node template (create_edge's twin check)
        if template.template_type != "node":
            msg = f"Template {node_create.template_id} is not a node template (type: {template.template_type})"
            raise ValidationError(msg)

        # A node a caller makes with no source is the person's (migration 0025), and so is
        # what it says (0032): no agent's tool changes it
        by_person = node_create.source_id is None
        node = self.graph_repository.create_node(
            node_create, person_made=by_person, by_person=by_person
        )

        # Index for search (with error handling)
        self.safe_index_node(node.id, node)

        return _node_row(node)

    def update_node(self, node_id: str, node_update: NodeUpdate) -> dict[str, Any]:
        """Update node and refresh search index, as a person's change.

        The interface, the API, the CLI and the SDK change a node here, so the label and
        the properties this changes are kept as the person's: no source deleted or imported
        later undoes them, and an agent's tool cannot. Every other field goes on following
        the sources, and so does a changed one set back to what they say.

        Args:
            node_id: Node ID
            node_update: Node update data

        Returns:
            Updated node dictionary

        Raises:
            NotFoundError: If node not found
            EmbeddingLengthError: If the embedding is not as long as the search's vectors

        """
        self._check_embedding(node_update.embedding)

        with self.graph_repository.write_locked():
            node = self.graph_repository.update_node(
                node_id, node_update, by_person=True, sources_say=self._sources_say(node_id)
            )
        if not node:
            msg = "Node"
            raise NotFoundError(msg, node_id)

        # Update search index (with error handling)
        self.safe_index_node(node.id, node)

        return _node_row(node)

    def _sources_say(self, node_id: str) -> tuple[str, dict[str, Any]] | None:
        """What an edited node's sources say, or None when it has no edits or that is not known."""
        from chaoscypher_core.services.graph.management.release import (
            graph_conventions,
            node_text_of_sources,
        )

        def conventions() -> NameConventions | None:
            """Read only for a node merged from readings that differ."""
            if self.sources is None:
                return None
            return graph_conventions(
                self.graph_repository, self.sources, self.settings.current_database, self.settings
            )

        return node_text_of_sources(self.graph_repository, node_id, conventions)

    def update_node_position(self, node_id: str, x: float, y: float) -> dict[str, Any]:
        """Update only node position (optimized for layout saving).

        This operation updates search index but doesn't trigger other events
        for performance reasons.

        Args:
            node_id: Node ID
            x: X coordinate
            y: Y coordinate

        Returns:
            Updated node dictionary

        Raises:
            NotFoundError: If node not found

        """
        node = self.graph_repository.update_node_position(node_id, x, y)

        if not node:
            msg = "Node"
            raise NotFoundError(msg, node_id)

        # Still update search index (with error handling)
        self.safe_index_node(node.id, node)

        return _node_row(node)

    def delete_node(self, node_id: str) -> None:
        """Delete node and remove from search index; a fact it had replaced is current again.

        Args:
            node_id: Node ID

        Raises:
            NotFoundError: If node not found

        """
        success = delete_node(self.graph_repository, node_id)
        if not success:
            msg = "Node"
            raise NotFoundError(msg, node_id)

        # Remove from search index (with error handling)
        self.safe_delete_node_index(node_id)
