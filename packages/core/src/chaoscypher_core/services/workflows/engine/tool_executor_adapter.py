# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tool Executor Adapter.

Adapts backend services to implement engine's ToolExecutor Protocol.
Bridges backend (SQLModel services) to engine (Protocol-based workflow execution).

A step names a tool plugin (``ai.prompt``, ``data.merge``: the ids of the tool
list) or one of the chat's tools (``search_nodes``). Either way a tool that
fails raises, so the engine's retry, continue-on-error and stop apply.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.app_config import get_settings
from chaoscypher_core.app_config.engine_factory import build_engine_settings
from chaoscypher_core.exceptions import OperationError
from chaoscypher_core.services.workflows.tools.engine import (
    ToolExecutorService,
    execute_tool,
    get_tool_discovery,
)
from chaoscypher_core.services.workflows.tools.engine.chat_callbacks import queued_chat_callback


if TYPE_CHECKING:
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol

logger = structlog.get_logger(__name__)


class BackendToolExecutorAdapter:
    """Adapter implementing ToolExecutor Protocol for backend workflows.

    Wraps ToolExecutorService with backend-specific service initialization.
    This allows engine's workflow builder to work with backend services.
    """

    def __init__(
        self,
        graph_repository: GraphRepositoryProtocol,
        search_repository: Any,
        llm_provider: Any,
        tool_service: Any = None,
        discovery_service: Any = None,
        build_embedding_provider: Any = None,
        source_storage: Any = None,
        database_name: str = "default",
    ) -> None:
        """Initialize adapter with backend services.

        Args:
            graph_repository: GraphRepository instance
            search_repository: SearchRepository instance
            llm_provider: The LLM queue service (``LLMQueueService``), or None.
                The tools' chat model is a callback over it at the
                workflows' (background) priority
                (:func:`~chaoscypher_core.services.workflows.tools.engine.chat_callbacks.queued_chat_callback`);
                until 2026-10-09 the service itself was handed over, and
                every tool that called it failed.
            tool_service: Optional ToolService for user tool resolution
            discovery_service: Optional DiscoveryService for research tools
            build_embedding_provider: Builds the tools' embedding provider from the
                settings (``embedding_provider_for``); it is handed in because
                services do not import adapters.
            source_storage: The storage adapter ``graphrag_search`` reads the sources'
                packs and the relationships' citations from; without one it reads
                names by the universal tables
            database_name: The database ``source_storage`` is read for

        """
        self.tool_service = tool_service
        self.discovery_service = discovery_service
        self.build_embedding_provider = build_embedding_provider
        self.graph_repository = graph_repository
        self.search_repository = search_repository
        self.llm_provider = llm_provider

        # Create research agent callback if discovery service available
        research_agent_callback = None
        if discovery_service:

            async def research_agent_callback(operation: str, **kwargs: Any) -> dict[str, Any]:
                """Research agent callback for AI tools."""
                # Map operations to discovery service methods
                if operation == "extract_entities":
                    # Not implemented in discovery service yet
                    return {"success": False, "error": "Entity extraction not available"}
                if operation == "research_topic":
                    # Not implemented in discovery service yet
                    return {"success": False, "error": "Topic research not available"}
                if operation == "build_hierarchy":
                    return {"success": False, "error": "Topic hierarchy not available"}
                if operation == "identify_gaps":
                    return {"success": False, "error": "Gap identification not available"}
                return {"success": False, "error": f"Unknown operation: {operation}"}

        chat = (
            queued_chat_callback(llm_provider, priority=llm_provider.settings.priorities.background)
            if llm_provider is not None
            else None
        )
        # Initialize engine ToolExecutorService
        self.tool_executor = ToolExecutorService(
            graph_repository=graph_repository,
            search_repository=search_repository,
            llm_chat_callback=chat,
            research_agent_callback=research_agent_callback,
            source_storage=source_storage,
            scope={"database_name": database_name},
        )

    async def execute_tool(
        self, tool_id: str, inputs: dict[str, Any], thinking_mode: str | None = None
    ) -> dict[str, Any]:
        """Execute a tool (implements ToolExecutor Protocol).

        Args:
            tool_id: A tool plugin's id ('ai.prompt') or a chat tool's name ('search_nodes')
            inputs: Tool parameters
            thinking_mode: Optional AI thinking mode, for the plugins that take one

        Returns:
            Tool execution result

        Raises:
            OperationError: The tool answered with an error.
            ValidationError: The inputs do not fit the plugin's input schema.
            Exception: Whatever a plugin raised.

        """
        logger.debug(
            "backend_tool_executor_executing", tool_id=tool_id, thinking_mode=thinking_mode
        )

        if get_tool_discovery().get(tool_id):
            return await execute_tool(
                tool_id,
                inputs,
                graph_manager=self.graph_repository,
                llm_service=self.llm_provider,
                discovery_service=self.discovery_service,
                search_repository=self.search_repository,
                settings=build_engine_settings(get_settings()),
                build_embedding_provider=self.build_embedding_provider,
                thinking_mode=thinking_mode,
            )

        result = await self.tool_executor.execute_tool(tool_id, inputs)
        if result.get("error"):
            raise OperationError(str(result["error"]), operation=tool_id)
        return result

    def get_user_tool(self, tool_id: str) -> dict[str, Any] | None:
        """Resolve user tool configuration.

        Used by workflow executor for user tool steps.

        Args:
            tool_id: User tool ID

        Returns:
            User tool dict or None if not found

        """
        from typing import cast

        if not self.tool_service:
            return None

        return cast("dict[str, Any] | None", self.tool_service.get_user_tool(tool_id))


__all__ = ["BackendToolExecutorAdapter"]
