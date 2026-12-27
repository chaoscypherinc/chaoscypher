# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Message Building and Context Management.

Functions for building the message list sent to LLM providers,
including dynamic context window allocation, token budget estimation,
message format conversion, and debug logging.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.app_config import get_settings
from chaoscypher_core.services.chat.engine.constants import GROUNDED_ANSWER_POLICY, SYSTEM_PROMPT
from chaoscypher_core.services.chat.engine.outside_text import carry_notes, outside_note
from chaoscypher_core.streaming.chat.utils import (
    get_context_window_for_provider,
    strip_thinking_tags,
)
from chaoscypher_core.utils.one_line import one_line
from chaoscypher_core.utils.stream_errors import UNREADABLE_TOOL_CALL
from chaoscypher_core.utils.tokens import (
    DENSE_CHARS_PER_TOKEN,
    estimate_tokens,
    estimate_tokens_dense,
)


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings

logger = structlog.get_logger(__name__)

LIMIT_ANSWER_START = "The daily token limit was reached before an answer was written"
UNCHECKED_ANSWER_START = "The daily token limit could not be checked before an answer was written"
"""The two open the line a turn stopped by the spending limit stores as its answer; the model never sees it."""
TOOL_CALL_CUT = "tool_call_cut"
"""Warning kind of an answer whose tool calls were not run because it ended at its output limit."""
NO_ANSWER_START = "The model wrote no answer to this question"
"""Opens the line stored for a turn whose model wrote nothing, also when asked again; the model never sees it."""


UNFINISHED_ANSWER_START = "The model stopped before it answered from what it found"
"""Opens the same line under text the model wrote beside a tool call that ran; stripped for the model."""
_OUR_LINES = (
    "I apologize, but I was unable to generate a response",
    LIMIT_ANSWER_START,
    UNCHECKED_ANSWER_START,
    NO_ANSWER_START,
    UNFINISHED_ANSWER_START,
)


def without_our_line(content: str | None) -> str:
    """An assistant message without our own line about a missing answer: empty when it is only that.

    The line stands alone, or under text the model wrote before its tools ran.
    """
    text = content or ""
    if text.startswith(_OUR_LINES):
        return ""
    ends = [at for start in _OUR_LINES if (at := text.find(f"\n\n{start}")) >= 0]
    return text[: min(ends)] if ends else text


# Appended to a tool-result message whose body was head-truncated to keep the
# tool-loop prompt inside the model context window.
TOOL_RESULT_COMPACTION_NOTICE = (
    "\n... [tool result truncated by the system to keep the conversation "
    "within the model's context window]"
)


@dataclass
class ContextInfo:
    """Information about context window usage for frontend display.

    Tracks which messages are included in the LLM context and token usage.
    """

    total_messages: int
    messages_in_context: int
    first_in_context_index: int  # Messages before this index are "out of context"
    tokens_used: int
    tokens_available: int
    context_window: int
    provider: str
    model: str


@dataclass
class MessageBuildResult:
    """Result of building messages for LLM with context info.

    Contains both the messages to send and metadata for the UI.
    """

    messages_for_llm: list[dict[str, Any]]
    context_info: ContextInfo


def _count_tool_call_tokens(tool_calls: list[dict[str, Any]], tool_call_overhead: int) -> int:
    """Count estimated tokens for a list of tool calls.

    Args:
        tool_calls: List of tool call dicts with function name and arguments
        tool_call_overhead: Per-tool-call structural overhead (tokens)

    Returns:
        Estimated token count for all tool calls

    """
    tokens = 0
    for tool_call in tool_calls:
        # Count function name
        func = tool_call.get("function", {})
        name = func.get("name", "")
        if name:
            tokens += estimate_tokens(name)

        # Count arguments (can be large JSON strings — dense content)
        arguments = func.get("arguments", "")
        if arguments:
            if isinstance(arguments, str):
                tokens += estimate_tokens_dense(arguments)
            else:
                # If arguments is a dict, stringify it
                tokens += estimate_tokens_dense(json.dumps(arguments))

        tokens += tool_call_overhead

    return tokens


