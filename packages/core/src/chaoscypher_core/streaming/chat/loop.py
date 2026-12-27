# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Shared chat tool-calling loop.

THE single implementation of the chat LLM + tool iteration loop, extracted
from the queued worker (the most feature-complete path after the 2026-06-10
Phase-0 fixes). Consumers plug in transport via :class:`ChatEventSink`
(Valkey pub/sub for the worker, console rendering for the CLI, a collector
for tests) and tool-approval decisions via :class:`ApprovalBroker`.

The loop OWNS: iteration control, duplicate-call filtering + guidance,
prompt-budget compaction, truncation warnings, unfulfilled-intent retry,
leaked-tool-call/empty-answer recovery, the forced final answer, tool
execution, event emission, and message buffering (``pending_messages``).

The CALLER owns: chat status transitions, persistence of the buffered
messages, done-event publication, the daily spend total (``spend_guard`` reads
it before every call, ``spend_record`` adds each call to it), and queue/idempotency
semantics. Buffered messages are only ever persisted by the caller on the
success path — a run that raises leaves nothing behind, which is what makes
a transient-error retry idempotent.
"""

import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from chaoscypher_core.exceptions import LLMSpendCapExceededError, LLMSpendCheckError
from chaoscypher_core.services.workflows.tools.engine.chunk_hydration import fence_untrusted
from chaoscypher_core.streaming.chat.metering import MeteredProvider, SpendRecord
from chaoscypher_core.streaming.chat.repetition import RepetitionGuard, trim_repeats
from chaoscypher_core.utils.id import generate_tool_call_id
from chaoscypher_core.utils.logging.app_config import get_logger
from chaoscypher_core.utils.stream_errors import (
    UNREADABLE_TOOL_CALL,
    error_from_stream_chunk,
    stream_error_event,
)
from chaoscypher_core.utils.text_patterns import CONTROL_CHAR_PATTERN


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Pluggable transports
# ---------------------------------------------------------------------------


class ChatEventSink(Protocol):
    """Destination for loop events (content deltas, tool events, warnings).

    Implementations MUST NOT raise out of ``emit`` — event delivery is
    best-effort and must never break the chat turn itself.
    """

    async def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        """Deliver one event."""
        ...


class ApprovalBroker(Protocol):
    """Source of tool-approval decisions (cross-process for the worker).

    ``approval_id`` is made here for each question. The model server's call id
    is not used: one that repeats its ids would let the answer to an old
    question decide a new one.
    """

    async def request(
        self,
        chat_id: str,
        approval_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        iteration: int,
    ) -> None:
        """Record that a decision is needed for this tool call."""
        ...

    async def wait(self, chat_id: str, approval_id: str, timeout_s: float) -> str:
        """Block until a decision arrives.

        Returns 'approve' / 'reject' / 'timeout' (anything but 'approve'
        denies the call — fail-closed).
        """
        ...


class AutoApproveBroker:
    """Fallback broker: every tool call is approved immediately.

    Used when a host process has no decision transport (and by tests that
    exercise the loop without approval semantics).
    """

    async def request(
        self,
        chat_id: str,
        approval_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        iteration: int,
    ) -> None:
        """No-op — nothing to record."""

    async def wait(self, chat_id: str, approval_id: str, timeout_s: float) -> str:
        """Immediately approve."""
        return "approve"


SpendGuard = Callable[[], Awaitable[None]]
"""Raises (e.g. LLMSpendCapExceededError) when the spend cap is reached.

Invoked before every LLM call. Before the first one an exception propagates to
the caller, which classifies it (permanent caps fail the chat without retry);
before a later one it ends the turn without an answer, with a line that says why.
"""

CancelCheck = Callable[[], Awaitable[bool]]
"""Returns True when the user requested cancellation of the running turn.

