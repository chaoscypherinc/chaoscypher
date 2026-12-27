# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The daily spending limit counts every model call of a turn, before the next one.

The hosts recorded a turn once, when it had ended: the check between two calls
read a counter the turn itself never moved, a turn that raised recorded
nothing, and the retry calls had neither a check nor a record.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from chaoscypher_core.adapters.llm.providers.anthropic_provider import _classify_anthropic_error
from chaoscypher_core.app_config import Settings
from chaoscypher_core.exceptions import (
    LLMAuthenticationError,
    LLMRateLimitError,
    LLMServiceError,
    LLMSpendCapExceededError,
    LLMSpendCheckError,
)
from chaoscypher_core.models import LLMChatResponse, TokenUsage
from chaoscypher_core.streaming.chat.loop import ChatLoopDeps, run_chat_tool_loop
from chaoscypher_core.streaming.chat.messages import UNCHECKED_ANSWER_START
from chaoscypher_core.streaming.chat.metering import MeteredProvider
from chaoscypher_core.streaming.chat.sinks import CollectingSink
from chaoscypher_core.utils.stream_errors import classify_llm_exception, error_chunk


ANSWER = "The graph holds three people and two places, all from the first source. " * 6
TOOL = {"type": "function", "function": {"name": "search", "parameters": {}}}


def _done(content: str = "", *, total: int | None = None, **extra: Any) -> dict[str, Any]:
    chunk: dict[str, Any] = {"type": "done", "content": content, "tool_calls": None, **extra}
    if total is not None:
        chunk["usage"] = {"prompt_tokens": total - 1, "completion_tokens": 1, "total_tokens": total}
    return chunk


def _calls(n: int) -> list[dict[str, Any]]:
    return [{"id": f"c{n}", "function": {"name": "search", "arguments": f'{{"q": "{n}"}}'}}]


async def _stream(*items: Any) -> Any:
    for item in items:
        if isinstance(item, BaseException):
            raise item
        yield item


class _Ledger:
    """A day's counter with a limit, as the hosts keep it."""

    def __init__(self, cap: int | None = None) -> None:
        self.cap = cap
        self.recorded: list[int] = []

    async def check(self) -> None:
        if self.cap is not None and sum(self.recorded) >= self.cap:
            raise LLMSpendCapExceededError(
                scope="day", cap_tokens=self.cap, consumed_tokens=sum(self.recorded)
            )

    async def record(self, tokens: int) -> None:
        self.recorded.append(tokens)


def _deps(ledger: _Ledger, *streams: Any) -> ChatLoopDeps:
    settings = Settings()
    settings.llm.chat_provider = "ollama"
    settings.llm.thinking_for_chat = True
    service = MagicMock()
    service.build_message.side_effect = lambda _c, role, body, meta: {
        "role": role,
        "content": body,
        "extra_metadata": meta,
    }
    executor = MagicMock()
    executor.execute_tool = AsyncMock(return_value={"hits": ["one"]})
    provider = MagicMock()
    provider.chat = AsyncMock(side_effect=list(streams))
    return ChatLoopDeps(
        chat_id="chat-1",
        provider=provider,
        tool_executor=executor,
        chat_service=service,
        settings=settings,
        sink=CollectingSink(),
        tools=[TOOL],
        spend_guard=ledger.check,
        spend_record=ledger.record,
    )


def _stopped(ran: str) -> str:
    return (
        f"The daily token limit was reached before an answer was written. {ran}. To go on, raise "
        "`llm.max_tokens_per_day` in the settings, or wait for the next UTC day."
    )


def _question() -> list[dict[str, Any]]:
    return [{"role": "user", "content": "Who is in the graph?"}]


async def test_every_call_is_recorded_with_the_providers_own_count() -> None:
    ledger = _Ledger()
    deps = _deps(
        ledger,
        _stream(_done(total=500, tool_calls=_calls(1))),
        _stream(_done(ANSWER, total=700)),
    )
    result = await run_chat_tool_loop(_question(), deps)
    assert result.content == ANSWER
    assert ledger.recorded == [500, 700]


async def test_the_limit_stops_the_turn_that_reaches_it() -> None:
    ledger = _Ledger(cap=1000)
    deps = _deps(ledger, *[_stream(_done(total=600, tool_calls=_calls(n))) for n in range(8)])
    result = await run_chat_tool_loop(_question(), deps)
    assert ledger.recorded == [600, 600]
    assert deps.provider.chat.await_count == 2
    assert [w["kind"] for w in result.warnings] == ["spend_cap"]


async def test_a_call_without_a_count_is_estimated() -> None:
    ledger = _Ledger()
    await run_chat_tool_loop(_question(), _deps(ledger, _stream(_done(ANSWER))))
    assert len(ledger.recorded) == 1
    assert ledger.recorded[0] > len(ANSWER) // 5