def _estimate_message_tokens_full(
    msg: dict[str, Any],
    tool_call_overhead: int,
    message_overhead: int,
) -> int:
    """Estimate total tokens for a message including content and tool calls.

    Args:
        msg: Message dictionary with content and optional tool_calls/extra_metadata
        tool_call_overhead: Per-tool-call structural overhead (tokens)
        message_overhead: Per-message structural overhead (tokens)

    Returns:
        Estimated token count for the entire message

    """
    tokens = 0

    # Count content tokens. Tool results are dense JSON and tokenize at
    # ~3 chars/token, not prose's ~4 — under-counting them let oversized
    # tool-loop prompts pass the budget check and silently overflow the
    # context window (live 2026-06-10: 102,168 chars -> >=32,763 tokens).
    content = msg.get("content", "")
    if content:
        if msg.get("role") == "tool":
            tokens += estimate_tokens_dense(content)
        else:
            tokens += estimate_tokens(content)

    # Count tool calls tokens (from extra_metadata for stored messages)
    extra_metadata = msg.get("extra_metadata") or {}
    tool_calls = extra_metadata.get("tool_calls") or msg.get("tool_calls")

    if tool_calls and isinstance(tool_calls, list):
        tokens += _count_tool_call_tokens(tool_calls, tool_call_overhead)

    tokens += message_overhead

    return tokens


def _estimate_context_budget(
    settings: Settings | None,
    system_prompt_tokens: int,
) -> tuple[int, int, str, str, Any]:
    """Estimate the token budget available for chat history.

    Calculates how many tokens can be allocated to conversation messages
    based on the context window, system prompt size, and tool overhead.

    Args:
        settings: Application settings (optional, uses defaults if not provided)
        system_prompt_tokens: Number of tokens in the system prompt

    Returns:
        Tuple of (history_budget, context_window, provider, model, chat_context_settings)

    """
    if settings:
        context_window, provider, model = get_context_window_for_provider(settings)
        cc = settings.chat_context
    else:
        from chaoscypher_core.app_config import ChatContextSettings

        cc = ChatContextSettings()
        context_window, provider, model = cc.default_context_window, "unknown", "unknown"

    history_budget = int(
        (context_window * cc.history_allocation_percent)
        - system_prompt_tokens
        - cc.tools_token_estimate
    )
    history_budget = max(history_budget, cc.min_history_budget_tokens)

    return history_budget, context_window, provider, model, cc


def _collect_messages_within_budget(
    messages: list[dict[str, Any]],
    max_tokens: int,
    estimate_fn: Any,
) -> tuple[list[dict[str, Any]], int, int]:
    """Collect messages from newest to oldest within a token budget.

    Iterates backward through the message list, accumulating messages
    until the budget is exhausted. A run of tool results is one group, taken
    whole or not at all: they answer the calls of one assistant message, and a
    provider refuses a call that lost one of its results. When older messages
    were left out, the window starts at its first user message: Gemini refuses
    a history that opens with an answer or a tool call.

    Args:
        messages: Filtered message list in chronological order
        max_tokens: Maximum token budget for history
        estimate_fn: Function to estimate tokens for a single message

    Returns:
        Tuple of (selected_messages, tokens_used, first_in_context_index)

    """
    tokens_used = 0
    selected: list[dict[str, Any]] = []
    first_in_context_index = len(messages)  # Start assuming none included

    end = len(messages)
    while end > 0:
        start = end - 1
        if messages[start].get("role") == "tool":
            while start > 0 and messages[start - 1].get("role") == "tool":
                start -= 1
        group = messages[start:end]
        group_tokens = sum(estimate_fn(msg) for msg in group)

        # Check if adding this group would exceed budget
        if tokens_used + group_tokens > max_tokens:
            break

        tokens_used += group_tokens
        selected[:0] = group  # Prepend to maintain order
        first_in_context_index = start
        end = start

    if first_in_context_index > 0:
        opening = next((i for i, m in enumerate(selected) if m.get("role") == "user"), 0)
        tokens_used -= sum(estimate_fn(msg) for msg in selected[:opening])
        selected = selected[opening:]
        first_in_context_index += opening

    return selected, tokens_used, first_in_context_index