Checked at step boundaries (before each tool execution and before each
follow-up LLM call). Exceptions are treated as not-cancelled — a broken
transport keeps the turn running rather than killing it (fail-open).
"""


# ---------------------------------------------------------------------------
# Loop inputs / outputs
# ---------------------------------------------------------------------------


@dataclass
class LLMDebugInfo:
    """Debug information about LLM request/response for advanced UI display.

    Captures the raw input/output of LLM calls for debugging and transparency.
    (Moved from the deleted SSE handler when the loops were unified.)
    """

    provider: str
    model: str
    initial_messages: list[dict[str, Any]] = field(default_factory=list)
    tools: list[dict[str, Any]] = field(default_factory=list)
    final_messages: list[dict[str, Any]] = field(default_factory=list)
    response_content: str = ""
    tool_calls_made: int = 0
    iterations: int = 0
    timing: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "provider": self.provider,
            "model": self.model,
            "initial_messages": self.initial_messages,
            "tools": self.tools,
            "final_messages": self.final_messages,
            "response_content": self.response_content,
            "tool_calls_made": self.tool_calls_made,
            "iterations": self.iterations,
            "timing": self.timing,
        }


@dataclass
class ChatLoopDeps:
    """Everything the shared loop needs from its host process."""

    chat_id: str
    provider: Any
    tool_executor: Any
    chat_service: Any
    settings: Settings
    sink: ChatEventSink
    approval: ApprovalBroker = field(default_factory=AutoApproveBroker)
    spend_guard: SpendGuard | None = None
    spend_record: SpendRecord | None = None
    """Given each model call's tokens as the call ends, whatever ended it
    (:class:`~chaoscypher_core.streaming.chat.metering.MeteredProvider`)."""
    cancel_check: CancelCheck | None = None
    tools: list[dict[str, Any]] | None = None
    decoding_attempt: int = 0
    """Which deliberate re-ask of this turn this is: 0 the first answer, ``n`` the n-th
    regenerate. The turn asks with :func:`~chaoscypher_core.utils.decoding.turn_decoding`'s
    seed and, on a regenerate, its raised temperature (``chat.regenerate_temperature``; audit
    wave 5: under pinned decoding a regenerate returned the same answer)."""


@dataclass
class ChatLoopResult:
    """Outcome of one full chat turn through the shared loop."""

    content: str = ""
    thinking: str | None = None
    total_tool_calls: int = 0
    error_occurred: bool = False
    error_stage: str | None = None  # "initial_stream" | "tool_loop"
    cancelled: bool = False
    warnings: list[dict[str, str]] = field(default_factory=list)
    pending_messages: list[dict[str, Any]] = field(default_factory=list)
    tool_timings: list[dict[str, Any]] = field(default_factory=list)
    decoding: dict[str, Any] = field(default_factory=dict)
    """The seed the turn asked with and its attempt (``{"seed", "attempt"}``), recorded on the answer."""


@dataclass
class _Ending:
    """What a turn that ends without an answer can still tell the person."""

    reason: str | None = None
    """The warning kind of the last answer that held nothing (``why_nothing_was_written``)."""
    text: str = ""
    """The last text the model wrote beside a tool call, unless it only told of the call."""

    def keep(self, text: str) -> None:
        """Remember ``text`` if it says something to the person."""
        from chaoscypher_core.streaming.chat.tools import (
            contains_leaked_tool_call,
            is_intent_fragment,
        )
        from chaoscypher_core.streaming.chat.utils import strip_thinking_tags

        if not (_no_answer(text) or is_intent_fragment(text) or contains_leaked_tool_call(text)):
            self.text = strip_thinking_tags(text)


@dataclass
class _ToolLoopState:
    """Mutable state for the tool-calling iteration loop."""

    content: str = ""
    thinking: str | None = None
    all_thinking_parts: list[str] = field(default_factory=list)
    total_tool_calls: int = 0
    iteration: int = 0
    calls_were_cut: bool = False
    """Whether a round's calls were refused because the answer ended at its output limit.
    It happens once a turn; nothing ran in that round, so the turn gets one more."""

    def start_refused_round(self) -> None:
        """Drop the text beside the calls: it often tells of a step that was not done."""
        self.content = ""
        self.calls_were_cut = True


# ---------------------------------------------------------------------------
# Stream consumption
# ---------------------------------------------------------------------------


async def consume_llm_stream(
    llm_result: Any,
    sink: ChatEventSink,
    chat_id: str,
    guard: RepetitionGuard | None = None,
) -> tuple[str, str | None, list[Any] | None, bool, dict[str, Any] | None]:
    """Consume an LLM streaming response and forward events to the sink.

    Iterates over the async stream, forwarding content and thinking deltas,
    and returns the accumulated state.

    Args:
        llm_result: Async iterator of LLM response chunks.
        sink: Event destination.
        chat_id: Chat ID for logging.
        guard: A :class:`RepetitionGuard` fed every thinking and content
            delta; when it trips the stream is closed and the done chunk is
            ``{"finish_reason": "loop", "loop_phase": "thinking" | "content",
            "loop_reason": ...}``, with the content's repeated tail trimmed.

    Returns:
        Tuple of (accumulated_content, thinking, tool_calls, stream_error,
        done_chunk). The raw done chunk carries ``finish_reason``/``usage``
        for truncation detection; None when the stream ended without one.

    """
    accumulated_content = ""
    thinking: str | None = None
    tool_calls: list[Any] | None = None
    stream_error = False
    done_chunk: dict[str, Any] | None = None
    thinking_seen = 0

    try:
        async for chunk in llm_result:
            chunk_type = chunk.get("type")

            if chunk_type == "content":
                delta = chunk.get("delta", "")
                accumulated_content = chunk.get("accumulated", accumulated_content)
                if guard is not None and guard.feed(delta):
                    accumulated_content = trim_repeats(accumulated_content, guard.max_consecutive)
                    done_chunk = _loop_done("content", guard, accumulated_content, chat_id)
                    break
                await sink.emit(
                    "content",
                    {"delta": delta, "accumulated": accumulated_content},
                )

            elif chunk_type == "thinking_delta":
                thinking = chunk.get("accumulated", "")
                if guard is not None and guard.feed((thinking or "")[thinking_seen:]):
                    done_chunk = _loop_done("thinking", guard, accumulated_content, chat_id)
                    break
                thinking_seen = len(thinking or "")
                await sink.emit("thinking_delta", {"thinking": thinking})

            elif chunk_type == "error":
                # the one stream classifier (audit wave 5): the event carries its
                # verdict, so every reader retries the failure the same way
                error = error_from_stream_chunk(chunk)
                logger.error(
                    "chat_completion_stream_error",
                    chat_id=chat_id,
                    error=error.message,
                    error_code=error.code,
                    is_retryable=error.is_retryable,
                )
                await sink.emit("error", stream_error_event(error))
                stream_error = True
                break

            elif chunk_type == "done":
                accumulated_content = chunk.get("content", accumulated_content)
                thinking = chunk.get("thinking", thinking)
                tool_calls = chunk.get("tool_calls")
                done_chunk = chunk
                logger.info(
                    "chat_completion_stream_done",
                    chat_id=chat_id,
                    content_length=len(accumulated_content) if accumulated_content else 0,
                    tool_call_count=len(tool_calls) if tool_calls else 0,
                )
                break
    finally:
        if hasattr(llm_result, "aclose"):
            await llm_result.aclose()

    return accumulated_content, thinking, tool_calls, stream_error, done_chunk


def _loop_done(phase: str, guard: RepetitionGuard, content: str, chat_id: str) -> dict[str, Any]:
    """The done chunk a stream the guard stopped ends with."""
    logger.warning(
        "chat_stream_loop_detected",
        chat_id=chat_id,
        phase=phase,
        reason=guard.reason,
        content_length=len(content),
    )
    return {
        "type": "done",
        "content": content,
        "finish_reason": "loop",
        "loop_phase": phase,
        "loop_reason": guard.reason,
    }


def _as_stream(response: Any) -> Any:
    """The chunk iterator of a streamed chat call.

    A raw provider returns the async iterator; :class:`LLMProvider` wraps it in
    an ``LLMChatResponse`` (``is_stream``, ``stream``), which the benchmark's
    chat stage gets. Both are accepted (2026-10-05: the first guard-check run
    errored on all 120 questions on the wrapped shape).
    """
    if getattr(response, "is_stream", False) and getattr(response, "stream", None) is not None:
        return response.stream
    return response


def repetition_guard(settings: Any) -> RepetitionGuard:
    """A fresh guard with the chat settings' thresholds (defaults when they are missing)."""
    chat = getattr(settings, "chat", None)
    return RepetitionGuard(
        max_consecutive=int(getattr(chat, "loop_max_consecutive_lines", 8)),
        max_occurrences=int(getattr(chat, "loop_max_line_occurrences", 25)),
    )


_THINK_OPEN = re.compile(r"^\s*<think(?:ing)?>", re.IGNORECASE)
"""Reasoning streamed as answer text: the content opens with a think tag (stripped only at the end)."""


def reasoning_in_content(content: str) -> bool:
    """Whether the streamed answer text is the model's reasoning: it opens with ``<think>``."""
    return bool(_THINK_OPEN.match(content or ""))


def _thinking_loop(
    done: dict[str, Any] | None,
    content: str,
    thinking: str | None,
    *,
    enable_thinking: bool,
    reasoning_as_content: bool,
) -> bool:
    """Whether a stopped stream looped in the model's reasoning, wherever the reasoning streamed.

    A thinking-phase loop before any answer text, or a content-phase loop
    whose content is reasoning: it opens with ``<think>``, or the caller knows
    the model declares thinking but streams it as content
    (``reasoning_as_content``) and no thinking arrived on the thinking channel.
    """
    if done is None or done.get("finish_reason") != "loop" or not enable_thinking:
        return False
    if done.get("loop_phase") == "thinking":
        return not content.strip()
    if done.get("loop_phase") != "content":
        return False
    return reasoning_in_content(content) or (reasoning_as_content and not (thinking or "").strip())


async def guarded_chat(
    provider: Any,
    messages: list[Any],
    *,
    sink: ChatEventSink,
    chat_id: str,
    settings: Any,
    enable_thinking: bool,
    tools: list[Any] | None = None,
    max_tokens: int | None = None,
    reasoning_as_content: bool = False,
    may_retry: Callable[[], Awaitable[bool]] | None = None,
) -> tuple[str, str | None, list[Any] | None, bool, dict[str, Any] | None]:
    """One streamed chat call under the repetition guard, with its retry policy.

    The one entry the product's chat loop and the benchmark's chat stage share
    (both ran the same models into the same loops). A loop in the model's
    reasoning is asked again once with thinking off: the loops live in the
    thinking. That is a thinking-phase loop before any answer text, and since
    2026-10-06 also a content-phase loop whose content is reasoning (it opens
    with ``<think>``, or ``reasoning_as_content`` says the model streams its
    thinking as content and none came on the thinking channel): models whose
    reasoning lands in the content got ``finish_reason: "loop"`` and no retry
    (audit H10). A loop in the answer text keeps the text before it; a second
    loop on the retry is kept as it stands.

    The done chunk of a stopped stream carries ``finish_reason: "loop"``,
    ``loop_phase``, ``loop_reason`` and ``thinking_chars`` (the reasoning
    streamed before the trip, so a trip can be audited). After a retry it
    carries ``loop_retried`` and ``thinking_retried`` (the answer was produced
    with thinking off) and the first attempt's loop as ``first_loop``
    (``phase``, ``reason``, ``thinking_chars``). ``max_tokens`` caps the
    output of both calls (the provider's ``num_predict``); None leaves the
    provider's own cap. ``may_retry`` is asked before the second call (the
    chat loop's spending limit); on False the first result stands.
    """
    extra: dict[str, Any] = {} if max_tokens is None else {"max_tokens": max_tokens}
    guard = repetition_guard(settings)
    result = await consume_llm_stream(
        _as_stream(
            await provider.chat(
                messages=messages,
                tools=tools,
                stream=True,
                enable_thinking=enable_thinking,
                **extra,
            )
        ),
        sink,
        chat_id,
        guard,
    )
    content, thinking, _, _, done = result
    if done is not None and done.get("finish_reason") == "loop":
        done["thinking_chars"] = _reasoning_chars(content, thinking)
    if _thinking_loop(
        done,
        content,
        thinking,
        enable_thinking=enable_thinking,
        reasoning_as_content=reasoning_as_content,
    ) and (may_retry is None or await may_retry()):
        assert done is not None  # _thinking_loop checked it
        logger.info(
            "chat_stream_loop_retry_without_thinking",
            chat_id=chat_id,
            phase=done.get("loop_phase"),
            reason=done.get("loop_reason"),
        )
        retry = await consume_llm_stream(
            _as_stream(
                await provider.chat(
                    messages=messages, tools=tools, stream=True, enable_thinking=False, **extra
                )
            ),
            sink,
            chat_id,
            repetition_guard(settings),
        )
        retried = dict(retry[4] or {})
        retried["loop_retried"] = True
        retried["thinking_retried"] = True
        retried["first_loop"] = {
            "phase": done.get("loop_phase"),
            "reason": done.get("loop_reason"),
            "thinking_chars": done.get("thinking_chars", 0),
        }
        return retry[0], retry[1], retry[2], retry[3], retried
    return result


