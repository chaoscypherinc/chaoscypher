# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A turn whose model wrote no text and no tool call is asked again once, then says so.

A thinking model can use up its room before it writes anything: the limit falls
in the thinking, or in the tool call after it, which Ollama then drops. The turn
ended with an empty answer and a warning.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from chaoscypher_core.app_config import Settings
from chaoscypher_core.exceptions import LLMSpendCapExceededError
from chaoscypher_core.streaming.chat.loop import ChatLoopDeps, run_chat_tool_loop
from chaoscypher_core.streaming.chat.messages import (
    NO_ANSWER_START,
    UNFINISHED_ANSWER_START,
    without_our_line,
)
from chaoscypher_core.streaming.chat.sinks import CollectingSink
from chaoscypher_core.utils.stream_errors import UNREADABLE_TOOL_CALL


ANSWER = "Pierre's father is Count Bezukhov."
TOOL = {"type": "function", "function": {"name": "search", "parameters": {}}}
CALL = {"id": "c1", "function": {"name": "search", "arguments": "{}"}}


async def _stream(chunk: dict[str, Any]) -> Any:
    yield chunk


def _done(content: str = "", finish: str = "stop", **extra: Any) -> Any:
    return _stream(
        {
            "type": "done",
            "content": content,
            "tool_calls": None,
            "finish_reason": finish,
            **extra,
        }
    )


def _deps(
    *streams: Any, thinking: bool = True, can_turn_off: bool = True, **extra: Any
) -> ChatLoopDeps:
    settings = Settings()
    settings.llm.chat_provider = "ollama"
    settings.llm.thinking_for_chat = thinking
    executor = MagicMock()
    executor.execute_tool = AsyncMock(return_value={"hits": ["one"]})
    service = MagicMock()
    service.build_message.side_effect = lambda _c, role, body, meta: {
        "role": role,
        "content": body,
        "extra_metadata": meta,
    }
    provider = MagicMock(can_turn_thinking_off=can_turn_off)
    provider.chat = AsyncMock(side_effect=list(streams))
    return ChatLoopDeps(
        chat_id="chat-1",
        provider=provider,
        tool_executor=executor,
        chat_service=service,
        settings=settings,
        sink=CollectingSink(),
        tools=[TOOL],
        **extra,
    )


async def _run(deps: ChatLoopDeps) -> Any:
    return await run_chat_tool_loop([{"role": "user", "content": "Who is his father?"}], deps)


def _thinking_of_calls(deps: ChatLoopDeps) -> list[bool]:
    return [call.kwargs["enable_thinking"] for call in deps.provider.chat.await_args_list]


@pytest.mark.parametrize("finish", ["length", "stop"])
async def test_an_empty_first_answer_is_asked_again_without_thinking(finish: str) -> None:
    deps = _deps(_done(finish=finish, thinking="Let me see."), _done(ANSWER))
    result = await _run(deps)
    assert result.content == ANSWER
    assert _thinking_of_calls(deps) == [True, False]
    assert deps.provider.chat.await_args.kwargs["tools"] == [TOOL]
    assert result.thinking == "Let me see."
    assert result.warnings == []  # the answer the person reads was not cut


async def test_a_tool_call_on_the_second_ask_runs() -> None:
    deps = _deps(_done(finish="length"), _done(tool_calls=[CALL]), _done(ANSWER))
    result = await _run(deps)
    assert result.content == ANSWER
    assert result.total_tool_calls == 1


@pytest.mark.parametrize("unfinished", ["", " \n", "<think>He may be", "<think>Done.</think>"])
async def test_two_empty_answers_say_what_happened(unfinished: str) -> None:
    deps = _deps(_done(finish="length"), _done(unfinished, finish="length"))
    result = await _run(deps)
    assert deps.provider.chat.await_count == 2
    assert result.content.startswith(f"{NO_ANSWER_START}: it ran out of room first.")
    assert "context window" in result.content
    assert deps.sink.of_type("content")[-1]["accumulated"] == result.content
    assert [w["kind"] for w in result.warnings] == ["output_truncated"]


async def test_a_model_that_just_ends_twice_is_not_said_to_lack_room() -> None:
    result = await _run(_deps(_done(), _done()))
    assert result.content.startswith(f"{NO_ANSWER_START}.")
    assert "room" not in result.content


@pytest.mark.parametrize("finish", ["length", "stop"])
@pytest.mark.parametrize("same_call", [{"thinking": False}, {"can_turn_off": False}])
async def test_the_same_call_is_not_sent_twice(finish: str, same_call: dict[str, bool]) -> None:
    deps = _deps(_done(finish=finish), **same_call)
    result = await _run(deps)
    assert deps.provider.chat.await_count == 1
    assert result.content.startswith(NO_ANSWER_START)


