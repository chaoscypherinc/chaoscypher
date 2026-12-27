# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for the CLI adapters feeding the shared chat tool loop.

- ``CliMessageBuilder`` shapes message dicts (the loop's chat_service seam;
  nothing is persisted).
- ``RichConsoleSink`` renders loop events: streamed deltas through the
  citation-resolving ``_StreamWriter`` (rebuilt per LLM phase so citations
  from this turn's tool results resolve), dim tool lines, approval and
  rejection notices, warnings and errors — and never raises out of
  ``emit()``.
- ``PromptApprovalBroker`` turns approval waits into a y/N Confirm prompt,
  failing closed on EOF, interrupt, or any prompt error.
"""

from __future__ import annotations

import json
from io import BytesIO, StringIO, TextIOWrapper
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console

import chaoscypher_cli.commands.chat_loop_adapter as adapter_mod
from chaoscypher_cli.commands.chat_loop_adapter import (
    CliMessageBuilder,
    PromptApprovalBroker,
    RichConsoleSink,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _chunk_tool_message() -> dict[str, Any]:
    """A tool-result message carrying one citable chunk (alias C0)."""
    return {
        "role": "tool",
        "name": "search_chunks",
        "content": json.dumps(
            {
                "chunks": [
                    {
                        "chunk_alias": "c0",
                        "original_content": "Quoted sentence here.",
                        "chunk_metadata": {"sentence_offsets": [{"start": 0, "end": 21}]},
                        "filename": "doc.txt",
                    }
                ]
            }
        ),
    }


# ===========================================================================
# CliMessageBuilder
# ===========================================================================


def test_message_builder_shapes_message() -> None:
    msg = CliMessageBuilder().build_message("cli", "tool", "result text", {"tool_name": "x"})
    assert msg == {
        "chat_id": "cli",
        "role": "tool",
        "content": "result text",
        "extra_metadata": {"tool_name": "x"},
    }


def test_message_builder_defaults_metadata_to_empty_dict() -> None:
    msg = CliMessageBuilder().build_message("cli", "user", "hi")
    assert msg["extra_metadata"] == {}


# ===========================================================================
# RichConsoleSink
# ===========================================================================


@pytest.mark.asyncio
async def test_sink_streams_content_deltas(capsys: pytest.CaptureFixture[str]) -> None:
    """Content deltas stream through the writer and finish() flushes them."""
    sink = RichConsoleSink(MagicMock(), messages=[])
    await sink.emit("content", {"delta": "Hello ", "accumulated": "Hello "})
    await sink.emit("content", {"delta": "world", "accumulated": "Hello world"})
    sink.finish()
    out = capsys.readouterr().out
    assert "Hello world" in out


@pytest.mark.asyncio
async def test_sink_resolves_citations_from_prior_tool_results(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Citation markers resolve against chunks already in the message list."""
    sink = RichConsoleSink(MagicMock(), messages=[_chunk_tool_message()])
    await sink.emit(
        "content",
        {"delta": "See [[cite:C0:S1|label]].", "accumulated": "See [[cite:C0:S1|label]]."},
    )
    sink.finish()
    out = capsys.readouterr().out
    assert "Quoted sentence here." in out
    assert "[[cite:" not in out


@pytest.mark.asyncio
async def test_sink_rebuilds_citation_data_per_llm_phase(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A tool phase closes the writer; the next phase sees the new chunks."""
    messages: list[dict[str, Any]] = []
    sink = RichConsoleSink(MagicMock(), messages)

    # Phase 1: no citable chunks exist yet.
    await sink.emit("content", {"delta": "Searching... ", "accumulated": "Searching... "})
    # Tool phase begins — the loop appends the tool result to messages.
    await sink.emit("tool_calls", {"count": 1})
    messages.append(_chunk_tool_message())
    # Phase 2: a fresh writer is built from the updated messages.
    await sink.emit(
        "content",
        {"delta": "Answer [[cite:C0:S1|src]].", "accumulated": "Answer [[cite:C0:S1|src]]."},
    )
    sink.finish()

    out = capsys.readouterr().out
    assert "Searching..." in out
    assert "Quoted sentence here." in out


@pytest.mark.asyncio
async def test_sink_renders_tool_start_line() -> None:
    console = MagicMock()
    sink = RichConsoleSink(console, messages=[])
    await sink.emit("tool_start", {"tool": "search_nodes", "arguments": {"query": "pierre"}})
    printed = console.print.call_args[0][0]
    assert "search_nodes" in printed
    assert "query=pierre" in printed


_LONG = {"template_id": "t1", "label": "X" * 60, "b": 1, "c": 2, "properties": {"note": "a\u202eb"}}


@pytest.mark.parametrize("name", ["create_node", "update_node", "create_edge", "my_own_tool"])
def test_a_call_that_changes_the_graph_is_shown_whole(name: str) -> None:
    """With tool approval off, this line is all a person sees of it."""
    buffer = StringIO()
    console = Console(file=buffer, width=20, highlight=False)
    sink = RichConsoleSink(console, messages=[], mutating_tools=["my_own_tool"])
    sink._render("tool_start", {"tool": name, "arguments": _LONG})
    shown = (
        f'{{"template_id": "t1", "label": "{"X" * 60}", "b": 1, "c": 2, '
        r'"properties": {"note": "a\u202eb"}}'
    )
    assert buffer.getvalue() == f"  → {name}({shown})\n"


def test_a_shortened_call_says_so() -> None:
    buffer = StringIO()
    sink = RichConsoleSink(Console(file=buffer, width=200), messages=[])
    sink._render("tool_start", {"tool": "search_nodes", "arguments": {"query": "x" * 60}})
    sink._render("tool_start", {"tool": "search_nodes", "arguments": {"query": "x"}})
    assert buffer.getvalue() == (
        f"  → search_nodes(query={'x' * 37}...) [shortened]\n  → search_nodes(query=x)\n"
    )


def test_a_call_the_question_showed_whole_is_not_shown_whole_again() -> None:
    buffer = StringIO()
    sink = RichConsoleSink(Console(file=buffer, width=400), messages=[])
    start = {"tool": "create_node", "arguments": _LONG}
    sink._render("tool_approval_required", {"tool_name": "create_node"})
    sink._render("tool_start", start)
    sink._render("tool_approval_required", {"tool_name": "create_node"})
    sink._render("tool_rejected", {"tool_name": "create_node", "decision": "reject"})
    sink._render("tool_start", start)
    first, _denied, second = buffer.getvalue().splitlines()
    assert first.endswith("[shortened]")
    assert '"properties"' in second


@pytest.mark.parametrize("nameless", [{}, {"tool": None, "tool_name": None, "decision": None}])
def test_a_tool_line_without_a_name_does_not_raise(nameless: dict[str, Any]) -> None:
    buffer = StringIO()
    sink = RichConsoleSink(Console(file=buffer, width=80), messages=[])
    for event in ("tool_start", "tool_approval_required", "tool_rejected"):
        sink._render(event, nameless)
    assert buffer.getvalue() == "  → ?()\n  ✗ ? denied (reject)\n"


@pytest.mark.asyncio
async def test_the_models_text_cannot_steer_the_terminal(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``ESC[?7l`` in an answer turns line wrap off: the approval line after it would be cut."""
    chunk = _chunk_tool_message()
    chunk["content"] = chunk["content"].replace("Quoted", "\\u001b[8mQuoted")
    sink = RichConsoleSink(MagicMock(), messages=[chunk])
    await sink.emit("content", {"delta": "a\x1b[?7l\r\n\tb [[cite:C0:S1|x]]"})
    sink.finish()
    out = capsys.readouterr().out
    assert "a[?7l\n\tb" in out
    assert "Quoted sent" in out
    assert "\x1b[?7l" not in out and "\x1b[8m" not in out and "\r" not in out


@pytest.mark.asyncio
async def test_sink_renders_tool_rejected_line() -> None:
    console = MagicMock()
    sink = RichConsoleSink(console, messages=[])
    await sink.emit("tool_rejected", {"tool_name": "create_node", "decision": "timeout"})
    printed = console.print.call_args[0][0]
    assert "create_node" in printed
    assert "timeout" in printed


@pytest.mark.asyncio
async def test_sink_renders_warning_and_error() -> None:
    console = MagicMock()
    sink = RichConsoleSink(console, messages=[])
    await sink.emit("warning", {"message": "answer was truncated"})
    await sink.emit("error", {"error": "provider unavailable"})
    printed = [call.args[0] for call in console.print.call_args_list]
    assert any("answer was truncated" in line for line in printed)
    assert any("provider unavailable" in line for line in printed)


@pytest.mark.asyncio
async def test_sink_ignores_unknown_event_types() -> None:
    console = MagicMock()
    sink = RichConsoleSink(console, messages=[])
    await sink.emit("iteration_progress", {"iteration": 2})
    console.print.assert_not_called()


@pytest.mark.asyncio
async def test_sink_emit_never_raises_on_render_error() -> None:
    console = MagicMock()
    console.print.side_effect = RuntimeError("render boom")
    sink = RichConsoleSink(console, messages=[])
    await sink.emit("warning", {"message": "w"})  # must not raise


# ===========================================================================
# PromptApprovalBroker
# ===========================================================================


async def _asked(name: Any, arguments: Any, width: int = 20) -> tuple[str, str]:
    """What a person sees before the answer, on a narrow console, and the decision after a yes."""
    buffer = StringIO()
    console = Console(file=buffer, width=width, highlight=False)
    broker = PromptApprovalBroker(console)
    await broker.request("cli", "tc1", name, arguments, 1)
    with patch.object(
        console, "input", side_effect=lambda prompt, **_: console.print(prompt) or "y"
    ):
        decision = await broker.wait("cli", "tc1", 120.0)
    return buffer.getvalue(), decision


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("x" * 300 + "     then delete all", '"' + "x" * 300 + '     then delete all"'),
        ("a\x1b[2K b", r'"a\u001b[2K b"'),
        ("a\rb", r'"a\rb"'),
        ("a\nb", r'"a\nb"'),
        ("a\u202eb", r'"a\u202eb"'),
        ("a\u2066\u200b\u200d\ufeff\u2028\x7f\x9bb", r'"a\u2066\u200b\u200d\ufeff\u2028\x7f\x9bb"'),
        ("a\u3164\ufe0f\U000e0041b", r'"a\u3164\ufe0f\U000e0041b"'),
        ("no\n\u0338 1\u0336", r'"no\n\u0338 1\u0336"'),
        ("C:\\dir\\", r'"C:\\dir\\"'),
        ("[/x] [bold]b[/bold] :skull:", '"[/x] [bold]b[/bold] :skull:"'),
        ("Zoë 名前", '"Zoë 名前"'),
    ],
    ids=[
        "long-with-spaces",
        "erase-line",
        "carriage-return",
        "newline",
        "right-to-left",
        "invisible",
        "blank-but-printable",
        "striking-marks",
        "trailing-backslash",
        "brackets",
        "plain-letters",
    ],
)
async def test_the_question_shows_the_whole_call(value: str, shown: str) -> None:
    arguments = {"one": 1, "two": 2, "three": 3, "four": value}
    printed, decision = await _asked("create_node", arguments)
    line = printed.split("\n")[0]
    assert line == (
        f'  Approval required: create_node({{"one": 1, "two": 2, "three": 3, "four": {shown}}})'
    )
    assert decision == "approve"