def _reasoning_chars(content: str, thinking: str | None) -> int:
    """How much reasoning streamed before a trip: the thinking channel, or a ``<think>`` content block."""
    if thinking:
        return len(thinking)
    return len(content) if reasoning_in_content(content) else 0


# ---------------------------------------------------------------------------
# Loop entry point
# ---------------------------------------------------------------------------


async def run_chat_tool_loop(
    messages_for_llm: list[dict[str, Any]],
    deps: ChatLoopDeps,
) -> ChatLoopResult:
    """Run one full chat turn: first LLM call, tool loop, final-answer recovery.

    Args:
        messages_for_llm: Message list for the turn (mutated in place as tool
            results and guidance are appended).
        deps: Host-process dependencies and transports.

    Returns:
        The turn outcome. ``pending_messages`` holds the buffered tool-result
        rows for the caller to persist on success.

    """
    from chaoscypher_core.utils.decoding import decoding_override, turn_decoding

    llm = deps.settings.llm
    chat = getattr(deps.settings, "chat", None)
    decoding = turn_decoding(
        base_seed=getattr(llm, "seed", None),
        configured_temperature=getattr(llm, "ai_temperature", None),
        regenerate_temperature=float(getattr(chat, "regenerate_temperature", 0.0) or 0.0),
        attempt=deps.decoding_attempt,
    )
    if deps.spend_record is not None:
        # Every call of the turn goes through this provider, so each one is on the
        # day's total before the guard reads it for the next.
        deps = replace(deps, provider=MeteredProvider(deps.provider, deps.spend_record))
    with decoding_override(decoding):
        result = await _run_turn(messages_for_llm, deps)
    result.decoding = decoding.record()
    return result


async def _run_turn(messages_for_llm: list[dict[str, Any]], deps: ChatLoopDeps) -> ChatLoopResult:
    """The body of :func:`run_chat_tool_loop`, run under the turn's seed."""
    from chaoscypher_core.streaming.chat.messages import (
        cut_in_a_tool_call,
        detect_truncation_warnings,
        why_nothing_was_written,
    )

    result = ChatLoopResult()
    asked_again = False

    # Enforce the daily spend cap before spending tokens on this turn.
    # Exceptions (permanent caps) propagate to the caller.
    if deps.spend_guard is not None:
        await deps.spend_guard()

    # A step boundary BEFORE any spend. ``POST /chats/{id}/cancel`` is accepted
    # as soon as the chat row reads ``processing``, which every send path sets
    # before it enqueues the task — so the whole queue wait is a window in which
    # a Stop is accepted, and until this check existed the first thing the turn
    # did with it was spend a full provider stream. It also covers the tool-less
    # turn, which reaches no other boundary: the other two
    # ``_cancel_requested_mid_loop`` checks sit inside the tool loop, one per
    # iteration in each of its two drivers.
    if await _cancel_requested_mid_loop(deps, 0, result.warnings):
        result.cancelled = True
        return result

    logger.info("chat_completion_llm_call_initiated", chat_id=deps.chat_id)

    content, thinking, tool_calls, stream_error, done_chunk = await guarded_chat(
        deps.provider,
        messages_for_llm,
        sink=deps.sink,
        chat_id=deps.chat_id,
        settings=deps.settings,
        enable_thinking=deps.settings.llm.thinking_for_chat,
        tools=deps.tools,
        may_retry=partial(_may_spend, deps, 0, result.warnings),
    )

    if (
        not stream_error
        and not tool_calls
        and _no_answer(content)
        and _worth_asking_again(done_chunk, deps)
    ):
        if await _cancel_requested_mid_loop(deps, 0, result.warnings):
            result.thinking = thinking
            result.cancelled = True
            return result
        if await _may_spend(deps, 0, result.warnings):
            asked_again = True
            first_thinking = thinking
            logger.info(
                "chat_completion_empty_answer_retry",
                chat_id=deps.chat_id,
                finish_reason=(done_chunk or {}).get("finish_reason"),
            )
            content, thinking, tool_calls, stream_error, done_chunk = await guarded_chat(
                deps.provider,
                messages_for_llm,
                sink=deps.sink,
                chat_id=deps.chat_id,
                settings=deps.settings,
                enable_thinking=False,
                tools=deps.tools,
            )
            thinking = thinking or first_thinking

    if stream_error:
        result.error_occurred = True
        result.error_stage = "initial_stream"
        return result

    # Detect silent truncation on the first call (output cut off by the token
    # budget, or prompt tokens pinned at the context window because the
    # provider dropped the head of the prompt) and tell the user.
    truncated = detect_truncation_warnings(done_chunk or {}, deps.settings, deps.chat_id)
    result.warnings.extend(truncated)
    for warning in truncated:
        await deps.sink.emit("warning", dict(warning))

    result.content = content
    result.thinking = thinking

    ending = _Ending(reason=why_nothing_was_written(done_chunk))
    calls_cut = cut_in_a_tool_call(done_chunk)
    asked_again = asked_again or bool((done_chunk or {}).get("loop_retried"))
    if calls_cut and asked_again:
        result.content = ""  # cut on the second ask too: ``_say_why_there_is_no_answer``
    elif tool_calls:
        (
            result.content,
            result.thinking,
            result.total_tool_calls,
            tool_loop_error,
            result.cancelled,
        ) = await _handle_tool_loop(
            tool_calls=tool_calls,
            content=content,
            thinking=thinking,
            messages_for_llm=messages_for_llm,
            deps=deps,
            pending_messages=result.pending_messages,
            warnings=result.warnings,
            tool_timings=result.tool_timings,
            calls_cut=calls_cut,
            asked_again=asked_again,
            ending=ending,
        )
        if tool_loop_error:
            result.error_occurred = True
            result.error_stage = "tool_loop"

    if not result.error_occurred and not result.cancelled:
        await _say_why_there_is_no_answer(result, deps, ending)
    return result


def _no_answer(content: str | None) -> bool:
    """Whether the text holds nothing for the person: empty, or only the model's reasoning."""
    from chaoscypher_core.streaming.chat.utils import strip_thinking_tags

    text = content or ""
    unclosed = reasoning_in_content(text) and "</think" not in text.lower()
    return unclosed or not strip_thinking_tags(text).strip()


def _worth_asking_again(done: dict[str, Any] | None, deps: ChatLoopDeps) -> bool:
    """Whether a first call that wrote nothing may be asked once more, without thinking.

    Only where that is another call: thinking was on, and the provider can turn
    it off. Not after a loop (:func:`guarded_chat` has asked again already).
    """
    ended = done or {}
    if ended.get("loop_retried") or ended.get("finish_reason") == "loop":
        return False
    return (
        bool(deps.settings.llm.thinking_for_chat)
        and getattr(deps.provider, "can_turn_thinking_off", False) is True
    )


