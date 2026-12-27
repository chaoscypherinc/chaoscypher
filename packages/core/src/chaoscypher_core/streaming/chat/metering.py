# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Counts every model call of a chat turn as the call ends.

A turn makes several calls (the first, one after each tool round, retries, a
forced final answer, those a tool makes itself). :class:`MeteredProvider`
stands in front of the turn's provider and of the one the tools get, so each
of them reaches the daily total before the next one's limit check reads it,
however the call ended.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from chaoscypher_core.exceptions import (
    LLMAuthenticationError,
    LLMModelError,
    LLMRateLimitError,
)
from chaoscypher_core.utils.logging.app_config import get_logger
from chaoscypher_core.utils.stream_errors import error_from_stream_chunk
from chaoscypher_core.utils.tokens import estimate_message_tokens, estimate_tokens


logger = get_logger(__name__)

SpendRecord = Callable[[int], Awaitable[None]]
"""Adds one model call's tokens to the host's daily total."""


SpendCheck = Callable[[], Awaitable[None]]
"""Raises when the host's daily limit is reached, or is set and cannot be checked."""

_REFUSED_STATUS = frozenset({401, 403, 404, 429, 529})
"""The server answered without giving the prompt to a model (529: an overloaded Anthropic)."""

_NOT_CONNECTED = frozenset(
    {"ConnectError", "ConnectTimeout", "ConnectionRefusedError", "ClientConnectorError"}
)
"""Error types of a call that never reached the server (httpx, the standard library, aiohttp)."""

_OLLAMA_NOT_CONNECTED = "Failed to connect to Ollama"
"""How the Ollama client words a refused connection, as a plain ``ConnectionError`` without a cause."""


def _refused_before_processing(error: BaseException) -> bool:
    """Whether the server never gave the prompt to a model, so nothing can be billed.

    A refused connection, a rejected key, an unknown model, a rate limit or a
    529. A timeout, a dropped connection, any other server error and an
    "overloaded" without a status say nothing about it.
    Providers wrap the original error, so its causes are read too; not what
    was merely being handled at the time, which can be an earlier attempt.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        # a stream chunk brings a rejected key back as a plain LLMError with this code
        if (
            isinstance(current, (LLMAuthenticationError, LLMModelError, LLMRateLimitError))
            or getattr(current, "code", None) == "LLM_AUTHENTICATION_ERROR"
        ):
            return True
        details = getattr(current, "details", None)
        details = details if isinstance(details, dict) else {}
        response = getattr(current, "response", None)
        statuses = (
            getattr(current, "status_code", None),
            getattr(response, "status_code", None),
            details.get("status_code"),
        )
        if any(isinstance(status, int) and status in _REFUSED_STATUS for status in statuses):
            return True
        if {type(current).__name__, details.get("error_type")} & _NOT_CONNECTED:
            return True
        if _OLLAMA_NOT_CONNECTED in f"{current} {details.get('original_error')}":
            return True
        current = current.__cause__
    return False


def _counted_tokens(usage: Any) -> int:
    """The provider's own token count for a call; 0 when it reported none."""
    if hasattr(usage, "model_dump"):
        usage = usage.model_dump()
    if not isinstance(usage, dict):
        return 0
    total = usage.get("total_tokens") or 0
    if not total:
        total = (usage.get("prompt_tokens") or usage.get("input_tokens") or 0) + (
            usage.get("completion_tokens") or usage.get("output_tokens") or 0
        )
    return total if isinstance(total, int) else 0


class MeteredProvider:
    """A chat provider whose every call is recorded when it ends.

    A finished call counts the provider's own usage. One without usage (the
    provider sent none, the stream was stopped, dropped or never began) counts
    an estimate: its prompt plus whatever arrived. Whether a provider bills a
    call it did not finish is unknown here, so a limit counts it. Two kinds
    count nothing: a call the server refused before any model saw it
    (:func:`_refused_before_processing`, and nothing arrived), and an answer
    the chat answer cache (``cache/chat.py``) served, which marks it ``cached``.
    """

    def __init__(self, provider: Any, record: SpendRecord, check: SpendCheck | None = None) -> None:
        """Wrap ``provider``.

        Args:
            provider: The provider to call.
            record: Receives each call's tokens.
            check: Awaited before each call; what it raises stops the call.
                None when the caller checks the limit itself (the chat loop).
        """
        self._provider = provider
        self._record = record
        self._check = check

    @property
    def can_turn_thinking_off(self) -> bool:
        """The wrapped provider's own answer."""
        return getattr(self._provider, "can_turn_thinking_off", False) is True

    async def chat(self, *, messages: list[Any], **kwargs: Any) -> Any:
        """Make one call.

        Returns:
            For a streamed call the chunks, recorded when the stream closes;
            for one with ``stream=False`` the provider's response, already
            recorded.
        """
        if self._check is not None:
            await self._check()
        try:
            response = await self._provider.chat(messages=messages, **kwargs)
        except BaseException as exc:
            if not _refused_before_processing(exc):
                await self._add(estimate_message_tokens(messages))
            raise
        # LLMProvider wraps the iterator in a response object; a raw provider returns it.
        if getattr(response, "is_stream", False) is True:
            response = response.stream
        elif kwargs.get("stream") is False:
            await self._add_response(response, messages)
            return response
        return self._metered(response, messages)

    async def _add_response(self, response: Any, messages: list[Any]) -> None:
        """Record a call that answered in one piece (a response object or a dict)."""
        fields = (
            response
            if isinstance(response, dict)
            else {
                name: getattr(response, name, None)
                for name in ("content", "thinking", "tool_calls", "usage", "cached")
            }
        )
        if fields.get("cached") is not True:
            await self._add(
                _counted_tokens(fields.get("usage")) or _estimated_tokens(messages, "", "", fields)
            )

    async def _metered(self, stream: Any, messages: list[Any]) -> AsyncIterator[dict[str, Any]]:
        """Pass the stream through and record the call at its end, whatever ended it."""
        content = thinking = ""
        done: dict[str, Any] = {}
        arrived = refused = False
        try:
            async for chunk in stream:
                kind = chunk.get("type")
                if kind == "error":
                    refused = _refused_before_processing(error_from_stream_chunk(chunk))
                else:
                    arrived = True
                if kind == "content":
                    content = chunk.get("accumulated") or content
                elif kind == "thinking_delta":
                    thinking = chunk.get("accumulated") or thinking
                elif kind == "done":
                    done = chunk
                yield chunk
        except Exception as exc:
            refused = _refused_before_processing(exc)
            raise
        finally:
            try:
                if hasattr(stream, "aclose"):
                    await stream.aclose()
            finally:
                if not done.get("cached") and (arrived or not refused):
                    await self._add(
                        _counted_tokens(done.get("usage"))
                        or _estimated_tokens(messages, content, thinking, done)
                    )

    async def _add(self, tokens: int) -> None:
        """Record ``tokens``; a failure is logged and never replaces the call's own outcome."""
        try:
            await self._record(tokens)
        except Exception:
            logger.warning("chat_call_spend_record_failed", tokens=tokens, exc_info=True)


def _estimated_tokens(
    messages: list[Any], content: str, thinking: str, done: dict[str, Any]
) -> int:
    """A call's tokens from its text (about four characters each)."""
    output = (done.get("content") or content) + (done.get("thinking") or thinking)
    if done.get("tool_calls"):
        output += json.dumps(done["tool_calls"], default=str)
    return estimate_message_tokens(messages) + estimate_tokens(output)


__all__ = ["MeteredProvider", "SpendCheck", "SpendRecord"]