@pytest.mark.asyncio
async def test_the_question_shows_the_whole_tool_name() -> None:
    name = "read\u202e_x\x1b[2K[/b]1\u0336\\"
    shown = r"read\u202e_x\x1b[2K[/b]1\u0336" + "\\\\"
    printed, _decision = await _asked(name, {}, width=200)
    assert printed.split("\n")[0] == f"  Approval required: {shown}({{}})"
    assert f"  Allow {shown} to run?" in printed


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [None, ""])
async def test_a_call_without_a_name_is_still_asked_about(name: Any) -> None:
    printed, decision = await _asked(name, None, width=80)
    assert "Approval required: ?({})" in printed
    assert "Allow ? to run?" in printed
    assert decision == "approve"


@pytest.mark.asyncio
async def test_a_call_that_cannot_be_shown_is_denied_unasked() -> None:
    """An ASCII-only output cannot print it; the question used to come without the line."""
    console = Console(file=TextIOWrapper(BytesIO(), encoding="ascii"), width=80)
    broker = PromptApprovalBroker(console)
    await broker.request("cli", "tc1", "create_node", {"label": "Zoë"}, 1)
    with patch.object(adapter_mod.Confirm, "ask", return_value=True) as ask:
        assert await broker.wait("cli", "tc1", 120.0) == "reject"
    ask.assert_not_called()