async def _say_why_there_is_no_answer(
    result: ChatLoopResult, deps: ChatLoopDeps, ending: _Ending
) -> None:
    """Give a turn that ended without an answer a line that says why, and what to do.

    The spending limit stopped it, or the model wrote nothing. Without the line
    the person reads only "no response" or a general apology. Text the model
    wrote beside a tool call stays, with the line under it: it may be all there
    is, and it is not the answer after the tools.
    """
    from chaoscypher_core.streaming.chat.messages import (
        LIMIT_ANSWER_START,
        NO_ANSWER_START,
        TOOL_CALL_CUT,
        UNCHECKED_ANSWER_START,
        UNFINISHED_ANSWER_START,
    )

    if not _no_answer(result.content):
        return
    stopped = {w["kind"]: w["message"] for w in result.warnings}
    steps = len(result.tool_timings)
    ran = f"{steps} tool step{'' if steps == 1 else 's'} ran" if steps else "No tool step ran"
    room = (
        "Increase the model's context window or output token limit in Settings, start a new "
        "chat, or ask a narrower question."
    )
    why, advice = {
        TOOL_CALL_CUT: (
            ": it ran out of room while writing a tool call, so that call did not run",
            room,
        ),
        "output_truncated": (": it ran out of room first", room),
        UNREADABLE_TOOL_CALL: (
            ": it started a tool call that could not be read, most often because it ran out of room",
            room,
        ),
    }.get(
        ending.reason or "",
        ("", "Ask in other words, or choose another chat model in Settings."),
    )
    if "spend_cap" in stopped:
        line = (
            f"{LIMIT_ANSWER_START}. {ran}. To go on, raise `llm.max_tokens_per_day` in the "
            "settings, or wait for the next UTC day."
        )
    elif "spend_unchecked" in stopped:
        line = f"{UNCHECKED_ANSWER_START}. {ran}. {stopped['spend_unchecked']}"
    elif not ending.text:
        line = f"{NO_ANSWER_START}{why}. {ran}. {advice}"
    else:
        line = f"{UNFINISHED_ANSWER_START}{why}. {ran}. {advice}"
    if ending.text:
        line = f"\n\n{line}"
    result.content = f"{ending.text}{line}"
    await deps.sink.emit("content", {"delta": line, "accumulated": result.content})


async def _handle_tool_loop(
    tool_calls: list[Any],
    content: str,
    thinking: str | None,
    messages_for_llm: list[Any],
    deps: ChatLoopDeps,
    pending_messages: list[dict[str, Any]],
    warnings: list[dict[str, str]],
    tool_timings: list[dict[str, Any]] | None = None,
    calls_cut: bool = False,
    asked_again: bool = False,
    ending: _Ending | None = None,
) -> tuple[str, str | None, int, bool, bool]:
    """Execute the iterative tool-calling loop.

    Runs up to ``MAX_TOOL_ITERATIONS`` rounds of tool execution followed by
    follow-up LLM calls. Each round emits tool events, executes tools, and
    checks whether the LLM wants to call more tools.

    Args:
        tool_calls: Initial tool calls from the first LLM response.
        content: Accumulated content from the first LLM response.
        thinking: Thinking content from the first LLM response.
        messages_for_llm: Mutable message history.
        deps: Loop dependencies.
        pending_messages: Run-level buffer; tool-result messages are appended
            here (not persisted) and flushed on success by the caller.
        warnings: Run-level truncation-warning collector (mutated in place;
            one entry per kind per turn). Each newly collected warning is
            also emitted as a ``warning`` event.
        tool_timings: Optional collector for per-tool durations
            (name/duration_ms/tool_call_id), surfaced via llm_debug.
        calls_cut: Whether the first answer ended at its output limit: its calls
            are refused, and the model is asked once to send them again.
        asked_again: Whether the turn has already asked again for a missing
            answer; then cut calls end the loop.
        ending: Told why the last answer held nothing and what stood beside the
            tool calls, for the line a turn without an answer gets.

    Returns:
        Tuple of (final_content, final_thinking, total_tool_calls,
        error_occurred, cancelled).

    """
    from chaoscypher_core.streaming.chat.messages import (
        cut_in_a_tool_call,
        enforce_tool_loop_budget,
        why_nothing_was_written,
    )
    from chaoscypher_core.streaming.chat.tools import (
        _extract_tool_defaults,
    )

    chat_id = deps.chat_id
    ending = ending or _Ending()
    state = _ToolLoopState(
        content=content,
        thinking=thinking,
        all_thinking_parts=[thinking] if thinking else [],
    )
    current_tool_calls: list[Any] | None = tool_calls
    error_occurred = False
    spend_capped = False
    cancelled = False
    tool_defaults = _extract_tool_defaults(deps.tools) if deps.tools else None
    executed_signatures: dict[str, int] = {}
    # Live settings, not import-frozen constants — the Settings-page knobs
    # actually bind (2026-06-10 audit: they were fake before this).
    max_iterations, max_total_calls = _tool_limits(deps.settings)

    while current_tool_calls and state.iteration < max_iterations + state.calls_were_cut:
        state.iteration += 1
        if calls_cut:
            state.start_refused_round()
        batch_size = len(current_tool_calls)
        state.total_tool_calls += batch_size

        logger.info(
            "chat_completion_tool_iteration",
            chat_id=chat_id,
            iteration=state.iteration,
            tool_count=batch_size,
            total_tool_calls=state.total_tool_calls,
        )
        # Live phase marker for the UI (the frontend segments multi-phase
        # content on these).
        await deps.sink.emit(
            "iteration_progress",
            {
                "iteration": state.iteration,
                "max_iterations": max_iterations,
                "tool_count": batch_size,
            },
        )

        # Check total tool call limit
        if state.total_tool_calls > max_total_calls:
            logger.warning(
                "chat_completion_tool_limit_reached",
                chat_id=chat_id,
                total=state.total_tool_calls,
                limit=max_total_calls,
            )
            await deps.sink.emit(
                "warning",
                {"message": "Tool call limit reached", "limit": max_total_calls},
            )
            break

        # One usable id per call, before anything names the call by it: the
        # events, the history, the approval question and the stored result.
        current_tool_calls = _with_unique_call_ids(current_tool_calls, messages_for_llm)

        if await _run_round(
            current_tool_calls,
            state=state,
            executed_signatures=executed_signatures,
            tool_defaults=tool_defaults,
            messages_for_llm=messages_for_llm,
            pending_messages=pending_messages,
            tool_timings=tool_timings,
            warnings=warnings,
            deps=deps,
            calls_cut=calls_cut,
        ):
            cancelled = True
            break

        # Keep the grown prompt inside the context window before the next LLM
        # call — otherwise Ollama silently drops the HEAD of the prompt
        # (system prompt + question first) and the answer degrades to a
        # confident fragment. Compacts older tool results in place.
        enforce_tool_loop_budget(messages_for_llm, deps.settings, chat_id)

        # Re-check the spend cap before every follow-up call — a multi-hop
        # turn can cross the cap mid-loop. Unlike the first-call check
        # (which fails the turn), a mid-loop cap ends the loop gracefully. What
        # the model wrote before its tool call is not an answer, so it goes and
        # ``_run_turn`` says what happened instead.
        if await _spend_capped_mid_loop(deps, state.iteration, warnings):
            spend_capped = True
            state.content = ""
            break

        # Step boundary: a user cancel lands here before the next LLM call.
        if await _cancel_requested_mid_loop(deps, state.iteration, warnings):
            cancelled = True
            break

        # Follow-up LLM call to check for more tools or final response. After cut
        # calls it goes without thinking, which leaves the most room for them.
        asked_again = asked_again or calls_cut
        (
            followup_content,
            followup_thinking,
            next_tool_calls,
            followup_error,
            followup_done,
        ) = await consume_llm_stream(
            await deps.provider.chat(
                messages=messages_for_llm,
                tools=deps.tools,
                stream=True,
                enable_thinking=deps.settings.llm.thinking_for_tools and not calls_cut,
            ),
            deps.sink,
            chat_id,
        )

        # If follow-up errored, stop the tool loop (error event already emitted)
        if followup_error:
            error_occurred = True
            break

        # Surface truncation warnings detected on the follow-up call. One
        # event per kind per turn — a multi-round overflow would otherwise
        # repeat the same warning every iteration.
        await _collect_followup_warnings(followup_done, deps, state.iteration, warnings)

        ending.reason = why_nothing_was_written(followup_done)
        ending.keep(state.content)
        calls_cut = cut_in_a_tool_call(followup_done)
        if calls_cut and asked_again:
            # Cut again: once is enough.
            state.content = ""
            current_tool_calls = None
            break

        _apply_followup_state(
            state, followup_content, followup_thinking, calls_more_tools=bool(next_tool_calls)
        )

        current_tool_calls = next_tool_calls or await _calls_it_only_described(
            followup_content, state, messages_for_llm, warnings, deps
        )

    if current_tool_calls and not cancelled:
        # The rounds or calls ran out with calls outstanding: what the model
        # wrote beside them is not the answer after them.
        ending.keep("" if calls_cut else state.content)
        state.content = ""

    # Refused calls leave no result to force an answer from.
    nothing_ran = tool_timings is not None and not tool_timings
    if nothing_ran:
        state.content, ending.text = _text_without_results(state), ""

    # Final-content recovery makes one more LLM call — skipped after a
    # mid-loop spend cap (the cap is the reason the loop stopped) and after a
    # cancel (the user said stop; no further LLM spend).
    if not error_occurred and not spend_capped and not cancelled and not nothing_ran:
        state.content = await _resolve_final_content(
            content=state.content,
            messages_for_llm=messages_for_llm,
            deps=deps,
            may_call=partial(_may_spend, deps, state.iteration, warnings),
            ending=ending,
        )

    # Join all thinking parts for multi-step display
    return (
        state.content,
        "\n\n---\n\n".join(state.all_thinking_parts) or None,
        state.total_tool_calls,
        error_occurred,
        cancelled,
    )