async def test_an_empty_loop_retry_is_not_asked_a_third_time() -> None:
    async def looping() -> Any:
        text = ""
        for _ in range(60):
            text += "Look at the graph again.\n"
            yield {"type": "thinking_delta", "accumulated": text}

    deps = _deps(looping(), _done(finish="length"))
    result = await _run(deps)
    assert deps.provider.chat.await_count == 2
    assert result.content.startswith(NO_ANSWER_START)


async def test_the_metered_provider_says_what_the_real_one_can() -> None:
    deps = _deps(_done(finish="length"), _done(ANSWER), spend_record=AsyncMock())
    assert (await _run(deps)).content == ANSWER


async def test_a_tool_call_that_could_not_be_read_is_asked_again() -> None:
    deps = _deps(_done(finish=UNREADABLE_TOOL_CALL), _done(ANSWER))
    result = await _run(deps)
    assert result.content == ANSWER
    assert result.warnings == []


async def test_two_unreadable_tool_calls_say_so() -> None:
    deps = _deps(_done(finish=UNREADABLE_TOOL_CALL), _done(finish=UNREADABLE_TOOL_CALL))
    result = await _run(deps)
    assert deps.provider.chat.await_count == 2
    assert result.content.startswith(f"{NO_ANSWER_START}: it started a tool call")
    assert [w["kind"] for w in result.warnings] == [UNREADABLE_TOOL_CALL]


async def test_the_spending_limit_forbids_the_second_ask() -> None:
    guard = AsyncMock(
        side_effect=[
            None,
            LLMSpendCapExceededError(scope="day", cap_tokens=1, consumed_tokens=2),
        ]
    )
    deps = _deps(_done(finish="length"), spend_guard=guard)
    result = await _run(deps)
    assert deps.provider.chat.await_count == 1
    assert result.content.startswith("The daily token limit was reached")


async def test_a_stop_forbids_the_second_ask() -> None:
    deps = _deps(_done(finish="length"), cancel_check=AsyncMock(side_effect=[False, True]))
    result = await _run(deps)
    assert deps.provider.chat.await_count == 1
    assert result.cancelled


async def test_an_empty_answer_after_tools_is_asked_again_without_thinking() -> None:
    deps = _deps(_done(tool_calls=[CALL]), _done(finish="length"), _done(ANSWER))
    result = await _run(deps)
    assert result.content == ANSWER
    assert _thinking_of_calls(deps)[-1] is False


async def test_two_empty_answers_after_tools_say_what_happened() -> None:
    deps = _deps(_done(tool_calls=[CALL]), _done(finish="length"), _done(finish="length"))
    result = await _run(deps)
    assert deps.provider.chat.await_count == 3
    assert result.content.startswith(
        f"{NO_ANSWER_START}: it ran out of room first. 1 tool step ran."
    )


BEFORE_THE_TOOL = "The graph has several people named Pierre; checking each of them."


async def test_text_before_a_tool_call_is_not_the_answer_after_it() -> None:
    deps = _deps(_done(BEFORE_THE_TOOL, tool_calls=[CALL]), _done(), _done(ANSWER))
    assert (await _run(deps)).content == ANSWER


@pytest.mark.parametrize("finish", ["stop", "length", UNREADABLE_TOOL_CALL])
async def test_a_missing_answer_after_the_tools_is_said(finish: str) -> None:
    deps = _deps(
        _done(BEFORE_THE_TOOL, tool_calls=[CALL]), _done(finish=finish), _done(finish=finish)
    )
    result = await _run(deps)
    text, line = result.content.split("\n\n")
    assert text == BEFORE_THE_TOOL
    assert line.startswith(UNFINISHED_ANSWER_START)
    assert "1 tool step ran." in line
    assert ("room" in line) is (finish != "stop")
    assert deps.sink.of_type("content")[-1] == {
        "delta": f"\n\n{line}",
        "accumulated": result.content,
    }
    assert without_our_line(result.content) == BEFORE_THE_TOOL


@pytest.mark.parametrize("beside", ["Let me look for him.", "<tool_call>search</tool_call>"])
async def test_words_about_the_call_are_not_kept(beside: str) -> None:
    result = await _run(_deps(_done(beside, tool_calls=[CALL]), _done(), _done()))
    assert result.content.startswith(NO_ANSWER_START)


async def test_the_reason_is_the_last_calls_own() -> None:
    """An earlier answer ran out of room; the last one just ended."""
    result = await _run(_deps(_done(tool_calls=[CALL]), _done(finish="length"), _done()))
    assert [w["kind"] for w in result.warnings] == ["output_truncated"]
    assert result.content.startswith(f"{NO_ANSWER_START}. 1 tool step ran.")


async def test_a_turn_makes_one_extra_call_besides_the_forced_answer() -> None:
    deps = _deps(_done(finish="length"), _done(tool_calls=[CALL]), _done(), _done())
    result = await _run(deps)
    assert deps.provider.chat.await_count == 4  # first, asked again, after the tool, forced
    assert deps.provider.chat.await_args.kwargs["tools"] is None
    assert result.content.startswith(NO_ANSWER_START)