async def test_a_call_that_raises_is_recorded_and_still_raises() -> None:
    ledger = _Ledger()
    deps = _deps(
        ledger,
        _stream(_done(total=500, tool_calls=_calls(1))),
        _stream({"type": "content", "delta": "x", "accumulated": "x"}, ConnectionError("dropped")),
    )
    with pytest.raises(ConnectionError, match="dropped"):
        await run_chat_tool_loop(_question(), deps)
    assert ledger.recorded[0] == 500
    assert len(ledger.recorded) == 2
    assert ledger.recorded[1] > 0


async def test_a_call_refused_before_its_stream_is_recorded() -> None:
    ledger = _Ledger()
    deps = _deps(ledger, TimeoutError("no answer"))
    with pytest.raises(TimeoutError):
        await run_chat_tool_loop(_question(), deps)
    assert len(ledger.recorded) == 1


async def test_a_cached_answer_costs_nothing() -> None:
    ledger = _Ledger()
    await run_chat_tool_loop(
        _question(), _deps(ledger, _stream(_done(ANSWER, total=900, cached=True)))
    )
    assert ledger.recorded == []


async def test_a_failing_record_does_not_break_the_answer() -> None:
    deps = _deps(_Ledger(), _stream(_done(ANSWER, total=5)))
    deps.spend_record = AsyncMock(side_effect=OSError("disk full"))
    assert (await run_chat_tool_loop(_question(), deps)).content == ANSWER


async def test_the_no_thinking_retry_is_checked_and_recorded() -> None:
    def looping() -> Any:
        line = "I should look again.\n"
        return _stream(
            *(
                {"type": "thinking_delta", "delta": line, "accumulated": line * n}
                for n in range(1, 60)
            )
        )

    free = _Ledger()
    deps = _deps(free, looping(), _stream(_done(ANSWER, total=700)))
    assert (await run_chat_tool_loop(_question(), deps)).content == ANSWER
    assert len(free.recorded) == 2
    assert free.recorded[1] == 700

    capped = _Ledger(cap=1)
    deps = _deps(capped, looping(), _stream(_done(ANSWER, total=700)))
    result = await run_chat_tool_loop(_question(), deps)
    assert deps.provider.chat.await_count == 1
    assert "spend_cap" in [w["kind"] for w in result.warnings]


async def test_the_missing_tool_call_retry_is_checked_and_recorded() -> None:
    def streams() -> list[Any]:
        return [
            _stream(_done(total=500, tool_calls=_calls(1))),
            _stream(_done("Let me search for the places.", total=600)),
            _stream(_done(total=300, tool_calls=_calls(2))),
            _stream(_done(ANSWER, total=700)),
        ]

    free = _Ledger()
    await run_chat_tool_loop(_question(), _deps(free, *streams()))
    assert free.recorded == [500, 600, 300, 700]

    capped = _Ledger(cap=1000)
    result = await run_chat_tool_loop(_question(), _deps(capped, *streams()))
    assert capped.recorded == [500, 600]
    assert result.content == _stopped("1 tool step ran")


async def test_the_forced_final_answer_is_checked_and_recorded() -> None:
    def streams() -> list[Any]:
        return [
            _stream(_done(total=500, tool_calls=_calls(1))),
            _stream(_done("", total=600)),
            _stream(_done(ANSWER, total=700)),
        ]

    free = _Ledger()
    assert (await run_chat_tool_loop(_question(), _deps(free, *streams()))).content == ANSWER
    assert free.recorded == [500, 600, 700]

    capped = _Ledger(cap=1000)
    result = await run_chat_tool_loop(_question(), _deps(capped, *streams()))
    assert capped.recorded == [500, 600]
    assert [w["kind"] for w in result.warnings] == ["spend_cap"]
    assert result.content == _stopped("1 tool step ran")


async def test_a_turn_the_limit_stopped_says_so_and_nothing_untrue() -> None:
    """The words before a tool call are not the answer, and "try again" would be refused."""
    ledger = _Ledger(cap=1000)
    deps = _deps(
        ledger,
        *[_stream(_done("I will look it up.", total=600, tool_calls=_calls(n))) for n in range(3)],
    )
    result = await run_chat_tool_loop(_question(), deps)
    assert result.content == _stopped("2 tool steps ran")
    assert "gathered" not in result.warnings[0]["message"]
    assert isinstance(deps.sink, CollectingSink)
    shown = [payload for kind, payload in deps.sink.events if kind == "content"]
    assert shown[-1]["accumulated"] == result.content