def _text_without_results(state: _ToolLoopState) -> str:
    """The last text of a turn whose every call was refused; empty when it is no answer.

    Call syntax is none, nor is "let me ..." after a cut call. After a call the
    user denied, "I'll need your approval" is one.
    """
    from chaoscypher_core.streaming.chat.tools import (
        contains_leaked_tool_call,
        is_intent_fragment,
    )

    described = state.calls_were_cut and is_intent_fragment(state.content)
    return "" if described or contains_leaked_tool_call(state.content) else state.content


async def _calls_it_only_described(
    followup_content: str,
    state: _ToolLoopState,
    messages_for_llm: list[Any],
    warnings: list[dict[str, str]],
    deps: ChatLoopDeps,
) -> list[Any] | None:
    """The tool calls the model makes when it is asked for the one it described.

    The LLM sometimes *describes* the next tool call ("Let me now analyze the
    graph structure...") instead of emitting one, which would otherwise
    finalize the fragment as the answer.
    """
    from chaoscypher_core.streaming.chat.tools import _retry_unfulfilled_intent

    calls = await _retry_unfulfilled_intent(
        followup_content=followup_content,
        iteration=state.iteration,
        messages_for_llm=messages_for_llm,
        chat_provider=deps.provider,
        available_tools=deps.tools,
        chat_id=deps.chat_id,
        settings=deps.settings,
        may_call=partial(_may_spend, deps, state.iteration, warnings),
    )
    if calls:
        logger.info(
            "chat_completion_unfulfilled_intent_retry",
            chat_id=deps.chat_id,
            iteration=state.iteration,
            retry_tool_count=len(calls),
        )
    return calls


async def _run_round(
    tool_calls: list[Any],
    *,
    state: _ToolLoopState,
    executed_signatures: dict[str, int],
    tool_defaults: Any,
    messages_for_llm: list[Any],
    pending_messages: list[dict[str, Any]],
    tool_timings: list[dict[str, Any]] | None,
    warnings: list[dict[str, str]],
    deps: ChatLoopDeps,
    calls_cut: bool,
) -> bool:
    """Run the calls of one answer, the repeated ones left out; True when a cancel landed mid-batch.

    The parameters are :func:`_run_tool_batch`'s, with the loop's ``state`` for
    the round's number and the text beside the calls.
    """
    from chaoscypher_core.streaming.chat.tools import _filter_duplicate_tool_calls
    from chaoscypher_core.streaming.chat.utils import strip_thinking_tags

    # Skip calls already executed with identical arguments — local models
    # spin on the same search ("search_nodes Natasha" x4 in the live
    # repro), burning the iteration budget before ever answering.
    filtered_calls, duplicate_calls = _filter_duplicate_tool_calls(
        tool_calls,
        executed_signatures,
        deps.chat_id,
        state.iteration,
        tool_defaults=tool_defaults,
    )
    if duplicate_calls:
        await deps.sink.emit(
            "cached_tool_calls",
            {"tool_calls": duplicate_calls, "iteration": state.iteration},
        )

    if filtered_calls:
        await deps.sink.emit(
            "tool_calls",
            {"tool_calls": filtered_calls, "iteration": state.iteration},
        )

        # Add assistant message with the executed tool calls to LLM context
        clean_content = strip_thinking_tags(state.content)
        messages_for_llm.append(
            {
                "role": "assistant",
                "content": clean_content,
                "tool_calls": filtered_calls,
            }
        )

        # Execute each tool in the batch, gating behind user approval
        # when the configured policy demands it. Denied calls still get
        # their signature tracked so the model cannot loop on them.
        if await _run_tool_batch(
            filtered_calls=filtered_calls,
            iteration=state.iteration,
            executed_signatures=executed_signatures,
            tool_defaults=tool_defaults,
            messages_for_llm=messages_for_llm,
            pending_messages=pending_messages,
            tool_timings=tool_timings,
            warnings=warnings,
            deps=deps,
            calls_cut=calls_cut,
        ):
            return True
    else:
        # Every call this round was a repeat — inject corrective guidance
        # (with the node IDs already found) instead of re-executing, and
        # let the follow-up call pick a different approach.
        _inject_duplicate_guidance(messages_for_llm, duplicate_calls, deps.chat_id, state.iteration)
    return False


def _inject_duplicate_guidance(
    messages_for_llm: list[Any],
    duplicate_calls: list[Any],
    chat_id: str,
    iteration: int,
) -> None:
    """Append corrective guidance after an all-duplicates tool round.

    Args:
        messages_for_llm: Mutable message history.
        duplicate_calls: The filtered-out duplicate tool calls.
        chat_id: Chat ID for logging.
        iteration: Current iteration for logging.

    """
    from chaoscypher_core.streaming.chat.tools import _generate_duplicate_guidance

    dup_names = [d.get("function", {}).get("name", "unknown") for d in duplicate_calls]
    logger.warning(
        "chat_completion_all_tools_duplicate",
        chat_id=chat_id,
        iteration=iteration,
        duplicate_names=dup_names,
    )
    messages_for_llm.append(
        {
            "role": "user",
            "content": _generate_duplicate_guidance(messages_for_llm, dup_names),
        }
    )


def _tool_limits(settings: Any) -> tuple[int, int]:
    """Resolve (max_tool_iterations, max_total_tool_calls) from live settings.

    Unreadable/mocked settings fail OPEN to the schema defaults so partially
    mocked tests and degraded hosts keep today's behavior; the point of the
    live read is that the Settings-page knobs actually bind in production.

    Args:
        settings: Application settings (or a test double).

    Returns:
        Tuple of (max_tool_iterations, max_total_tool_calls).

    """
    from chaoscypher_core.services.chat.engine.constants import (
        MAX_TOOL_ITERATIONS,
        MAX_TOTAL_TOOL_CALLS,
    )

    chat = getattr(settings, "chat", None)
    iterations = getattr(chat, "max_tool_iterations", None)
    total = getattr(chat, "max_total_tool_calls", None)
    return (
        iterations if isinstance(iterations, int) and iterations > 0 else MAX_TOOL_ITERATIONS,
        total if isinstance(total, int) and total > 0 else MAX_TOTAL_TOOL_CALLS,
    )


