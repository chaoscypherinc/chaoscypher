# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""LangChain message-conversion utilities.

LangChain-specific helpers used by LLM provider implementations to
translate the project's role/content message format into LangChain
message objects. Framework-agnostic response parsing lives in
``chaoscypher_core.utils.llm_response``.
"""

from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.utils.first_use import FirstUse
from chaoscypher_core.utils.id import generate_tool_call_id
from chaoscypher_core.utils.llm_response import parse_json_object


if TYPE_CHECKING:
    from langchain_core.messages import BaseMessage

logger = structlog.get_logger(__name__)

AIMessage = FirstUse("langchain_core.messages", "AIMessage")
AIMessageChunk = FirstUse("langchain_core.messages", "AIMessageChunk")
HumanMessage = FirstUse("langchain_core.messages", "HumanMessage")
SystemMessage = FirstUse("langchain_core.messages", "SystemMessage")
ToolMessage = FirstUse("langchain_core.messages", "ToolMessage")


def message_chars(messages: list[dict[str, Any]]) -> int:
    """Characters of text in ``messages``: what a log line may say about them."""
    total = 0
    for message in messages:
        content = message.get("content") or ""
        blocks = [content] if isinstance(content, str) else content
        total += sum(
            len(block if isinstance(block, str) else str(block.get("text") or ""))
            for block in blocks
        )
    return total


def convert_to_langchain_messages(
    messages: list[dict[str, Any]],
) -> list[BaseMessage]:
    """Convert standard message format to LangChain message objects.

    Args:
        messages: List of message dicts with 'role' and 'content'.
            Content can be a string or a list of content blocks for
            multimodal messages (e.g., text + image).
            Example: [{"role": "user", "content": "Hello"}]

    Returns:
        List of LangChain BaseMessage objects

    Example:
        >>> messages = [{"role": "user", "content": "Hello"}]
        >>> lc_messages = convert_to_langchain_messages(messages)
        >>> isinstance(lc_messages[0], HumanMessage)
        True

    """
    lc_messages: list[BaseMessage] = []

    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")

        if role == "system":
            lc_messages.append(SystemMessage(content=content))
        elif role == "assistant":
            # Preserve tool_calls: cloud providers reject a ToolMessage whose
            # preceding assistant turn doesn't carry the matching tool_calls.
            tool_calls = msg.get("tool_calls") or []
            lc_tool_calls = [
                {
                    "id": tc.get("id", ""),
                    "name": tc.get("function", {}).get("name") or "",
                    # Text that does not parse cannot be sent back as a call; the
                    # tool message that refused it quotes it.
                    "args": parse_json_object(tc.get("function", {}).get("arguments")) or {},
                }
                for tc in tool_calls
            ]
            lc_messages.append(AIMessage(content=content, tool_calls=lc_tool_calls))
        elif role == "user":
            lc_messages.append(HumanMessage(content=content))
        elif role == "tool":
            # Tool response messages
            lc_messages.append(
                ToolMessage(content=content, tool_call_id=msg.get("tool_call_id", ""))
            )
        else:
            # Default to human message
            lc_messages.append(HumanMessage(content=content))

    return lc_messages


def format_tool_calls_response(message: Any) -> list[dict] | None:
    """The tool calls of a LangChain answer in the standard format, None without any.

    A call that came without an id (OpenAI-compatible local servers send such) gets
    one here, on every provider and streamed or not: the approval question, the tool
    result and the next request all name the call by it.

    Arguments that are no JSON object stay the text the model wrote, for the caller
    to refuse or repair. LangChain's own ``tool_calls`` leaves such a call out, and
    on a streamed answer closes a cut-off one as if it were whole. In an answer that
    was not streamed such calls come after the others, whatever the model's order.

    Args:
        message: The answer: a message, a chunk, or the sum of a stream's chunks

    Returns:
        Standardized tool calls format

    Example:
        >>> call = {"id": "123", "name": "search", "args": {"query": "test"}}
        >>> formatted = format_tool_calls_response(AIMessage(content="", tool_calls=[call]))
        >>> formatted[0]["type"]
        'function'

    """
    tool_calls: list[Any]
    if isinstance(message, AIMessageChunk.load()):
        tool_calls = []
        for piece in message.tool_call_chunks:
            parsed = parse_json_object(piece["args"])
            tool_calls.append({**piece, "args": piece["args"] if parsed is None else parsed})
    else:
        tool_calls = [
            *(getattr(message, "tool_calls", None) or []),
            *(getattr(message, "invalid_tool_calls", None) or []),
        ]
    if not tool_calls:
        return None
    return [
        {
            "id": tc.get("id") or generate_tool_call_id(),
            "type": "function",
            "function": {"name": tc.get("name") or "", "arguments": tc.get("args", {})},
        }
        for tc in tool_calls
    ]
