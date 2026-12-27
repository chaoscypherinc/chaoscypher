# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""CLI adapters for the shared chat tool loop.

The CLI runs the same :func:`chaoscypher_core.streaming.chat.loop.run_chat_tool_loop`
as the web worker; these adapters supply the console-specific transports:

- :class:`RichConsoleSink` renders loop events with the CLI's existing
  terminal treatment (streamed deltas through the citation-resolving
  ``_StreamWriter``, dim arrow lines for tool execution, yellow warnings).
- :class:`PromptApprovalBroker` turns ``tool_approval_required`` into an
  interactive y/N confirm (fail-closed: EOF, interrupt, or anything but an
  explicit yes denies the call).
- :class:`CliMessageBuilder` satisfies the loop's ``chat_service`` seam;
  the CLI does not persist chats, so buffered messages are discarded.
"""

import asyncio
import contextlib
from collections.abc import Iterable
from typing import Any

from rich.prompt import Confirm
from rich.text import Text

from chaoscypher_cli.utils.console import (
    print_error,
    visible_json,
    visible_text,
    without_controls,
)


def _tool_name(name: Any) -> str:
    """The tool name the model wrote, as a person can read it; ``?`` when it wrote none."""
    return visible_text(str(name or "?"))


def _whole_call(name: Any, arguments: Any) -> str:
    """The call as it runs: every argument, uncut, with nothing hidden."""
    return f"{_tool_name(name)}({visible_json(arguments or {})})"


class CliMessageBuilder:
    """Loop ``chat_service`` stub: builds message dicts, persists nothing."""

    def build_message(
        self,
        chat_id: str,
        role: str,
        content: str,
        extra_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return a message dict shaped like ChatService.build_message's."""
        return {
            "chat_id": chat_id,
            "role": role,
            "content": content,
            "extra_metadata": extra_metadata or {},
        }


class RichConsoleSink:
    """ChatEventSink rendering loop events to the CLI console.

    Content deltas stream through a fresh ``_StreamWriter`` per LLM phase so
    citation markers resolve against the tool results gathered so far (the
    writer holds a citation map snapshot; a new phase rebuilds it from the
    live ``messages`` list).
    """

    def __init__(
        self,
        console: Any,
        messages: list[dict[str, Any]],
        mutating_tools: Iterable[str] = (),
    ) -> None:
        """Bind the sink to the console and the turn's live message history.

        Args:
            console: The CLI's rich Console.
            messages: The turn's mutable message list (tool results are
                appended by the loop; used to rebuild citation data).
            mutating_tools: The ``chat.mutating_tools`` setting. A call to one of
                them is shown whole, and to a built-in one that was taken off
                the setting too: off the list it runs without a question.

        """
        from chaoscypher_core.settings import ChatSettings

        self._console = console
        self._messages = messages
        self._shown_whole = {*ChatSettings().mutating_tools, *mutating_tools}
        self._asked = False
        self._writer: Any = None
        self.streamed_any = False

    def _open_writer(self) -> Any:
        """Return the phase's stream writer, building it on first delta."""
        from chaoscypher_cli.commands.chat import _build_citation_data, _StreamWriter

        if self._writer is None:
            self._writer = _StreamWriter(citation_data=_build_citation_data(self._messages))
        return self._writer

    def _close_writer(self, *, newline: bool = False) -> None:
        """Flush and drop the current writer (ends the LLM phase)."""
        from chaoscypher_cli.commands.chat import _write_raw

        if self._writer is not None:
            self._writer.close()
            self._writer = None
            if newline and self.streamed_any:
                _write_raw("\n")

    async def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        """Render one loop event; never raises (rendering is best-effort)."""
        with contextlib.suppress(Exception):
            self._render(event_type, payload)

    def _render(self, event_type: str, payload: dict[str, Any]) -> None:
        """Dispatch one event to its console treatment (unknown types ignored)."""
        if event_type == "content":
            delta = payload.get("delta", "")
            if delta:
                self._open_writer().write(delta)
                self.streamed_any = True
        elif event_type in ("tool_calls", "cached_tool_calls"):
            # Tool phase begins: flush the streamed text line.
            self._close_writer(newline=True)
        elif event_type == "tool_start":
            call = self._started_call(payload.get("tool"), payload.get("arguments") or {})
            self._asked = False
            self._console.print(Text(f"  → {call}", style="dim"), soft_wrap=True)
        elif event_type == "tool_approval_required":
            # PromptApprovalBroker prints the call: it can refuse one it could not show.
            self._asked = True
            self._close_writer(newline=True)
        elif event_type == "tool_rejected":
            self._asked = False
            name = _tool_name(payload.get("tool_name"))
            decision = visible_text(str(payload.get("decision") or "reject"))
            self._console.print(Text(f"  ✗ {name} denied ({decision})", style="dim"))
        elif event_type == "warning":
            self._close_writer(newline=True)
            message = without_controls(str(payload.get("message") or ""))
            self._console.print(Text.assemble(("Warning:", "yellow"), " ", message))
        elif event_type == "error":
            self._close_writer(newline=True)
            print_error(str(payload.get("error", "Unknown error")), console=self._console)

    def _started_call(self, name: Any, arguments: dict[str, Any]) -> str:
        """A call that runs now: whole when it changes the graph and no question showed it."""
        from chaoscypher_cli.commands.chat import _summarize_args

        if name in self._shown_whole and not self._asked:
            return _whole_call(name, arguments)
        summary, shortened = _summarize_args(arguments)
        mark = " [shortened]" if shortened else ""
        return f"{_tool_name(name)}({visible_text(summary)}){mark}"

    def finish(self) -> None:
        """Close any open writer at the end of the turn (final newline)."""
        self._close_writer(newline=True)


class PromptApprovalBroker:
    """ApprovalBroker that asks the user interactively in the terminal."""

    def __init__(self, console: Any) -> None:
        """Bind the broker to the console used for prompting.

        Args:
            console: The CLI's rich Console.

        """
        self._console = console
        self._pending: dict[str, tuple[Any, Any]] = {}

    async def request(
        self,
        chat_id: str,
        approval_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        iteration: int,
    ) -> None:
        """Remember the call for the upcoming prompt."""
        self._pending[approval_id] = (tool_name, arguments)

    async def wait(self, chat_id: str, approval_id: str, timeout_s: float) -> str:
        """Show the whole call, then prompt y/N; anything but an explicit yes denies.

        So does a call nobody asked about, and one that could not be shown.
        """
        call = self._pending.pop(approval_id, None)
        if call is None:
            return "reject"
        try:
            # Text and soft_wrap: no markup, no emoji codes, nothing cut at the console's width.
            self._console.print(
                Text.assemble("  ", ("Approval required:", "yellow"), " ", _whole_call(*call)),
                soft_wrap=True,
            )
            approved = await asyncio.to_thread(
                Confirm.ask,
                Text.assemble("  Allow ", (_tool_name(call[0]), "bold"), " to run?"),
                console=self._console,
                default=False,
            )
        except EOFError, KeyboardInterrupt, Exception:
            return "reject"
        return "approve" if approved else "reject"


__all__ = ["CliMessageBuilder", "PromptApprovalBroker", "RichConsoleSink"]
