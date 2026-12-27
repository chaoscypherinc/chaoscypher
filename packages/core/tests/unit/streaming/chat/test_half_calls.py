# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A tool call of an answer that reached its output limit never runs, and is never asked about.

The limit can fall inside an argument. Ollama then hands over a call that looks
whole: ``graphrag_search(query="host")`` for "hostess of the July soiree".
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from chaoscypher_core.app_config import Settings
from chaoscypher_core.streaming.chat.events import ToolRejectedEvent
from chaoscypher_core.streaming.chat.loop import ChatLoopDeps, run_chat_tool_loop
from chaoscypher_core.streaming.chat.messages import (
    NO_ANSWER_START,
    TOOL_CALL_CUT,
    UNFINISHED_ANSWER_START,
)
from chaoscypher_core.streaming.chat.sinks import CollectingSink


ANSWER = "Anna Pavlovna is the hostess."
WHOLE = {"query": "hostess of the July soiree"}
TOOLS = [
    {"type": "function", "function": {"name": name, "parameters": {}}}
    for name in ("search", "create_node")
]


def _call(arguments: Any, name: str = "search") -> dict[str, Any]:
    return {"id": "c", "type": "function", "function": {"name": name, "arguments": arguments}}


async def _done(content: str = "", finish: str = "stop", calls: Any = None) -> Any:
    yield {
        "type": "done",
        "content": content,
        "tool_calls": calls,
        "finish_reason": finish,
        "usage": {},
    }


def _deps(*streams: Any, mode: str = "never-ask") -> ChatLoopDeps:
    settings = Settings()
    settings.llm.chat_provider = "ollama"
    settings.llm.thinking_for_chat = True
    settings.llm.thinking_for_tools = True
    settings.chat.tool_approval = mode
    settings.chat.mutating_tools = ["create_node"]
    service = MagicMock()
    service.build_message.side_effect = lambda _c, role, body, meta: {
        "role": role,
        "content": body,
        "extra_metadata": meta,
    }
    provider = MagicMock(can_turn_thinking_off=True)
    provider.chat = AsyncMock(side_effect=list(streams))
    approval = MagicMock(request=AsyncMock(), wait=AsyncMock(return_value="approve"))
    return ChatLoopDeps(
        chat_id="chat-1",
        provider=provider,
        tool_executor=MagicMock(execute_tool=AsyncMock(return_value={"hits": ["one"]})),
        chat_service=service,
        settings=settings,
        sink=CollectingSink(),
        approval=approval,
        tools=TOOLS,
    )


async def _run(deps: ChatLoopDeps) -> tuple[Any, list[dict[str, Any]]]:
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Who is the hostess?"}]
    return await run_chat_tool_loop(messages, deps), messages


@pytest.mark.parametrize("mode", ["never-ask", "ask-on-write", "always-ask"])
@pytest.mark.parametrize("arguments", [{"label": "Ann"}, '{"label": "Ann"}', '{"label": "An'])
async def test_a_cut_call_is_refused_unasked(mode: str, arguments: Any) -> None:
    cut = _done(finish="length", calls=[_call(arguments, "create_node")])
    deps = _deps(cut, _done(ANSWER), mode=mode)
    result, messages = await _run(deps)
    deps.tool_executor.execute_tool.assert_not_awaited()
    deps.approval.request.assert_not_awaited()
    assert deps.sink.of_type("tool_approval_required") == []
    [refused] = deps.sink.of_type("tool_rejected")
    assert ToolRejectedEvent.model_validate(refused).decision == "cut_off"
    [told] = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
    assert "output limit" in told["error"]
    assert [w["kind"] for w in result.warnings] == [TOOL_CALL_CUT]


async def test_every_call_of_a_cut_answer_is_refused() -> None:
    deps = _deps(
        _done(finish="length", calls=[_call(WHOLE), _call({"query": "ho"})]), _done(ANSWER)
    )
    await _run(deps)
    deps.tool_executor.execute_tool.assert_not_awaited()
    assert len(deps.sink.of_type("tool_rejected")) == 2


async def test_the_same_call_sent_whole_runs() -> None:
    """The limit may fall after the last argument: the second call is then no repeat."""
    deps = _deps(
        _done(finish="length", calls=[_call(WHOLE)]), _done(calls=[_call(WHOLE)]), _done(ANSWER)
    )
    result, _ = await _run(deps)
    deps.tool_executor.execute_tool.assert_awaited_once()
    assert result.content == ANSWER
    # asked again without thinking; the round after it thinks as set
    thinking = [c.kwargs["enable_thinking"] for c in deps.provider.chat.await_args_list]
    assert thinking == [True, False, True]


CLAIM = "The node Ann is in the graph now."


