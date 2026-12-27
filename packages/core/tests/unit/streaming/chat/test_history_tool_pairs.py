# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A rebuilt chat history pairs every tool result with the call it answers.

The worker stores a turn as its tool results followed by the answer, and the
answer carries the turn's calls. OpenAI, Anthropic and Gemini refuse a tool
result that does not follow the assistant message with its call, so replaying
the rows as stored failed the second question of any chat that used a tool.
"""

from __future__ import annotations

from itertools import pairwise
from typing import Any

import pytest

from chaoscypher_core.adapters.llm.utils import convert_to_langchain_messages
from chaoscypher_core.streaming.chat import messages as msg_mod
from chaoscypher_core.streaming.chat.messages import (
    _collect_messages_within_budget,
    build_messages_for_llm,
)


def _call(call_id: str, name: str = "search", arguments: str = '{"q": "x"}') -> dict[str, Any]:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


def _row(role: str, content: str | None, **extra: Any) -> dict[str, Any]:
    return {"role": role, "content": content, "extra_metadata": extra or None}


def _tool(call_id: str, name: str = "search", content: str = '{"hits": []}') -> dict[str, Any]:
    return _row("tool", content, tool_call_id=call_id, name=name)


def _turn(question: str, *ids: str, answer: str = "An answer.") -> list[dict[str, Any]]:
    """One turn as the worker stores it: question, results, answer with the calls."""
    return [
        _row("user", question),
        *(_tool(i) for i in ids),
        _row("assistant", answer, tool_calls=[_call(i) for i in ids]),
    ]


def _rebuild(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return build_messages_for_llm({"messages": rows}, "chat-1").messages_for_llm


def _assert_paired(messages: list[dict[str, Any]]) -> None:
    """Every call is answered right after it, every result follows its call, ids are unique."""
    seen: set[str] = set()
    i = 0
    while i < len(messages):
        message = messages[i]
        assert message["role"] != "tool", f"orphan tool result at {i}"
        i += 1
        calls = message.get("tool_calls") or []
        for call in calls:
            assert call["id"]
            assert call["function"]["name"]
            assert call["id"] not in seen
            seen.add(call["id"])
        answered = []
        while calls and i < len(messages) and messages[i]["role"] == "tool":
            answered.append(messages[i]["tool_call_id"])
            i += 1
        assert answered == [c["id"] for c in calls]


def test_a_stored_turn_replays_the_call_before_its_results() -> None:
    out = _rebuild([*_turn("q1", "c1", "c2"), _row("user", "q2")])
    assert [m["role"] for m in out] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "assistant",
        "user",
    ]
    _assert_paired(out)
    assert out[2]["tool_calls"] == [_call("c1"), _call("c2")]
    assert out[5] == {"role": "assistant", "content": "An answer."}


def test_an_answer_holding_earlier_turns_calls_too_is_paired_with_its_own() -> None:
    """Stored answers accumulated every earlier turn's calls."""
    second = _turn("q2", "c2")
    second[-1]["extra_metadata"]["tool_calls"] = [_call("c1"), _call("c2", arguments='{"q": "b"}')]
    out = _rebuild([*_turn("q1", "c1"), *second, _row("user", "q3")])
    _assert_paired(out)
    carriers = [m["tool_calls"] for m in out if m.get("tool_calls")]
    assert carriers == [[_call("c1")], [_call("c2", arguments='{"q": "b"}')]]


def test_ids_repeated_across_turns_become_unique_and_keep_their_own_arguments() -> None:
    second = _turn("q2", "call_0")
    second[-1]["extra_metadata"]["tool_calls"] = [
        _call("call_0", arguments='{"q": "first"}'),
        _call("call_0", arguments='{"q": "second"}'),
    ]
    out = _rebuild([*_turn("q1", "call_0"), *second])
    _assert_paired(out)
    last = [m["tool_calls"] for m in out if m.get("tool_calls")][-1]
    assert last[0]["function"]["arguments"] == '{"q": "second"}'


def test_results_stored_without_an_id_are_matched_by_name() -> None:
    rows = [
        _row("user", "q"),
        _tool("", "search"),
        _tool("", "get_node"),
        _row(
            "assistant",
            "A.",
            tool_calls=[
                {"function": {"name": "search", "arguments": {"q": "a"}}},
                {"function": {"name": "get_node", "arguments": {"id": "n"}}},
            ],
        ),
    ]
    out = _rebuild(rows)
    _assert_paired(out)
    assert [c["function"]["arguments"] for c in out[2]["tool_calls"]] == [{"q": "a"}, {"id": "n"}]


