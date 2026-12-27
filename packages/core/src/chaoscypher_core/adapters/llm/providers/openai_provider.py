# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""OpenAI LLM Provider using LangChain.

Provider for OpenAI models (GPT-4, GPT-3.5, etc.) and OpenAI-compatible APIs.
Supports chat completion, streaming, and tool calling.
"""

import contextlib
import socket
import urllib.request
from functools import lru_cache
from typing import TYPE_CHECKING, Any, ClassVar

import httpx
import structlog

from chaoscypher_core.adapters.llm.providers.base import (
    BaseLLMProvider,
    extract_streaming_finish_reason,
    extract_streaming_usage,
    merge_stream_chunks,
    message_text,
    normalize_finish_reason,
)
from chaoscypher_core.adapters.llm.utils import (
    convert_to_langchain_messages,
    format_tool_calls_response,
    message_chars,
)
from chaoscypher_core.exceptions import LLMError
from chaoscypher_core.plugins.base import PluginMetadata
from chaoscypher_core.utils.decoding import effective_temperature
from chaoscypher_core.utils.first_use import FirstUse
from chaoscypher_core.utils.openai_server import is_openai_itself
from chaoscypher_core.utils.stream_errors import (
    ProviderErrorPatterns,
    classify_provider_error,
    error_chunk,
)


if TYPE_CHECKING:
    from langchain_core.language_models.chat_models import BaseChatModel

logger = structlog.get_logger(__name__)

ChatOpenAI = FirstUse("langchain_openai", "ChatOpenAI")
DEFAULT_CONNECTION_LIMITS = FirstUse("openai", "DEFAULT_CONNECTION_LIMITS")
DefaultAsyncHttpxClient = FirstUse("openai", "DefaultAsyncHttpxClient")
DefaultHttpxClient = FirstUse("openai", "DefaultHttpxClient")

# OpenAI-specific error indicator patterns
_PATTERNS = ProviderErrorPatterns(
    provider="openai",
    rate_limit=("429", "rate limit", "too many requests", "quota"),
    # Its per-minute text links to the billing page: only this code means no credit is left.
    # A compatible server words its own: Gemini's says "exceeded your current quota" for a
    # per-minute limit too, with a wait or the quota's id beside it; its daily one is spent.
    quota_spent=(
        "insufficient_quota",
        "perday",
        r"(?s)^(?!.*(?:per.?minute|retry in|try again in|retry.?delay)).*exceeded your.*quota",
    ),
    auth=(
        "401",
        "403",
        "api key",
        "invalid key",
        "authentication",
        "unauthorized",
        "invalid_api_key",
    ),
    model_not_found=("404", "not found", "invalid model", "unknown model", "does not exist"),
    content_filter=("content_filter", "content filter", "moderation", "flagged"),
    content_filter_type="MODERATION",
    context_length=(
        "context_length",
        "context length",
        "maximum context",
        "token limit",
        "too long",
    ),
    server_error=("500", "502", "503", "504", "internal", "server error", "service unavailable"),
)


def _classify_openai_error(error: Exception, model: str) -> LLMError:
    """Classify an OpenAI API error into a specific LLMError type.

    Args:
        error: The original exception from OpenAI/LangChain.
        model: The model that was being used.

    Returns:
        An appropriate LLMError subclass with user-friendly messaging.

    """
    return classify_provider_error(error, model, _PATTERNS)


#: The TCP options langchain-openai sets on its own clients, by their names in ``socket``
#: (macOS calls the idle time ``TCP_KEEPALIVE``): a quiet connection is probed after 60 s,
#: every 10 s, and given up after 3 probes, or after 120 s with sent data unacknowledged.
_TCP_KEEPALIVE = {
    "TCP_KEEPIDLE": 60,
    "TCP_KEEPALIVE": 60,
    "TCP_KEEPINTVL": 10,
    "TCP_KEEPCNT": 3,
    "TCP_USER_TIMEOUT": 120_000,
}


def _keepalive_options() -> list[tuple[int, int, int]]:
    """The keepalive options this platform takes, each tried on a socket that is then closed.

    A long answer that is not streamed leaves its connection quiet for minutes, and a
    firewall or NAT in between may drop it; an option the system refuses would fail
    every connect, so it is left out.
    """
    wanted = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]
    wanted += [
        (socket.IPPROTO_TCP, getattr(socket, name), value)
        for name, value in _TCP_KEEPALIVE.items()
        if hasattr(socket, name)
    ]
    taken = []
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        for option in wanted:
            with contextlib.suppress(OSError):
                probe.setsockopt(*option)
                taken.append(option)
    return taken


@lru_cache(maxsize=1)
def _http_clients() -> dict[str, Any]:
    """The HTTP clients every OpenAI-compatible call goes through: the SDK's own, following no redirect.

    A followed redirect to another host still carries the extra headers
    (``llm.openai_default_headers``), which may hold a token for the person's
    own server. One pair for the process, as the library keeps one; the request
    timeout is sent with each call.

    The connections keep alive as the library's own do (:func:`_keepalive_options`).
    That takes a transport of our own, with which httpx no longer reads a proxy
    from the environment, so with a proxy set there is none, again as in the library.
    """
    if any(urllib.request.getproxies().get(scheme) for scheme in ("http", "https", "all")):
        return {
            "http_client": DefaultHttpxClient(follow_redirects=False),
            "http_async_client": DefaultAsyncHttpxClient(follow_redirects=False),
        }
    transport: dict[str, Any] = {
        "socket_options": _keepalive_options(),
        "limits": DEFAULT_CONNECTION_LIMITS.load(),
    }
    return {
        "http_client": DefaultHttpxClient(
            follow_redirects=False, transport=httpx.HTTPTransport(**transport)
        ),
        "http_async_client": DefaultAsyncHttpxClient(
            follow_redirects=False, transport=httpx.AsyncHTTPTransport(**transport)
        ),
    }


class OpenAIProvider(BaseLLMProvider):
    """OpenAI provider using LangChain.

    Supports:
    - OpenAI models (GPT-4, GPT-3.5, etc.)
    - OpenAI-compatible APIs (Azure, local servers)
    - Streaming and non-streaming chat
    - Tool calling
    """

    _METADATA: ClassVar[PluginMetadata] = PluginMetadata(
        plugin_id="openai",
        name="OpenAI",
        description="OpenAI API + OpenAI-compatible endpoints (LangChain).",
        version="1.0.0",
        author="Chaos Cypher, Inc.",
        category="llm_provider",
        builtin=True,
        tags=["streaming", "tool_calling", "embeddings", "vision"],
        origin="builtin",
    )

    @property
    def metadata(self) -> PluginMetadata:
        """Return the plugin metadata declared on the class."""
        return self._METADATA

    def __init__(self, config: dict[str, Any]):
        """Initialize the instance.

        Args:
            config: Provider configuration containing API keys and model settings.

        """
        super().__init__(config)
        self.api_key = config.get("openai_api_key")
        self.base_url = config["openai_base_url"]
        self.chat_model = config["openai_chat_model"]

        # Initialize LangChain model
        self.llm = self._init_llm()

    def _init_llm(self) -> BaseChatModel:
        """Initialize LangChain ChatOpenAI."""
        kwargs = {
            "model": self.chat_model,
            "api_key": self.api_key,
            "base_url": self.base_url,
            **_http_clients(),
        }
        # langchain-openai only auto-enables usage on streams when no
        # base_url is set; ours always is, so streamed chats reported zero
        # tokens (spend cap, cost, context-overflow warning all blind). Ask
        # for it explicitly against the real OpenAI endpoint; an
        # OpenAI-compatible server (custom base_url) may not accept
        # `stream_options`, so there the library default stands
        # (TODO.md 2026-07-23 llm audit, decided conservative 2026-09-24).
        if is_openai_itself(self.base_url):
            kwargs["stream_usage"] = True

        # Add generic LLM settings
        if self.config.get("ai_temperature") is not None:
            kwargs["temperature"] = self.config.get("ai_temperature")
        effective_max = self._effective_max_tokens("openai_max_output_tokens")
        if effective_max is not None:
            kwargs["max_tokens"] = effective_max

        # Bounded request timeout — LangChain forwards to the httpx client.
        timeout = self.config.get("llm_request_timeout")
        if timeout is not None:
            kwargs["timeout"] = timeout

        # Retries inside one call; None keeps the library's default.
        max_retries = self.config.get("client_max_retries")
        if max_retries is not None:
            kwargs["max_retries"] = max_retries

        # Extra headers from llm.openai_default_headers; none when empty, so
        # the client's own defaults stand. Only the names are ever logged.
        default_headers = self.config.get("openai_default_headers")
        if default_headers:
            kwargs["default_headers"] = dict(default_headers)

        logger.info(
            "openai_initialized",
            provider="openai",
            model=self.chat_model,
            base_url=self.base_url,
            default_header_names=sorted(default_headers) if default_headers else [],
        )
        return ChatOpenAI(**kwargs)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict] | None = None,
        stream: bool = False,
        enable_thinking: bool = False,
        high_priority: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Send chat request to OpenAI using LangChain."""
        # a regenerate raises the temperature of the calls that name none (decoding_override)
        temperature = effective_temperature(temperature)
        # Convert messages to LangChain format
        lc_messages = convert_to_langchain_messages(messages)

        from typing import cast

        try:
            if stream:
                # Streaming mode
                return cast(
                    "dict[str, Any]",
                    self._wrap_stream_with_semaphore(
                        self._stream_chat(lc_messages, tools, temperature, max_tokens),
                        high_priority=high_priority,
                    ),
                )
            # Non-streaming mode with semaphore
            if self.enable_priority:
                logger.debug("semaphore_requested", provider="openai", high_priority=high_priority)
                async with self.semaphore.acquire(high_priority=high_priority):
                    logger.debug(
                        "semaphore_acquired", provider="openai", high_priority=high_priority
                    )
                    logger.debug(
                        "openai_request_sent",
                        provider="openai",
                        model=self.chat_model,
                        message_count=len(messages),
                        message_chars=message_chars(messages),
                        tools=bool(tools),
                    )
                    result = await self._make_sync_request(
                        lc_messages, tools, temperature, max_tokens
                    )
                    logger.debug(
                        "openai_response_received",
                        provider="openai",
                        model=self.chat_model,
                        content_length=len(result.get("content", "")),
                        has_tool_calls=bool(result.get("tool_calls")),
                    )
            else:
                logger.debug(
                    "openai_request_sent",
                    provider="openai",
                    model=self.chat_model,
                    message_count=len(messages),
                    message_chars=message_chars(messages),
                    tools=bool(tools),
                    priority_disabled=True,
                )
                result = await self._make_sync_request(lc_messages, tools, temperature, max_tokens)
                logger.debug(
                    "openai_response_received",
                    provider="openai",
                    model=self.chat_model,
                    content_length=len(result.get("content", "")),
                    has_tool_calls=bool(result.get("tool_calls")),
                )

            return result

        except LLMError:
            # Re-raise our own errors as-is
            raise
        except Exception as e:
            logger.exception(
                "openai_chat_failed",
                provider="openai",
                model=self.chat_model,
                error_type=type(e).__name__,
                error_message=str(e),
            )
            raise _classify_openai_error(e, self.chat_model) from e

    async def _make_sync_request(
        self,
        lc_messages: list,
        tools: list[dict] | None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Make synchronous (non-streaming) request using LangChain."""
        # Start with base LLM
        llm_with_config = self.llm

        # Bind dynamic parameters if provided
        bind_kwargs = {}
        if temperature is not None:
            bind_kwargs["temperature"] = temperature
        if max_tokens is not None:
            bind_kwargs["max_tokens"] = max_tokens

        if bind_kwargs:
            llm_with_config = llm_with_config.bind(**bind_kwargs)

        # Bind tools if provided
        llm_with_tools = llm_with_config.bind_tools(tools) if tools else llm_with_config

        # Invoke LangChain model
        response = await llm_with_tools.ainvoke(lc_messages)

        tool_calls = format_tool_calls_response(response)

        # Extract usage info
        usage = {}
        raw_finish_reason: str | None = None
        if hasattr(response, "response_metadata"):
            meta = response.response_metadata
            usage = extract_streaming_usage(response)
            # OpenAI returns finish_reason at the top level of response_metadata.
            raw_finish_reason = meta.get("finish_reason")

        return {
            "content": message_text(response),
            "thinking": None,  # OpenAI doesn't have thinking mode yet
            "tool_calls": tool_calls,
            "model": self.chat_model,
            "provider": "openai",
            "usage": usage,
            "finish_reason": normalize_finish_reason(raw_finish_reason),
        }

    async def _stream_chat(
        self,
        lc_messages: list,
        tools: list[dict] | None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Any:
        """Stream chat responses using LangChain."""
        # Start with base LLM
        llm_with_config = self.llm

        # Bind dynamic parameters if provided
        bind_kwargs = {}
        if temperature is not None:
            bind_kwargs["temperature"] = temperature
        if max_tokens is not None:
            bind_kwargs["max_tokens"] = max_tokens

        if bind_kwargs:
            llm_with_config = llm_with_config.bind(**bind_kwargs)

        # Bind tools if provided
        llm_with_tools = llm_with_config.bind_tools(tools) if tools else llm_with_config

        accumulated_content = ""
        tool_calls = None
        usage: dict[str, int] = {}
        aggregated = None
        raw_finish_reason: str | None = None

        try:
            # Use LangChain's async streaming
            async for chunk in llm_with_tools.astream(lc_messages):
                aggregated = merge_stream_chunks(aggregated, chunk)

                # Extract content delta (text blocks only once content is a list)
                delta_content = message_text(chunk)

                if delta_content:
                    accumulated_content += delta_content

                    yield {
                        "type": "content",
                        "delta": delta_content,
                        "accumulated": accumulated_content,
                    }

                # OpenAI emits finish_reason on the last delta (not a
                # separate marker chunk), so capture as we go and let
                # the last seen value win.
                chunk_finish = extract_streaming_finish_reason(chunk)
                if chunk_finish:
                    raw_finish_reason = chunk_finish

            # Tool-call arguments arrive as fragments spread over many
            # chunks; only the summed chunk parses to a complete call.
            tool_calls = format_tool_calls_response(aggregated)

            # Extract usage from the summed chunks' metadata
            usage = extract_streaming_usage(aggregated) or usage

            # Yield final chunk
            yield {
                "type": "done",
                "content": accumulated_content,
                "thinking": None,
                "tool_calls": tool_calls,
                "usage": usage,
                "model": self.chat_model,
                "provider": "openai",
                "finish_reason": normalize_finish_reason(raw_finish_reason),
            }

        except LLMError as e:
            logger.exception(
                "openai_streaming_failed",
                provider="openai",
                model=self.chat_model,
                error_type=type(e).__name__,
                error_message=str(e),
                error_code=e.code,
            )
            yield error_chunk(e)
        except Exception as e:
            logger.exception(
                "openai_streaming_failed",
                provider="openai",
                model=self.chat_model,
                error_type=type(e).__name__,
                error_message=str(e),
            )
            classified = _classify_openai_error(e, self.chat_model)
            yield error_chunk(classified)
