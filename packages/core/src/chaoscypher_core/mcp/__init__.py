# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""MCP (Model Context Protocol) server for ChaosCypher.

Provides tool definitions, a bridge to the ToolExecutorService, background
document processing, and a server factory for stdio and Streamable HTTP
transports.
"""

from typing import TYPE_CHECKING

from chaoscypher_core.utils.first_use import names_on_first_use


if TYPE_CHECKING:
    # Benchmark bridge
    from chaoscypher_core.mcp.benchmark import BenchmarkBridge

    # Bridge
    from chaoscypher_core.mcp.bridge import BridgeResult, MCPToolBridge

    # Extraction orchestrator
    from chaoscypher_core.mcp.extraction import ExtractionOrchestrator

    # Document processor
    from chaoscypher_core.mcp.processor import (
        CompletedFile,
        DocumentProcessor,
        ProcessingStatus,
        QueuedFile,
    )

    # Server factory
    from chaoscypher_core.mcp.server import create_mcp_server

    # Tool definitions
    from chaoscypher_core.mcp.tools import (
        TOOL_DEFINITIONS,
        TOOL_PROFILES,
        ToolDefinition,
        get_tools,
    )


if not TYPE_CHECKING:  # the type checker reads the imports above, and knows a wrong name
    __getattr__, __dir__ = names_on_first_use(
        __name__,
        {
            "benchmark": ("BenchmarkBridge",),
            "bridge": (
                "BridgeResult",
                "MCPToolBridge",
            ),
            "extraction": ("ExtractionOrchestrator",),
            "processor": (
                "CompletedFile",
                "DocumentProcessor",
                "ProcessingStatus",
                "QueuedFile",
            ),
            "server": ("create_mcp_server",),
            "tools": (
                "TOOL_DEFINITIONS",
                "TOOL_PROFILES",
                "ToolDefinition",
                "get_tools",
            ),
        },
        at_start=False,  # a server imports it before it serves
    )


__all__ = [
    "TOOL_DEFINITIONS",
    "TOOL_PROFILES",
    "BenchmarkBridge",
    "BridgeResult",
    "CompletedFile",
    "DocumentProcessor",
    "ExtractionOrchestrator",
    "MCPToolBridge",
    "ProcessingStatus",
    "QueuedFile",
    "ToolDefinition",
    "create_mcp_server",
    "get_tools",
]