def test_a_result_whose_call_was_not_kept_still_gets_one() -> None:
    out = _rebuild([_row("user", "q"), _tool("c1", "get_node"), _row("assistant", "A.")])
    _assert_paired(out)
    assert out[2]["tool_calls"][0]["function"] == {"name": "get_node", "arguments": "{}"}


def test_the_filtered_apology_leaves_its_results_paired() -> None:
    apology = "I apologize, but I was unable to generate a response. Please try again."
    out = _rebuild([*_turn("q1", "c1", answer=apology), _row("user", "q2")])
    _assert_paired(out)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "tool", "user"]
    assert out[2]["tool_calls"] == [_call("c1")]


def test_a_call_stored_ahead_of_its_results_is_not_sent_twice() -> None:
    rows = [
        _row("user", "q"),
        _row("assistant", "", tool_calls=[_call("c1")]),
        _tool("c1"),
        _row("assistant", "A."),
    ]
    out = _rebuild(rows)
    _assert_paired(out)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "tool", "assistant"]


def test_the_budget_never_cuts_inside_a_group_of_results() -> None:
    rows = [_row("user", "q"), _tool("c1"), _tool("c2"), _row("assistant", "A.")]
    # Room for three rows of 10: the answer and one result, but never one of two.
    selected, used, first = _collect_messages_within_budget(rows, 30 - 1, lambda _m: 10)
    assert (selected, used, first) == ([rows[3]], 10, 3)
    selected, used, first = _collect_messages_within_budget(rows, 30, lambda _m: 10)
    assert (selected, used, first) == (rows[1:], 30, 1)


def test_the_context_info_counts_stored_rows_not_added_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _turn("q1", "c1")
    info = build_messages_for_llm({"messages": rows}, "chat-1").context_info
    assert (info.total_messages, info.messages_in_context, info.first_in_context_index) == (3, 3, 0)
    assert msg_mod.ContextInfo is type(info)


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini"])
def test_each_cloud_provider_gets_a_history_it_accepts(provider: str) -> None:
    """The provider library's own request body: each result under the call it answers."""
    history = _rebuild([*_turn("q1", "c1", "c2"), *_turn("q2", "c1"), _row("user", "q3")])
    messages = convert_to_langchain_messages(history)

    if provider == "openai":
        from langchain_openai.chat_models.base import _convert_message_to_dict

        body = [_convert_message_to_dict(m) for m in messages]
        _assert_paired(body)
    elif provider == "anthropic":
        from langchain_anthropic.chat_models import _format_messages

        _system, body = _format_messages(messages)
        ids: list[str] = []
        for before, after in pairwise(body):
            uses = [b["id"] for b in _blocks(before) if b.get("type") == "tool_use"]
            results = [b["tool_use_id"] for b in _blocks(after) if b.get("type") == "tool_result"]
            assert uses == results
            ids += uses
        assert len(ids) == len(set(ids)) == 3
    else:
        from langchain_google_genai.chat_models import _parse_chat_history

        _system, contents = _parse_chat_history(messages, model="gemini-2.5-flash")
        pairs = 0
        for before, after in pairwise(contents):
            calls = [p.function_call.name for p in before.parts or [] if p.function_call]
            replies = [p.function_response.name for p in after.parts or [] if p.function_response]
            assert calls == replies
            pairs += len(calls)
        assert pairs == 3


def _blocks(message: dict[str, Any]) -> list[dict[str, Any]]:
    content = message["content"]
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def test_an_answer_stores_only_its_own_turns_calls() -> None:
    """Earlier turns' calls sit in the history the turn was asked with."""
    from chaoscypher_core.streaming.chat.finalize import finalize_chat_content

    history = _rebuild([*_turn("q1", "c1"), _row("user", "q2")])
    turn_start = len(history)
    history += [
        {"role": "assistant", "content": "", "tool_calls": [_call("c2")]},
        {"role": "tool", "content": "{}", "tool_call_id": "c2", "name": "search"},
    ]
    answer = finalize_chat_content("Answer.", None, history, turn_start=turn_start)
    assert answer.all_tool_calls == [_call("c2")]