def _convert_message_to_llm_format(message: dict[str, Any]) -> dict[str, Any]:
    """Convert a single stored message to the format expected by LLM providers.

    Handles tool messages (with tool_call_id), assistant messages (thinking tags
    removed), and user messages. A stored answer's ``tool_calls`` are not
    copied: they were answered before it, so :func:`_convert_history` puts them
    ahead of their results.

    Args:
        message: Stored message dict with role, content, and optional extra_metadata

    Returns:
        Message dict in LLM-compatible format

    """
    if message["role"] == "tool":
        extra_metadata = message.get("extra_metadata") or {}
        return {
            "role": message["role"],
            "content": message["content"],
            "tool_call_id": extra_metadata.get("tool_call_id") or "",
        }

    clean_content = strip_thinking_tags(message["content"])
    return {"role": message["role"], "content": clean_content}


def _stored_calls(message: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The tool calls a stored assistant row carries (none for any other row)."""
    if not message or message.get("role") != "assistant":
        return []
    calls = (message.get("extra_metadata") or {}).get("tool_calls")
    return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []


def _calls_by_result(messages: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """The call each stored tool result answers, keyed by the row's ``id()``.

    The worker stores a turn as ``[results…, answer]`` with the turn's calls on
    the answer; an older row order has the calls ahead of the results. Both
    neighbours of a run of results are read. An answer may also hold earlier
    turns' calls, whose ids can repeat, so the run is matched from its end
    against the calls from theirs, each call used once: by id, or by tool name
    for a result stored without an id. A result with no call on record has no
    entry; :func:`_convert_history` makes a call for it from its tool name.
    """
    found: dict[int, dict[str, Any]] = {}
    end = len(messages)
    while end > 0:
        start = end - 1
        if (messages[start] or {}).get("role") == "tool":
            while start > 0 and (messages[start - 1] or {}).get("role") == "tool":
                start -= 1
            pool = [
                *_stored_calls(messages[start - 1] if start else None),
                *_stored_calls(messages[end] if end < len(messages) else None),
            ]
            for row in reversed(messages[start:end]):
                metadata = row.get("extra_metadata") or {}
                call_id, name = metadata.get("tool_call_id"), metadata.get("name")
                for i in range(len(pool) - 1, -1, -1):
                    call = pool[i]
                    if (
                        call.get("id") == call_id
                        if call_id
                        else (call.get("function") or {}).get("name") == name
                    ):
                        found[id(row)] = pool.pop(i)
                        break
        end = start
    return found


def _convert_history(
    messages: list[dict[str, Any]], calls: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Convert stored rows to provider messages, each tool result behind its call.

    OpenAI, Anthropic and Gemini refuse a tool result that does not follow the
    assistant message with the matching call, so every run of results gets one
    assistant message carrying exactly its calls. Ids must be unique over the
    whole request; one that is missing or repeats an earlier turn's is replaced
    on both sides.

    Args:
        messages: The stored rows in the window, chronological.
        calls: :func:`_calls_by_result` over the whole chat (the row that held
            the calls may be filtered out or outside the window).

    Returns:
        The provider messages.

    """
    converted: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    carrier: dict[str, Any] | None = None
    for row in messages:
        message = _convert_message_to_llm_format(row)
        if row["role"] != "tool":
            carrier = None
            # A blank assistant row only held calls; providers refuse empty text.
            if row["role"] != "assistant" or message["content"]:
                converted.append(message)
            continue

        call_id = message["tool_call_id"]
        if not call_id or call_id in used_ids:
            call_id = f"call_history_{len(used_ids)}"
        used_ids.add(call_id)
        message["tool_call_id"] = call_id
        function = (calls.get(id(row)) or {}).get("function") or {
            "name": (row.get("extra_metadata") or {}).get("name") or "tool",
            "arguments": "{}",
        }
        if carrier is None:
            carrier = {"role": "assistant", "content": "", "tool_calls": []}
            converted.append(carrier)
        carrier["tool_calls"].append({"id": call_id, "type": "function", "function": function})
        converted.append(message)
    return converted


def _answer_policy_on(settings: Settings | None = None) -> bool:
    """``graphrag.answer_policy`` for the configured chat model, its profile resolved."""
    from chaoscypher_core.graphrag_profiles import chat_model_of, resolve_graphrag_profile

    app = settings or get_settings()
    graphrag = resolve_graphrag_profile(app.graphrag, model=chat_model_of(app.llm))
    return bool(graphrag.answer_policy)


def build_messages_for_llm(
    chat: dict[str, Any],
    chat_id: str,
    settings: Settings | None = None,
    source_metadata: list[dict[str, Any]] | None = None,
) -> MessageBuildResult:
    """Build message list for LLM from chat history with dynamic context allocation.

    Allocates 50% of context window to chat history (conservative for tool responses).
    Iterates from newest to oldest messages until budget is exhausted.

    Args:
        chat: Chat data with messages
        chat_id: Chat ID for logging
        settings: Application settings (optional, uses defaults if not provided)
        source_metadata: Optional source info for a scoped chat. The scope rules join
            the system prompt; the titles, which are outside text, go in a note at
            the top of the first user message.

    Returns:
        MessageBuildResult with messages and context info for UI

    """
    # Calculate token budgets
    system_prompt_tokens = estimate_tokens(SYSTEM_PROMPT)
    history_budget, context_window, provider, model, cc = _estimate_context_budget(
        settings, system_prompt_tokens
    )
    estimate_message_tokens = partial(
        _estimate_message_tokens_full,
        tool_call_overhead=cc.tool_call_token_overhead,
        message_overhead=cc.message_structure_token_overhead,
    )

    # Build system prompt (with optional source scope context). The grounded answer
    # policy rides on the engine's GraphRAG settings, as the search handler's own do.
    system_content = SYSTEM_PROMPT
    if _answer_policy_on(settings):
        system_content += f"\n\n{GROUNDED_ANSWER_POLICY}"
    scope_notes: list[str] = []
    if source_metadata:
        # The id too: it shares the title's line, so it must not be able to break it either.
        source_lines = "\n".join(
            f'- "{one_line(s["title"])}" ({one_line(s["id"])})' for s in source_metadata
        )
        scope_notes = [
            outside_note(
                "The titles and ids of the documents this conversation is limited to.",
                source_lines,
            )
        ]
        system_content += (
            "\n\n--- SOURCE SCOPE ---\n"
            "This conversation is scoped to a set of source documents, listed in a "
            "note at the top of the user's first message.\n"
            "All your searches and graph queries are automatically filtered to these sources.\n"
            "You do not have access to data from other sources in this conversation.\n"
            "If you cannot find the answer within these sources, say so — do not speculate."
        )

    # Start with system prompt
    messages_for_llm: list[dict[str, Any]] = [{"role": "system", "content": system_content}]

    # Leave out our own lines about an answer that was not written (never the user's words)
    all_messages = chat.get("messages", [])
    filtered_messages = []
    for msg in all_messages:
        if msg and msg.get("role") == "assistant" and msg.get("content"):
            written = without_our_line(msg["content"])
            if not written:
                continue
            msg = {**msg, "content": written}  # noqa: PLW2901 - the same message, less our line
        if msg:
            filtered_messages.append(msg)

    # Collect messages within budget (newest to oldest)
    messages_to_include, tokens_used, first_in_context_index = _collect_messages_within_budget(
        filtered_messages, history_budget, estimate_message_tokens
    )

    logger.debug(
        "chat_stream_dynamic_context",
        chat_id=chat_id,
        context_window=context_window,
        history_budget=history_budget,
        total_messages=len(filtered_messages),
        messages_included=len(messages_to_include),
        tokens_used=tokens_used,
        first_in_context_index=first_in_context_index,
    )

    # Convert included messages to LLM format
    history = _convert_history(messages_to_include, _calls_by_result(all_messages))
    messages_for_llm.extend(carry_notes(history, scope_notes))

    # Build context info for frontend
    context_info = ContextInfo(
        total_messages=len(filtered_messages),
        messages_in_context=len(messages_to_include),
        first_in_context_index=first_in_context_index,
        tokens_used=tokens_used + system_prompt_tokens,
        tokens_available=history_budget,
        context_window=context_window,
        provider=provider,
        model=model,
    )

    return MessageBuildResult(
        messages_for_llm=messages_for_llm,
        context_info=context_info,
    )


def enforce_tool_loop_budget(
    messages_for_llm: list[dict[str, Any]],
    settings: Settings | None,
    chat_id: str,
) -> dict[str, Any] | None:
    """Compact older tool results in place so the prompt fits the context window.

    The tool-calling loop appends large JSON tool results to
    ``messages_for_llm`` every iteration with no per-call budget. Once the
    prompt exceeds the provider context window, Ollama silently truncates the
    HEAD of the prompt (``keep=4``) — the system prompt and the user's
    question are the first content dropped, which degrades multi-hop answers
    to confident 1-2 sentence fragments.

    Compaction head-truncates tool-result message bodies (oldest first) down
    to ``compacted_tool_result_max_chars`` and appends
    :data:`TOOL_RESULT_COMPACTION_NOTICE`. Tool results from the current
    batch (after the last assistant tool_calls message) are only compacted as
    a last resort, since the imminent follow-up call reasons over exactly
    those results.

    Args:
        messages_for_llm: Message list for the next LLM call (mutated in place).
        settings: Application settings (None disables enforcement).
        chat_id: Chat ID for logging.

    Returns:
        Summary dict (tokens_before/tokens_after/budget/context_window/
        compacted_count/still_over_budget) when compaction ran, or None when
        the prompt already fit.

    """
    if settings is None:
        return None

    # Best-effort: budget enforcement must never break the stream itself
    # (e.g. partially faked settings in tests).
    try:
        context_window, provider, model = get_context_window_for_provider(settings)
        cc = settings.chat_context
        budget = context_window - cc.response_token_reserve
        estimate = partial(
            _estimate_message_tokens_full,
            tool_call_overhead=cc.tool_call_token_overhead,
            message_overhead=cc.message_structure_token_overhead,
        )
        tokens_before = sum(estimate(m) for m in messages_for_llm) + cc.tools_token_estimate
        within_budget = tokens_before <= budget
    except (TypeError, AttributeError) as e:
        logger.debug(
            "chat_stream_budget_check_skipped",
            chat_id=chat_id,
            error_type=type(e).__name__,
        )
        return None

    if within_budget:
        return None

    # Tool results after the last assistant tool_calls message belong to the
    # current batch; everything before it is an older, already-reasoned-over
    # result and gets compacted first.
    last_assistant_idx = -1
    for i, msg in enumerate(messages_for_llm):
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            last_assistant_idx = i

    max_chars = cc.compacted_tool_result_max_chars
    tokens = tokens_before
    compacted_count = 0

    def _compact(msg: dict[str, Any]) -> int:
        nonlocal compacted_count
        content = msg.get("content") or ""
        if len(content) <= max_chars + len(TOOL_RESULT_COMPACTION_NOTICE):
            return 0
        before = estimate(msg)
        msg["content"] = content[:max_chars] + TOOL_RESULT_COMPACTION_NOTICE
        compacted_count += 1
        return before - estimate(msg)

    # Pass 1: older tool results, oldest first.
    for i, msg in enumerate(messages_for_llm):
        if tokens <= budget:
            break
        if msg.get("role") == "tool" and i < last_assistant_idx:
            tokens -= _compact(msg)

    # Pass 2: current-batch tool results, only if still over budget. The
    # imminent follow-up call reasons over exactly these results, so trim
    # only what the deficit requires (largest first) instead of slashing
    # every result to the floor — a 70K-char graphrag result a few hundred
    # tokens over budget should lose a few hundred tokens, not 97% of it.
    if tokens > budget:
        current_batch = [
            m
            for i, m in enumerate(messages_for_llm)
            if m.get("role") == "tool" and i > last_assistant_idx
        ]
        current_batch.sort(key=lambda m: len(m.get("content") or ""), reverse=True)
        for msg in current_batch:
            if tokens <= budget:
                break
            content = msg.get("content") or ""
            before = estimate(msg)
            # Token room left for this message if everything else stays.
            allowed = budget - (tokens - before)
            target = (
                (allowed - cc.message_structure_token_overhead) * DENSE_CHARS_PER_TOKEN
                - len(TOOL_RESULT_COMPACTION_NOTICE)
                - DENSE_CHARS_PER_TOKEN  # floor-rounding slack
            )
            target = max(max_chars, target)
            if target >= len(content):
                continue
            msg["content"] = content[:target] + TOOL_RESULT_COMPACTION_NOTICE
            compacted_count += 1
            tokens -= before - estimate(msg)

    summary = {
        "tokens_before": tokens_before,
        "tokens_after": tokens,
        "budget": budget,
        "context_window": context_window,
        "compacted_count": compacted_count,
        "still_over_budget": tokens > budget,
    }
    logger.warning(
        "chat_stream_tool_loop_compacted",
        chat_id=chat_id,
        provider=provider,
        model=model,
        **summary,
    )
    return summary


def cut_in_a_tool_call(done_chunk: dict[str, Any] | None) -> bool:
    """Whether an answer that calls tools ended at its output limit, so its calls cannot be trusted.

    The limit can fall inside an argument. Ollama closes such a call as if it
    were whole: ``{"query": "Who is"}`` reads like any other.
    """
    done = done_chunk or {}
    return done.get("finish_reason") == "length" and bool(done.get("tool_calls"))


def why_nothing_was_written(done_chunk: dict[str, Any] | None) -> str | None:
    """The warning kind that explains an answer with no text, None when its model just ended."""
    if cut_in_a_tool_call(done_chunk):
        return TOOL_CALL_CUT
    finish = (done_chunk or {}).get("finish_reason")
    return {"length": "output_truncated", UNREADABLE_TOOL_CALL: UNREADABLE_TOOL_CALL}.get(
        str(finish)
    )


def detect_truncation_warnings(
    done_chunk: dict[str, Any],
    settings: Settings | None,
    chat_id: str,
) -> list[dict[str, str]]:
    """Detect silent truncation signals on a provider ``done`` chunk.

    Independent signals, the first two verified against Ollama behavior:

    - ``finish_reason == "length"`` — generation stopped because the output
      token budget (or the remaining context room) ran out; the visible
      answer is cut off mid-thought, or its tool calls are not run
      (:func:`cut_in_a_tool_call`).
    - ``usage.prompt_tokens`` pinned at the context window — Ollama silently
      truncates an oversized prompt (server log: ``truncating input prompt``)
      and reports ``prompt_eval_count == num_ctx - 1``; the count is the only
      response-level signal that instructions/history were dropped.
    - ``finish_reason`` :data:`UNREADABLE_TOOL_CALL` — the server gave up on
      the tool call the model wrote.

    Args:
        done_chunk: Provider done chunk with finish_reason/usage fields.
        settings: Application settings (None skips the overflow check).
        chat_id: Chat ID for logging.

    Returns:
        List of ``{"kind", "message"}`` warning dicts (possibly empty),
        context_overflow last.

    """
    warnings: list[dict[str, str]] = []

    if cut_in_a_tool_call(done_chunk):
        warnings.append(
            {
                "kind": TOOL_CALL_CUT,
                "message": (
                    "The model ran out of room while writing a tool call, so that call did not "
                    "run. Increase the model's context window or output token limit in Settings, "
                    "or ask a narrower question."
                ),
            }
        )
    elif done_chunk.get("finish_reason") == "length":
        warnings.append(
            {
                "kind": "output_truncated",
                "message": (
                    "The model ran out of room and this answer was cut off. "
                    "Increase the model's context window or output token limit "
                    "in Settings, or ask a narrower question."
                ),
            }
        )

    if done_chunk.get("finish_reason") == UNREADABLE_TOOL_CALL:
        warnings.append(
            {
                "kind": UNREADABLE_TOOL_CALL,
                "message": (
                    "The model server could not read a tool call of the model, so that call "
                    "did not run. Most often the model ran out of room while writing it."
                ),
            }
        )

    usage = done_chunk.get("usage") or {}
    prompt_tokens = usage.get("prompt_tokens") or 0
    if settings is not None and prompt_tokens:
        # Best-effort diagnostics: a malformed usage payload or partially
        # faked settings must never break the stream itself.
        try:
            context_window, provider, _model = get_context_window_for_provider(settings)
            margin = settings.chat_context.context_overflow_warning_margin
            overflowed = prompt_tokens >= context_window - margin
        except (TypeError, AttributeError) as e:
            logger.debug(
                "chat_stream_overflow_check_skipped",
                chat_id=chat_id,
                error_type=type(e).__name__,
            )
            overflowed = False
        if overflowed:
            hint = (
                "Increase the Ollama context window (Settings → LLM → context size)"
                if provider == "ollama"
                else "Increase the model's context window in Settings → LLM"
            )
            warnings.append(
                {
                    "kind": "context_overflow",
                    "message": (
                        f"The conversation and tool results filled the model's "
                        f"context window ({prompt_tokens:,} of {context_window:,} "
                        "tokens). Earlier context — including instructions and "
                        "your question — may have been dropped, degrading this "
                        f"answer. {hint}, or start a new chat."
                    ),
                }
            )

    if warnings:
        logger.warning(
            "chat_stream_truncation_detected",
            chat_id=chat_id,
            kinds=[w["kind"] for w in warnings],
            finish_reason=done_chunk.get("finish_reason"),
            prompt_tokens=prompt_tokens,
        )
    return warnings


def log_messages_debug(
    messages_for_llm: list[dict[str, Any]],
    chat: dict[str, Any],
    chat_id: str,
) -> None:
    """Log detailed debug information about messages.

    Args:
        messages_for_llm: Messages prepared for LLM
        chat: Original chat data
        chat_id: Chat ID for logging

    """
    # Message type breakdown
    message_types: dict[str, int] = {}
    for msg in messages_for_llm:
        role = msg.get("role", "unknown")
        message_types[role] = message_types.get(role, 0) + 1

    logger.debug(
        "chat_stream_request_payload",
        chat_id=chat_id,
        chat_message_number=len(chat["messages"]),
        total_messages=len(messages_for_llm),
        message_breakdown=message_types,
    )

    # Individual message inspection: sizes only, never what was said
    for idx, msg in enumerate(messages_for_llm):
        logger.debug(
            "chat_stream_message_inspection",
            chat_id=chat_id,
            message_index=idx + 1,
            total_messages=len(messages_for_llm),
            role=msg.get("role", "unknown"),
            content_length=len(msg.get("content") or ""),
        )

        # Metadata fields
        metadata_info: dict[str, int | str] = {}
        if "thinking" in msg:
            metadata_info["thinking_length"] = len(msg["thinking"])
        if "tool_calls" in msg:
            tool_call_count = len(msg["tool_calls"]) if isinstance(msg["tool_calls"], list) else 1
            metadata_info["tool_call_count"] = tool_call_count
        if "tool_call_id" in msg:
            metadata_info["tool_call_id"] = msg["tool_call_id"]
        if "name" in msg:
            metadata_info["name"] = msg["name"]

        if metadata_info:
            logger.debug(
                "chat_stream_message_metadata",
                chat_id=chat_id,
                message_index=idx + 1,
                **metadata_info,
            )

    # Token estimate
    total_chars = sum(len(str(msg.get("content", ""))) for msg in messages_for_llm)
    estimated_tokens = total_chars // 4
    logger.debug(
        "chat_stream_token_estimate",
        chat_id=chat_id,
        estimated_tokens=estimated_tokens,
        total_chars=total_chars,
    )


__all__ = [
    "TOOL_RESULT_COMPACTION_NOTICE",
    "ContextInfo",
    "MessageBuildResult",
    "build_messages_for_llm",
    "detect_truncation_warnings",
    "enforce_tool_loop_budget",
    "log_messages_debug",
]