def _apply_followup_state(
    state: _ToolLoopState,
    followup_content: str,
    followup_thinking: str | None,
    *,
    calls_more_tools: bool,
) -> None:
    """Fold a follow-up call's content/thinking into the loop state.

    Args:
        state: Mutable loop state.
        followup_content: Content from the follow-up call.
        followup_thinking: Thinking from the follow-up call, if any.
        calls_more_tools: Whether it calls more tools. When it does not, an empty
            content replaces the previous round's: what the model wrote before
            its tool call is not the answer after it.

    """
    if followup_content or not calls_more_tools:
        state.content = followup_content
    if followup_thinking:
        state.all_thinking_parts.append(followup_thinking)


def _with_unique_call_ids(tool_calls: list[Any], messages_for_llm: list[Any]) -> list[Any]:
    """Give every call an id that no other call in this conversation has.

    A model server may send no id, or number its calls from ``call_0`` in every
    reply. The user's decision is matched to a call by this id, so a call without
    one could not be asked about, and an answer meant for one call could be taken
    for another with the same id. A usable id is kept as it came.

    Args:
        tool_calls: The calls of one reply (not mutated).
        messages_for_llm: The history, whose calls and results have used their ids.

    Returns:
        A copy of each call, under its id.

    """
    used: set[Any] = set()
    for message in messages_for_llm:
        used.add(message.get("tool_call_id"))
        used.update(call.get("id") for call in message.get("tool_calls") or [])
    named: list[Any] = []
    for call in tool_calls:
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id.strip() or call_id in used:
            call_id = generate_tool_call_id()
        used.add(call_id)
        named.append({**call, "id": call_id})
    return named


async def _run_tool_batch(
    filtered_calls: list[Any],
    iteration: int,
    executed_signatures: dict[str, int],
    tool_defaults: Any,
    messages_for_llm: list[Any],
    pending_messages: list[dict[str, Any]],
    tool_timings: list[dict[str, Any]] | None,
    warnings: list[dict[str, str]],
    deps: ChatLoopDeps,
    calls_cut: bool = False,
) -> bool:
    """Execute one approved tool batch; True when a cancel landed mid-batch.

    Each tool is gated behind the approval policy and preceded by a cancel
    check — a multi-tool batch stops at the next tool boundary, keeping the
    results already gathered (they stay in ``pending_messages`` for the
    caller to persist).

    Args:
        filtered_calls: Tool calls left after duplicate filtering.
        iteration: Current loop iteration (for events/logging).
        executed_signatures: Signature tracker (mutated; denied calls are
            tracked too so the model cannot loop on them).
        tool_defaults: Schema-derived default arguments for signatures.
        messages_for_llm: Mutable message history.
        pending_messages: Run-level persistence buffer.
        tool_timings: Optional per-tool duration collector.
        warnings: Run-level warning collector (cancel appends here).
        deps: Loop dependencies.
        calls_cut: Whether the answer that made these calls ended at its output
            limit; then every one is refused, unasked.

    Returns:
        True when the batch was interrupted by a user cancel.

    """
    from chaoscypher_core.streaming.chat.tools import _track_tool_signature
    from chaoscypher_core.streaming.chat.utils import parse_tool_arguments

    approval_mode, mutating_tools = _approval_policy(deps.settings)
    for tool_call in filtered_calls:
        # Step boundary: a user cancel lands between tool executions.
        if await _cancel_requested_mid_loop(deps, iteration, warnings):
            return True
        if calls_cut:
            # Before the signature is kept: the same call sent whole must run.
            await _refuse_tool_call(
                tool_call=tool_call,
                decision="cut_off",
                content=_CUT_CALL_MESSAGE,
                iteration=iteration,
                messages_for_llm=messages_for_llm,
                pending_messages=pending_messages,
                deps=deps,
            )
            continue
        _track_tool_signature(tool_call, executed_signatures, tool_defaults)
        function = tool_call.get("function", {})
        name = (function.get("name") or "").strip()
        written = function.get("arguments")
        arguments = parse_tool_arguments(written, name, deps.chat_id)
        if arguments is None or not name:
            # Nobody can say yes to a call nobody can read, and running it
            # without its arguments is another call than the model made.
            await _refuse_tool_call(
                tool_call=tool_call,
                decision="invalid_arguments",
                content=_unreadable_call_message(written, named=bool(name)),
                iteration=iteration,
                messages_for_llm=messages_for_llm,
                pending_messages=pending_messages,
                deps=deps,
            )
            continue
        if approval_mode != "never-ask" and not await _approve_tool_call(
            tool_call=tool_call,
            arguments=arguments,
            approval_mode=approval_mode,
            mutating_tools=mutating_tools,
            iteration=iteration,
            messages_for_llm=messages_for_llm,
            pending_messages=pending_messages,
            deps=deps,
        ):
            continue
        await _execute_tool(
            tool_call=tool_call,
            arguments=arguments,
            deps=deps,
            messages_for_llm=messages_for_llm,
            iteration=iteration,
            pending_messages=pending_messages,
            tool_timings=tool_timings,
        )
    return False


async def _cancel_requested_mid_loop(
    deps: ChatLoopDeps,
    iteration: int,
    warnings: list[dict[str, str]],
) -> bool:
    """Check the cancel flag at a step boundary; True stops the loop.

    Emits and collects (once per turn) a ``cancelled`` warning so the user
    sees why the answer stops where it does, both live and after a reload.
    Check errors fail OPEN — a broken transport never kills a running turn.

    Args:
        deps: Loop dependencies (``cancel_check`` may be None).
        iteration: Current iteration for logging.
        warnings: Run-level warning collector (mutated in place).

    Returns:
        True when the user requested cancellation.

    """
    if deps.cancel_check is None:
        return False
    try:
        cancelled = bool(await deps.cancel_check())
    except Exception:
        logger.warning(
            "chat_completion_cancel_check_failed",
            chat_id=deps.chat_id,
            iteration=iteration,
        )
        return False
    if not cancelled:
        return False
    logger.info("chat_completion_cancelled", chat_id=deps.chat_id, iteration=iteration)
    cancel_warning = {
        "kind": "cancelled",
        "message": ("Answer stopped at your request — showing what was gathered so far."),
    }
    if all(existing["kind"] != "cancelled" for existing in warnings):
        warnings.append(cancel_warning)
        await deps.sink.emit("warning", dict(cancel_warning))
    return True


async def _spend_capped_mid_loop(
    deps: ChatLoopDeps,
    iteration: int,
    warnings: list[dict[str, str]],
) -> bool:
    """Run the spend guard between iterations; True when the cap was hit.

    It appends (once) and emits a warning so the user knows why the answer
    stopped where it did: ``spend_cap``, or ``spend_unchecked`` when a limit is
    set and the day's total cannot be read (hosts check nothing without one).

    Args:
        deps: Loop dependencies (guard may be None).
        iteration: Current iteration for logging.
        warnings: Run-level warning collector (mutated in place).

    Returns:
        True when the loop should stop spending.

    """
    if deps.spend_guard is None:
        return False
    try:
        await deps.spend_guard()
    except LLMSpendCapExceededError:
        logger.warning(
            "chat_completion_spend_cap_mid_loop",
            chat_id=deps.chat_id,
            iteration=iteration,
        )
        stop = {
            "kind": "spend_cap",
            "message": (
                "The daily token limit was reached, so the model was not called again "
                "for this answer."
            ),
        }
    except Exception as exc:
        logger.warning(
            "chat_completion_spend_check_failed",
            chat_id=deps.chat_id,
            iteration=iteration,
            exc_info=True,
        )
        reason = exc.reason if isinstance(exc, LLMSpendCheckError) else type(exc).__name__
        stop = {
            "kind": "spend_unchecked",
            "message": (
                f"The day's total cannot be read ({reason}), so the model was not called "
                "again for this answer. Please try again in a moment."
            ),
        }
    else:
        return False
    if all(existing["kind"] != stop["kind"] for existing in warnings):
        warnings.append(stop)
        await deps.sink.emit("warning", dict(stop))
    return True