async def test_a_second_cut_call_ends_the_turn_with_words() -> None:
    cut = [_done(CLAIM, "length", [_call({"label": "An"}, "create_node")]) for _ in range(2)]
    deps = _deps(*cut)
    result, _ = await _run(deps)
    assert deps.provider.chat.await_count == 2
    deps.tool_executor.execute_tool.assert_not_awaited()
    assert result.content.startswith(f"{NO_ANSWER_START}: it ran out of room while writing a tool")
    assert CLAIM not in result.content


async def test_a_claim_beside_a_cut_call_reaches_nobody_after_a_result_either() -> None:
    cut = [_done(CLAIM, "length", [_call({"label": "An"}, "create_node")]) for _ in range(2)]
    result, messages = await _run(_deps(_done(calls=[_call(WHOLE)]), *cut, _done()))
    assert result.content.startswith(NO_ANSWER_START)
    assert all(CLAIM not in str(m.get("content")) for m in messages)


async def test_a_refused_round_does_not_use_up_the_only_one() -> None:
    deps = _deps(
        _done(finish="length", calls=[_call({"query": "ho"})]),
        _done(calls=[_call(WHOLE)]),
        _done(ANSWER),
    )
    deps.settings.chat.max_tool_iterations = 1
    result, _ = await _run(deps)
    deps.tool_executor.execute_tool.assert_awaited_once()
    assert result.content == ANSWER


async def test_no_answer_is_forced_when_every_call_was_denied() -> None:
    deps = _deps(_done(CLAIM, calls=[_call(WHOLE)]), _done(), mode="always-ask")
    deps.approval.wait.return_value = "reject"
    result, _ = await _run(deps)
    assert deps.provider.chat.await_count == 2
    assert result.content.startswith(f"{NO_ANSWER_START}. No tool step ran.")


@pytest.mark.parametrize("finish", ["stop", "length"])
async def test_no_answer_is_forced_from_refused_calls(finish: str) -> None:
    """The refusal is a tool message, but no result: nothing was found to answer from."""
    deps = _deps(_done(finish="length", calls=[_call({"query": "ho"})]), _done(finish=finish))
    result, _ = await _run(deps)
    assert deps.provider.chat.await_count == 2
    assert result.content.startswith(NO_ANSWER_START)
    assert "No tool step ran." in result.content


async def test_a_cut_call_after_an_empty_answer_is_not_asked_a_third_time() -> None:
    deps = _deps(_done(finish="length"), _done(finish="length", calls=[_call({"query": "ho"})]))
    result, _ = await _run(deps)
    assert deps.provider.chat.await_count == 2
    deps.tool_executor.execute_tool.assert_not_awaited()
    assert result.content.startswith(NO_ANSWER_START)


async def test_cut_calls_after_a_result_leave_the_answer_to_the_results() -> None:
    deps = _deps(
        _done(calls=[_call(WHOLE)]),
        _done(finish="length", calls=[_call({"query": "An"})]),
        _done(finish="length", calls=[_call({"query": "Ann"})]),
        _done(ANSWER),
    )
    result, _ = await _run(deps)
    deps.tool_executor.execute_tool.assert_awaited_once()
    assert deps.provider.chat.await_args.kwargs["tools"] is None
    assert result.content == ANSWER


async def test_a_cut_call_after_a_described_one_does_not_run() -> None:
    deps = _deps(
        _done(calls=[_call(WHOLE)]),
        _done("Let me search for her."),
        _done(finish="length", calls=[_call({"query": "An"})]),
        _done(ANSWER),
    )
    result, _ = await _run(deps)
    deps.tool_executor.execute_tool.assert_awaited_once()
    assert result.content == ANSWER


@pytest.mark.parametrize("limit", ["max_tool_iterations", "max_total_tool_calls"])
async def test_text_beside_the_last_call_is_not_the_answer(limit: str) -> None:
    """The rounds ran out with a call outstanding; its text stood as the answer."""
    beside = "Several people are named Anna; checking the second one."
    deps = _deps(
        _done(calls=[_call(WHOLE)]), _done(beside, calls=[_call({"query": "Anna"})]), _done(ANSWER)
    )
    setattr(deps.settings.chat, limit, 1)
    result, _ = await _run(deps)
    assert deps.provider.chat.await_args.kwargs["tools"] is None
    assert result.content == ANSWER


async def test_text_beside_the_last_call_is_kept_when_there_is_no_answer() -> None:
    beside = "Several people are named Anna; checking the second one."
    deps = _deps(
        _done(calls=[_call(WHOLE)]), _done(beside, calls=[_call({"query": "Anna"})]), _done()
    )
    deps.settings.chat.max_tool_iterations = 1
    result, _ = await _run(deps)
    assert result.content.startswith(f"{beside}\n\n{UNFINISHED_ANSWER_START}. 1 tool step ran.")