async def test_a_check_that_fails_stops_the_turn_and_says_why() -> None:
    """Hosts check only with a limit set; an unread total is not a free day."""
    ledger = _Ledger()
    deps = _deps(
        ledger, _stream(_done(total=5, tool_calls=_calls(1))), _stream(_done(ANSWER, total=5))
    )
    deps.spend_guard = AsyncMock(side_effect=[None, LLMSpendCheckError("database is locked")])
    result = await run_chat_tool_loop(_question(), deps)
    assert result.content.startswith(UNCHECKED_ANSWER_START)
    assert "database is locked" in result.content
    assert "limit was reached" not in result.content
    assert [w["kind"] for w in result.warnings] == ["spend_unchecked"]
    assert ledger.recorded == [5]


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://model.invalid")
    return httpx.HTTPStatusError(
        "refused", request=request, response=httpx.Response(status, request=request)
    )


def _wrapped(cause: Exception) -> Exception:
    error = LLMServiceError(provider="openai", reason="Unable to connect")
    error.__cause__ = cause
    return error


REFUSED = [
    httpx.ConnectError("refused"),
    ConnectionRefusedError("refused"),
    ConnectionError("Failed to connect to Ollama. Please check that Ollama is running."),
    _wrapped(httpx.ConnectError("refused")),
    LLMAuthenticationError("openai"),
    LLMRateLimitError("openai"),
    *[_status_error(status) for status in (401, 403, 404, 429)],
]
UNKNOWN = [
    httpx.ReadTimeout("slow"),
    ConnectionError("dropped"),
    _wrapped(httpx.ReadError("dropped")),
    _status_error(500),
]


@pytest.mark.parametrize("as_chunk", [False, True])
@pytest.mark.parametrize(
    ("error", "calls"),
    [*[(error, 0) for error in REFUSED], *[(error, 1) for error in UNKNOWN]],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else str(value),
)
async def test_a_call_refused_before_processing_costs_nothing(
    error: Exception, calls: int, as_chunk: bool
) -> None:
    if as_chunk and error.__cause__ is not None:
        pytest.skip("a chunk carries no cause")
    ledger = _Ledger()
    chunk = error_chunk(classify_llm_exception(error, provider="ollama", model="m"))
    deps = _deps(ledger, _stream(chunk) if as_chunk else error)
    if as_chunk:
        assert (await run_chat_tool_loop(_question(), deps)).error_occurred
    else:
        with pytest.raises(type(error)):
            await run_chat_tool_loop(_question(), deps)
    assert len(ledger.recorded) == calls


async def test_a_refusal_after_the_answer_began_is_recorded() -> None:
    ledger = _Ledger()
    began = {"type": "content", "delta": "x", "accumulated": "x"}
    with pytest.raises(LLMRateLimitError):
        await run_chat_tool_loop(
            _question(), _deps(ledger, _stream(began, LLMRateLimitError("openai")))
        )
    assert len(ledger.recorded) == 1


@pytest.mark.parametrize("as_chunk", [False, True])
@pytest.mark.parametrize(
    ("status", "began", "calls"),
    [(529, False, 0), (529, True, 1), (None, True, 1), (None, False, 1)],
    ids=["turned-away", "mid-answer", "mid-answer-no-status", "no-status"],
)
async def test_an_overloaded_anthropic_costs_nothing_only_when_it_turned_the_call_away(
    status: int | None, began: bool, calls: int, as_chunk: bool
) -> None:
    raw = Exception("{'type': 'overloaded_error', 'message': 'Overloaded'}")
    if status is not None:
        raw.status_code = status  # type: ignore[attr-defined]
    error = _classify_anthropic_error(raw, "claude")
    answer = [{"type": "content", "delta": "x", "accumulated": "x"}] if began else []
    ledger = _Ledger()
    deps = _deps(ledger, _stream(*answer, error_chunk(error) if as_chunk else error))
    if as_chunk:
        assert (await run_chat_tool_loop(_question(), deps)).error_occurred
    else:
        with pytest.raises(LLMServiceError):
            await run_chat_tool_loop(_question(), deps)
    assert len(ledger.recorded) == calls


async def test_a_tools_own_call_is_checked_and_recorded() -> None:
    """A tool's call answers in one piece, not as a stream."""
    ledger = _Ledger(cap=1000)
    provider = MagicMock()
    usage = TokenUsage(input_tokens=900, output_tokens=200, total_tokens=1100)
    provider.chat = AsyncMock(
        return_value=LLMChatResponse(content="A summary.", usage=usage, provider="openai")
    )
    metered = MeteredProvider(provider, ledger.record, ledger.check)
    reply = await metered.chat(messages=_question(), stream=False, temperature=0.1)
    assert reply.content == "A summary."
    assert ledger.recorded == [1100]
    with pytest.raises(LLMSpendCapExceededError):
        await metered.chat(messages=_question(), stream=False)
    assert provider.chat.await_count == 1


async def test_a_tools_own_call_without_a_count_is_estimated() -> None:
    ledger = _Ledger()
    provider = MagicMock()
    provider.chat = AsyncMock(return_value=LLMChatResponse(content=ANSWER, provider="ollama"))
    await MeteredProvider(provider, ledger.record).chat(messages=_question(), stream=False)
    assert ledger.recorded[0] > len(ANSWER) // 5