async def _may_spend(deps: ChatLoopDeps, iteration: int, warnings: list[dict[str, str]]) -> bool:
    """Whether the turn may make one more optional call (a retry, a forced answer)."""
    return not await _spend_capped_mid_loop(deps, iteration, warnings)


async def _collect_followup_warnings(
    followup_done: dict[str, Any] | None,
    deps: ChatLoopDeps,
    iteration: int,
    warnings: list[dict[str, str]],
) -> None:
    """Collect + emit truncation warnings from a follow-up done chunk.

    Deduped by kind across the turn (mutates ``warnings`` in place).

    Args:
        followup_done: The follow-up call's raw done chunk (may be None).
        deps: Loop dependencies.
        iteration: Current iteration (included in the emitted payload).
        warnings: Run-level warning collector.

    """
    from chaoscypher_core.streaming.chat.messages import detect_truncation_warnings

    for warning in detect_truncation_warnings(followup_done or {}, deps.settings, deps.chat_id):
        if all(existing["kind"] != warning["kind"] for existing in warnings):
            warnings.append(warning)
            await deps.sink.emit("warning", {**warning, "iteration": iteration})


def _approval_policy(settings: Any) -> tuple[str, frozenset[str]]:
    """Resolve the tool-approval mode from settings.

    Unreadable settings (partially-mocked objects in tests, missing
    attributes) fail OPEN to ``never-ask`` — approval is a UX confirmation
    layer, and the system prompt's untrusted-data rules are the security
    backstop regardless of mode.

    Args:
        settings: Application settings (or a test double).

    Returns:
        Tuple of (mode, mutating-tool names).

    """
    mode = getattr(getattr(settings, "chat", None), "tool_approval", "never-ask")
    if mode not in ("always-ask", "ask-on-write"):
        return "never-ask", frozenset()
    raw = getattr(settings.chat, "mutating_tools", [])
    mutating = frozenset(raw) if isinstance(raw, (list, tuple, set, frozenset)) else frozenset()
    return mode, mutating


# What the model reads back of arguments it wrote badly: enough to see the fault,
# not the whole of an answer that ran to its token limit.
_QUOTED_ARGUMENTS_CHARS = 1000


_CUT_CALL_MESSAGE = json.dumps(
    {
        "error": "The tool was not run: your answer reached its output limit while you wrote the "
        "call, so its arguments may be incomplete. Send the whole call again, as short as you can."
    }
)


def _unreadable_call_message(arguments: Any, *, named: bool) -> str:
    """The tool message for a call without a tool's name, or whose arguments are no JSON object.

    The quote is fenced as outside text: a document can steer what the model
    writes there, and the quote comes back to it as a tool's message.
    """
    written = arguments if isinstance(arguments, str) else json.dumps(arguments, default=str)
    quoted = fence_untrusted(CONTROL_CHAR_PATTERN.sub("", written[:_QUOTED_ARGUMENTS_CHARS]))
    if len(written) > _QUOTED_ARGUMENTS_CHARS:
        quoted += f"... [cut here, {len(written)} characters in all]"
    error = (
        "The tool was not run: its arguments are not a JSON object. "
        "Call it again and send valid JSON."
        if named
        else "Nothing was run: the call names no tool. Call it again with the tool's name."
    )
    return json.dumps({"error": error, "arguments": quoted}, ensure_ascii=False)


async def _refuse_tool_call(
    tool_call: dict[str, Any],
    decision: str,
    content: str,
    iteration: int,
    messages_for_llm: list[Any],
    pending_messages: list[dict[str, Any]],
    deps: ChatLoopDeps,
    approval_id: str | None = None,
) -> None:
    """Answer a call that does not run: the history, the stored rows and ``tool_rejected``.

    Args:
        tool_call: The refused call.
        decision: Why: 'reject', 'timeout', 'invalid_arguments' or 'cut_off'.
        content: What the model is told.
        iteration: Current tool-loop iteration.
        messages_for_llm: Mutable message history.
        pending_messages: Run-level persistence buffer.
        deps: Loop dependencies.
        approval_id: The question that was asked, None when none was.

    """
    tool_name = tool_call.get("function", {}).get("name") or ""
    tool_call_id = tool_call.get("id")
    messages_for_llm.append(
        {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": tool_name,
            "content": content,
        }
    )
    pending_messages.append(
        deps.chat_service.build_message(
            deps.chat_id,
            "tool",
            content,
            {"tool_call_id": tool_call_id, "name": tool_name},
        )
    )
    await deps.sink.emit(
        "tool_rejected",
        {
            "approval_id": approval_id,
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "decision": decision,
        },
    )
    logger.info(
        "chat_completion_tool_denied",
        chat_id=deps.chat_id,
        tool_name=tool_name,
        tool_call_id=tool_call_id,
        decision=decision,
        iteration=iteration,
    )


async def _approve_tool_call(
    tool_call: dict[str, Any],
    arguments: dict[str, Any],
    approval_mode: str,
    mutating_tools: frozenset[str],
    iteration: int,
    messages_for_llm: list[Any],
    pending_messages: list[dict[str, Any]],
    deps: ChatLoopDeps,
) -> bool:
    """Gate one tool call behind the user's approval decision.

    Fail-closed: a gated call that carries no id cannot be matched to an answer,
    so it is refused without asking (the loop gives every call an id before this).

    Emits ``tool_approval_required``, asks the broker, and waits for the
    decision. On denial (reject or timeout) a tool-response message is
    synthesized into the LLM history and the persistence buffer so the
    model knows the call was denied and the record survives reloads, and a
    ``tool_rejected`` event is emitted.

    Args:
        tool_call: The tool call under consideration.
        arguments: Its parsed arguments, which the question shows.
        approval_mode: 'always-ask' or 'ask-on-write'.
        mutating_tools: Tool names gated by 'ask-on-write'.
        iteration: Current tool-loop iteration.
        messages_for_llm: Mutable message history.
        pending_messages: Run-level persistence buffer.
        deps: Loop dependencies.

    Returns:
        True when the tool may execute; False when it was denied.

    """
    tool_name = tool_call.get("function", {}).get("name", "")
    tool_call_id = tool_call.get("id")

    needs_approval = approval_mode == "always-ask" or tool_name in mutating_tools
    if not needs_approval:
        return True

    approval_id = generate_tool_call_id()

    deny = partial(
        _refuse_tool_call,
        tool_call=tool_call,
        iteration=iteration,
        messages_for_llm=messages_for_llm,
        pending_messages=pending_messages,
        deps=deps,
        approval_id=approval_id,
    )

    if not tool_call_id:
        await deny(
            decision="reject",
            content="This tool call needs the user's approval and carried no id to ask about, "
            "so it was not run.",
        )
        return False

    await deps.sink.emit(
        "tool_approval_required",
        {
            "approval_id": approval_id,
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "arguments": arguments,
            "iteration": iteration,
        },
    )
    await deps.approval.request(deps.chat_id, approval_id, tool_name, arguments, iteration)

    timeout = getattr(getattr(deps.settings, "chat", None), "tool_approval_timeout_seconds", 120)
    if not isinstance(timeout, (int, float)):
        timeout = 120
    decision = await deps.approval.wait(deps.chat_id, approval_id, float(timeout))

    if decision == "approve":
        return True

    # Synthesize a tool-response message and skip execution so the LLM
    # knows the call was denied and can continue the conversation.
    await deny(decision=decision, content=f"User {decision}ed this tool call. Do not retry.")
    return False


