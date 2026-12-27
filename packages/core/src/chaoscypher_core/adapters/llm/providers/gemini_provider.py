# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Google Gemini LLM Provider using LangChain.

Provider for Google Gemini models (Gemini Pro, Gemini Ultra, etc.).
Supports chat completion, streaming, and tool calling.
"""

from typing import TYPE_CHECKING, Any, ClassVar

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
from chaoscypher_core.utils.stream_errors import (
    ProviderErrorPatterns,
    classify_provider_error,
    error_chunk,
)


if TYPE_CHECKING:
    from langchain_core.language_models.chat_models import BaseChatModel

logger = structlog.get_logger(__name__)

ChatGoogleGenerativeAI = FirstUse("langchain_google_genai", "ChatGoogleGenerativeAI")

# Gemini-specific error indicator patterns
_PATTERNS = ProviderErrorPatterns(
    provider="gemini",
    rate_limit=(
        "429",
        "resource exhausted",
        "resourceexhausted",
        "rate limit",
        "too many requests",
        "quota",
    ),
    # Every Gemini 429 says "quota", a per-minute one too: only a daily limit is spent
    quota_spent=("perday", "per day", "per_day", "daily.*limit", "daily.*quota"),
    auth=(
        "401",
        "403",
        "api key",
        "api_key",
        "invalid key",
        "permission denied",
        "permissiondenied",
        "authentication",
        "unauthorized",
        "forbidden",
    ),
    model_not_found=(
        "404",
        "not found",
        "notfound",
        "model not found",
        "invalid model",
        "unknown model",
    ),
    content_filter=("safety", "blocked", "content filter", "harm", "recitation", "finish_reason"),
    content_filter_type="SAFETY",
    extra_content_filter_rules={"recitation": "RECITATION"},
    context_length=("context length", "too long", "token limit", "max.*token", "exceeds.*limit"),
    server_error=(
        "500",
        "502",
        "503",
        "504",
        "internal",
        "server error",
        "service unavailable",
        "temporarily unavailable",
    ),
    timeout=("timeout", "timed out", "deadline"),
)


def _classify_gemini_error(error: Exception, model: str) -> LLMError:
    """Classify a Gemini API error into a specific LLMError type.

    Args:
        error: The original exception from Gemini/LangChain.
        model: The model that was being used.

    Returns:
        An appropriate LLMError subclass with user-friendly messaging.

    """
    return classify_provider_error(error, model, _PATTERNS)


class GeminiProvider(BaseLLMProvider):
    """Google Gemini provider using LangChain.

    Supports:
    - Gemini Pro, Gemini Ultra models
    - Streaming and non-streaming chat
    - Tool calling
    """

    _METADATA: ClassVar[PluginMetadata] = PluginMetadata(
        plugin_id="gemini",
        name="Google Gemini",
        description="Google Gemini models (LangChain).",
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
        self.api_key = config.get("gemini_api_key")
        self.chat_model = config["gemini_chat_model"]

        # Initialize LangChain model
        self.llm = self._init_llm()

    def _init_llm(self) -> BaseChatModel:
        """Initialize LangChain ChatGoogleGenerativeAI."""
        kwargs = {
            "model": self.chat_model,
            "google_api_key": self.api_key,
        }

        # Add generic LLM settings
        if self.config.get("ai_temperature") is not None:
            kwargs["temperature"] = self.config.get("ai_temperature")
        effective_max = self._effective_max_tokens("gemini_max_output_tokens")
        if effective_max is not None:
            kwargs["max_output_tokens"] = effective_max

        # Bounded request timeout — LangChain forwards to the httpx client.
        timeout = self.config.get("llm_request_timeout")
        if timeout is not None:
            kwargs["timeout"] = timeout

        # Retries inside one call; None keeps the library's default.
        # langchain-google-genai maps ``max_retries`` to
        # ``HttpRetryOptions(attempts=...)``: total attempts, not retries, and
        # its docs read 0 as "the Google default (5 retries)". So N retries
        # are N + 1 attempts: 0 is one try, as for OpenAI and Anthropic.
        max_retries = self.config.get("client_max_retries")
        if max_retries is not None:
            kwargs["max_retries"] = max_retries + 1

        logger.info("gemini_initialized", provider="gemini", model=self.chat_model)
        return ChatGoogleGenerativeAI(**kwargs)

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
        """Send chat request to Gemini using LangChain."""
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
                logger.debug("semaphore_requested", provider="gemini", high_priority=high_priority)
                async with self.semaphore.acquire(high_priority=high_priority):
                    logger.debug(
                        "semaphore_acquired", provider="gemini", high_priority=high_priority
                    )
                    logger.debug(
                        "gemini_request_sent",
                        provider="gemini",
                        model=self.chat_model,
                        message_count=len(messages),
                        message_chars=message_chars(messages),
                        tools=bool(tools),
                    )
                    result = await self._make_sync_request(
                        lc_messages, tools, temperature, max_tokens
                    )
                    logger.debug(
                        "gemini_response_received",
                        provider="gemini",
                        model=self.chat_model,
                        content_length=len(result.get("content", "")),
                        has_tool_calls=bool(result.get("tool_calls")),
                    )
            else:
                logger.debug(
                    "gemini_request_sent",
                    provider="gemini",
                    model=self.chat_model,
                    message_count=len(messages),
                    message_chars=message_chars(messages),
                    tools=bool(tools),
                    priority_disabled=True,
                )
                result = await self._make_sync_request(lc_messages, tools, temperature, max_tokens)
                logger.debug(
                    "gemini_response_received",
                    provider="gemini",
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
                "gemini_chat_failed",
                provider="gemini",
                model=self.chat_model,
                error_type=type(e).__name__,
                error_message=str(e),
            )
            raise _classify_gemini_error(e, self.chat_model) from e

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
            bind_kwargs["max_output_tokens"] = max_tokens

        if bind_kwargs:
            llm_with_config = llm_with_config.bind(**bind_kwargs)

        # Bind tools if provided
        llm_with_tools = llm_with_config.bind_tools(tools) if tools else llm_with_config

        # Invoke LangChain model
        response = await llm_with_tools.ainvoke(lc_messages)

        tool_calls = format_tool_calls_response(response)

        # Usage through the one reader both paths share: LangChain normalizes
        # the Google-native counts into AIMessage.usage_metadata (None when
        # the provider omits usage).
        usage = extract_streaming_usage(response)

        # Extract finish_reason from response_metadata. langchain-google-genai
        # writes it at the top level (``response_metadata["finish_reason"]``,
        # uppercase enum-style: STOP, MAX_TOKENS, SAFETY, …); the shared helper
        # checks that first and still falls back to the older
        # ``candidates[0].finish_reason`` nesting.
        raw_finish_reason = extract_streaming_finish_reason(response)

        return {
            "content": message_text(response),
            "thinking": None,  # Gemini doesn't have separate thinking mode
            "tool_calls": tool_calls,
            "model": self.chat_model,
            "provider": "gemini",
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
            bind_kwargs["max_output_tokens"] = max_tokens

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

                # Extract content delta (gemini-3* / thought-signature
                # responses carry list content — take its text parts).
                delta_content = message_text(chunk)

                if delta_content:
                    accumulated_content += delta_content

                    yield {
                        "type": "content",
                        "delta": delta_content,
                        "accumulated": accumulated_content,
                    }

                # Gemini exposes finish_reason on its candidate metadata
                # (uppercase enum tokens like MAX_TOKENS / SAFETY).
                chunk_finish = extract_streaming_finish_reason(chunk)
                if chunk_finish:
                    raw_finish_reason = chunk_finish

            # Tool calls only parse whole on the summed chunk.
            tool_calls = format_tool_calls_response(aggregated)

            # langchain-google-genai puts per-chunk usage *deltas* on each
            # streaming chunk; the sum is the only chunk with real totals.
            usage = extract_streaming_usage(aggregated) or usage

            # Yield final chunk
            yield {
                "type": "done",
                "content": accumulated_content,
                "thinking": None,
                "tool_calls": tool_calls,
                "usage": usage,
                "model": self.chat_model,
                "provider": "gemini",
                "finish_reason": normalize_finish_reason(raw_finish_reason),
            }

        except LLMError as e:
            logger.exception(
                "gemini_streaming_failed",
                provider="gemini",
                model=self.chat_model,
                error_type=type(e).__name__,
                error_message=str(e),
                error_code=e.code,
            )
            yield error_chunk(e)
        except Exception as e:
            logger.exception(
                "gemini_streaming_failed",
                provider="gemini",
                model=self.chat_model,
                error_type=type(e).__name__,
                error_message=str(e),
            )
            classified = _classify_gemini_error(e, self.chat_model)
            yield error_chunk(classified)