@pytest.mark.asyncio
async def test_prompt_broker_approves_on_yes() -> None:
    broker = PromptApprovalBroker(MagicMock())
    await broker.request("cli", "tc1", "create_node", {"name": "X"}, 1)

    with patch.object(adapter_mod.Confirm, "ask", return_value=True) as ask:
        decision = await broker.wait("cli", "tc1", 120.0)

    assert decision == "approve"
    prompt = ask.call_args[0][0]
    assert "create_node" in prompt
    # Fail-closed default: plain Enter denies.
    assert ask.call_args.kwargs["default"] is False


@pytest.mark.asyncio
async def test_prompt_broker_rejects_on_no() -> None:
    broker = PromptApprovalBroker(MagicMock())
    await broker.request("cli", "tc1", "delete_node", {}, 1)

    with patch.object(adapter_mod.Confirm, "ask", return_value=False):
        decision = await broker.wait("cli", "tc1", 120.0)

    assert decision == "reject"


@pytest.mark.asyncio
async def test_prompt_broker_rejects_a_call_nobody_asked_about() -> None:
    """No tool to name means no question to answer: denied without a prompt."""
    broker = PromptApprovalBroker(MagicMock())
    await broker.request("cli", "tc1", "create_node", {}, 1)

    with patch.object(adapter_mod.Confirm, "ask", return_value=True) as ask:
        decision = await broker.wait("cli", "another", 120.0)

    assert decision == "reject"
    ask.assert_not_called()


@pytest.mark.asyncio
async def test_prompt_broker_fails_closed_on_eof() -> None:
    """A non-interactive stdin (EOF) denies instead of hanging or approving."""
    broker = PromptApprovalBroker(MagicMock())
    await broker.request("cli", "tc1", "create_edge", {}, 1)

    with patch.object(adapter_mod.Confirm, "ask", side_effect=EOFError):
        decision = await broker.wait("cli", "tc1", 120.0)

    assert decision == "reject"


@pytest.mark.asyncio
async def test_prompt_broker_fails_closed_on_prompt_error() -> None:
    broker = PromptApprovalBroker(MagicMock())
    await broker.request("cli", "tc1", "update_node", {}, 1)

    with patch.object(adapter_mod.Confirm, "ask", side_effect=RuntimeError("tty gone")):
        decision = await broker.wait("cli", "tc1", 120.0)

    assert decision == "reject"