async def _resolve_final_content(
    content: str,
    messages_for_llm: list[Any],
    deps: ChatLoopDeps,
    may_call: Callable[[], Awaitable[bool]] | None = None,
    ending: _Ending | None = None,
) -> str:
    """Turn a non-answer loop ending into usable final content.

    The loop can end (no more tool calls, or iterations exhausted) while the
    latest content is still not an answer: a "let me ..." narration (live
    failures d319be80/22e8683a), tool-call syntax leaked as text (live
    failure cb4c1618 — the model spoke the wrong tool-call dialect), or
    empty content with tool results available. Forces one no-tools call to
    turn the gathered tool results into an actual answer. On failure: a
    narration fragment is kept, but raw tool-call syntax is never shown —
    it is blanked, and ``_run_turn`` says there is no answer.

    Args:
        content: Final content as the loop left it.
        messages_for_llm: Full message history including all tool results.
        deps: Loop dependencies.
        may_call: Asked before the extra call (the spending limit); on False
            the call is skipped and there is no answer.
        ending: Told why the extra call wrote nothing.

    Returns:
        The resolved final content (empty for unrecoverable leaks and when the
        limit forbade the call).

    """
    from chaoscypher_core.streaming.chat.tools import (
        contains_leaked_tool_call,
        is_intent_fragment,
    )

    is_leak = contains_leaked_tool_call(content)
    # Empty content after a tool loop is recoverable: the gathered tool
    # results are still in the history, so one no-tools call usually
    # produces the answer. Without tool results there is nothing to answer
    # from.
    has_tool_results = any(m.get("role") == "tool" for m in messages_for_llm)
    is_empty = _no_answer(content) and has_tool_results
    if not (is_leak or is_empty or is_intent_fragment(content)):
        return content

    if may_call is not None and not await may_call():
        return ""  # none of the three is an answer: ``_run_turn`` says the limit stopped it
    forced_content = await _force_final_answer(
        messages_for_llm=messages_for_llm,
        deps=deps,
        # an empty answer: the thinking may have used the room for it
        enable_thinking=deps.settings.llm.thinking_for_chat and not is_empty,
        ending=ending or _Ending(),
    )
    if forced_content and not contains_leaked_tool_call(forced_content):
        return forced_content
    if is_leak or is_empty:
        return ""  # ``_run_turn`` says there is no answer
    return content


async def _force_final_answer(
    messages_for_llm: list[Any],
    deps: ChatLoopDeps,
    enable_thinking: bool,
    ending: _Ending,
) -> str:
    """One no-tools LLM call converting gathered tool results into an answer.

    Used when the tool loop ends on an unfulfilled-intent fragment. Content
    deltas stream to the client via the shared consume helper, so the user
    watches the real answer replace the narration.

    Args:
        messages_for_llm: Full message history including all tool results.
        deps: Loop dependencies.
        enable_thinking: Whether the model may think first.
        ending: Told why this call wrote nothing.

    Returns:
        The forced answer content, or "" when the call errors or returns
        nothing (caller keeps the fragment).

    """
    from chaoscypher_core.streaming.chat.messages import why_nothing_was_written

    ending.reason = None
    logger.info("chat_completion_forced_final_answer", chat_id=deps.chat_id)
    forced_messages = [
        *messages_for_llm,
        {
            "role": "user",
            "content": (
                "STOP. Do not describe what you will do next. Based on the "
                "tool results you have already gathered above, provide your "
                "final answer to my original question NOW. If something could "
                "not be found, say so clearly."
            ),
        },
    ]
    try:
        forced_result = await deps.provider.chat(
            messages=forced_messages,
            tools=None,
            stream=True,
            enable_thinking=enable_thinking,
        )
        content, _thinking, _tool_calls, stream_error, done = await consume_llm_stream(
            forced_result, deps.sink, deps.chat_id
        )
        ending.reason = why_nothing_was_written(done)
    except Exception:
        logger.warning("chat_completion_forced_final_answer_failed", chat_id=deps.chat_id)
        return ""
    return "" if stream_error else content


async def _execute_tool(
    tool_call: dict[str, Any],
    arguments: dict[str, Any],
    deps: ChatLoopDeps,
    messages_for_llm: list[Any],
    iteration: int,
    pending_messages: list[dict[str, Any]],
    tool_timings: list[dict[str, Any]] | None = None,
) -> None:
    """Execute a single tool call, emit events, and buffer the result.

    Runs the tool via the executor, emits start/result events, buffers the
    tool result message for end-of-run persistence, and appends it to the
    LLM message history.

    Args:
        tool_call: Tool call dict with ``function.name``.
        arguments: Its parsed arguments.
        deps: Loop dependencies.
        messages_for_llm: Mutable message history.
        iteration: Current tool iteration number.
        pending_messages: Run-level buffer the tool result is appended to;
            flushed on success by the caller so a transient-error retry
            never duplicates it.
        tool_timings: Optional collector for this call's duration
            (name/duration_ms/tool_call_id), surfaced via llm_debug.

    """
    chat_id = deps.chat_id
    tool_name = tool_call.get("function", {}).get("name", "unknown")
    tool_call_id = tool_call.get("id")

    logger.info(
        "chat_completion_tool_executing",
        chat_id=chat_id,
        tool_name=tool_name,
        iteration=iteration,
    )

    await deps.sink.emit(
        "tool_start",
        {"tool": tool_name, "arguments": arguments, "iteration": iteration},
    )

    # Execute tool with timing
    tool_start = time.monotonic()
    # Dispatch only tools the model was actually offered: the executor's
    # registry is far wider than ``deps.tools`` (e.g. ``delete_template``),
    # and the name here is model-controlled (prompt-injectable via retrieved
    # text). ``None`` means no advertised list was supplied — no allowlist.
    advertised = (
        None if deps.tools is None else {t.get("function", {}).get("name") for t in deps.tools}
    )
    if advertised is not None and tool_name not in advertised:
        logger.warning("chat_completion_tool_not_advertised", chat_id=chat_id, tool_name=tool_name)
        result = {"error": f"Unknown tool: {tool_name}"}
    else:
        result = await deps.tool_executor.execute_tool(tool_name, arguments)
    duration_ms = round((time.monotonic() - tool_start) * 1000)

    # default=str: a handler returning a non-JSON-serializable value
    # (datetime, set) must degrade to its string form, not fail the turn.
    result_json = json.dumps(result, default=str)
    logger.info(
        "chat_completion_tool_result",
        chat_id=chat_id,
        tool_name=tool_name,
        result_length=len(result_json),
        iteration=iteration,
        duration_ms=duration_ms,
    )

    await deps.sink.emit(
        "tool_result",
        {
            "tool": tool_name,
            "result": result,
            "iteration": iteration,
            "tool_call_id": tool_call_id,
            "duration_ms": duration_ms,
        },
    )
    if tool_timings is not None:
        tool_timings.append(
            {"name": tool_name, "duration_ms": duration_ms, "tool_call_id": tool_call_id}
        )

    # Buffer the tool result (persisted at end-of-run, not now) so a
    # transient failure later in the loop leaves nothing to duplicate on retry.
    pending_messages.append(
        deps.chat_service.build_message(
            chat_id,
            "tool",
            result_json,
            {"tool_call_id": tool_call_id, "name": tool_name},
        )
    )

    # Append tool result to LLM message history. A handler that rendered its
    # result (graphrag_search's ``context_text``) is read by the model as that
    # text, the same text the benchmark prompts with; the JSON above stays
    # what the UI and the stored message carry.
    rendered = result.get("context_text") if isinstance(result, dict) else None
    messages_for_llm.append(
        {
            "role": "tool",
            "content": rendered if isinstance(rendered, str) and rendered else result_json,
            "tool_call_id": tool_call_id,
            "name": tool_name,
        }
    )


__all__ = [
    "ApprovalBroker",
    "AutoApproveBroker",
    "CancelCheck",
    "ChatEventSink",
    "ChatLoopDeps",
    "ChatLoopResult",
    "LLMDebugInfo",
    "SpendGuard",
    "consume_llm_stream",
    "run_chat_tool_loop",
]
