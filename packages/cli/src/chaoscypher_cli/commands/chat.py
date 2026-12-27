# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
# ruff: noqa: D301
# D301 is suppressed here because the Click @click.command docstring uses
# the ``\x08`` (ASCII backspace) escape to mark non-reflowing paragraphs —
# the canonical Click pattern. Adding the ``r`` prefix would defeat the
# escape (it becomes literal four-character ``\x08``) and surface as
# garbled help output to users.

"""Chat command - Interactive LLM conversation with knowledge graph tool calling.

Provides a conversational interface using a local or remote LLM with
tool calling support to query the knowledge graph. Runs the same shared
chat tool loop as the web UI; session-level features (persistence, titles,
stop/cancel, retry, regenerate, edit-resend, export, chat search) are
web-only.

Example:
    chaoscypher chat "What nodes are in the graph?"
    chaoscypher chat --context doc-123 "Summarize this document"
    chaoscypher chat --system "Be brief" "List all templates"
    chaoscypher chat  # Interactive mode
"""

import asyncio
import json
import re
import sys
from functools import partial
from typing import Any

import click
import structlog
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt

from chaoscypher_cli.context import get_context
from chaoscypher_cli.utils.console import print_caught_error, without_controls
from chaoscypher_cli.utils.event_loops import cancel_pending_tasks, run_to_completion


logger = structlog.get_logger(__name__)
console = Console()

# Maximum characters of context text injected into the system prompt.
# Prevents oversized prompts when documents are large.
_MAX_CONTEXT_CHARS = 4000


class ChatTurnError(RuntimeError):
    """A chat turn failed inside the shared tool loop."""


@click.command()
@click.argument("message", required=False)
@click.option("--context", "-c", "context_id", help="Node or document ID to use as context")
@click.option("--source", "-s", "sources", multiple=True, help="Scope to source ID (repeatable)")
@click.option(
    "--tag",
    "-t",
    "tags",
    multiple=True,
    help="Scope to all sources with this tag; repeat it to add more (repeatable)",
)
@click.option("--system", "-S", help="Custom system prompt")
@click.option("--database", "-d", default="default", help="Database name")
def chat(
    message: str | None,
    context_id: str | None,
    sources: tuple[str, ...],
    tags: tuple[str, ...],
    system: str | None,
    database: str,
) -> None:
    """Chat with the AI using your knowledge graph.

    \x08
    If MESSAGE is provided, send it as a single message.
    If MESSAGE is omitted, enter interactive chat mode.

    The LLM automatically uses tools to search nodes, get relationships,
    and query the knowledge graph — just like the web UI.

    \x08
    Scope chat to specific sources or tags:
        chaoscypher chat --source src-123 "Summarize this document"
        chaoscypher chat --tag research --tag notes "Compare topics"

    \x08
    Example:
        chaoscypher chat "What nodes are in the graph?"
        chaoscypher chat --context node-123 "Explain this"
        chaoscypher chat --system "Be brief" "Who is the most connected node?"
        chaoscypher chat  # Interactive mode
    """
    try:
        ctx = get_context(database_name=database)

        # Check LLM availability
        if not ctx.has_llm:
            console.print(
                Panel(
                    "[yellow]LLM Not Available[/yellow]\n\n"
                    "Chat requires an LLM provider.\n\n"
                    "To enable:\n"
                    "  1. Install Ollama: https://ollama.ai\n"
                    "  2. Start Ollama: ollama serve\n"
                    "  3. Pull a model: ollama pull llama3.2\n\n"
                    "Or configure OpenAI/Anthropic/Gemini via:\n"
                    "  chaoscypher config set llm.chat_provider openai",
                    title="LLM Required",
                    border_style="yellow",
                )
            )
            sys.exit(1)

        # Resolve source scope from --source and --tag flags
        source_ids = _resolve_source_scope(ctx, sources, tags)

        # Build context from node if provided
        context_text = None
        if context_id:
            context_text = _get_context_text(ctx, context_id)
            if context_text:
                console.print(f"[dim]Using context from: {escape(context_id)}[/dim]\n")
            else:
                console.print(
                    f"[yellow]Warning:[/yellow] Could not find context: {escape(context_id)}"
                )

        # Resolve source names for the scope note
        source_names = _get_source_names(ctx, source_ids) if source_ids else None

        # Build the opening messages and tools
        opening = _build_opening(context_text, system, source_names=source_names)
        chat_provider, tool_executor, tools = _create_tool_infrastructure(
            ctx, source_ids=source_ids
        )

        # One event loop for the whole session: the factory-cached streaming
        # providers hold async HTTP clients whose connection pools are bound
        # to the loop they first ran on — a fresh loop per turn breaks them
        # with "Event loop is closed" (same rationale as
        # CLISourceProcessingService._run_async).
        loop = asyncio.new_event_loop()
        try:
            if message:
                _send_message(ctx, message, opening, chat_provider, tools, tool_executor, loop)
            else:
                _interactive_chat(
                    ctx,
                    opening,
                    chat_provider,
                    tools,
                    tool_executor,
                    loop,
                    source_ids=source_ids,
                )
        finally:
            _close_loop(loop)

    except KeyboardInterrupt:
        console.print("\n[dim]Chat ended.[/dim]")
    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)


def _resolve_source_scope(
    ctx: Any,
    sources: tuple[str, ...],
    tags: tuple[str, ...],
) -> list[str] | None:
    """Resolve --source and --tag flags into a list of source IDs.

    ``--tag`` values are tag *names* (the storage lookup wants tag IDs), so
    they are resolved against the database's tag list first; raw tag IDs are
    accepted too. Unknown tags abort instead of silently widening the scope
    to everything.

    Args:
        ctx: CLI context
        sources: Source IDs from --source flags
        tags: Tag names (or IDs) from --tag flags

    Returns:
        List of source IDs or None if no scope
    """
    source_ids = list(sources)

    if tags:
        tag_ids = _resolve_tag_ids(ctx, tags)
        tag_source_ids = ctx.storage_adapter.get_source_ids_by_tag_ids(tag_ids, ctx.database_name)
        if not tag_source_ids and not source_ids:
            console.print(
                "[red]Error:[/red] No sources carry the requested tag(s); "
                "refusing to chat unscoped."
            )
            sys.exit(1)
        if not tag_source_ids:
            console.print(
                "[yellow]Warning:[/yellow] No sources carry the requested "
                "tag(s); using --source scope only."
            )
        source_ids = list(set(source_ids + tag_source_ids))

    if not source_ids:
        return None

    console.print(f"[dim]Scoped to {len(source_ids)} source(s)[/dim]")
    return source_ids


def _resolve_tag_ids(ctx: Any, tags: tuple[str, ...]) -> list[str]:
    """Resolve --tag values (names, or raw IDs) to tag IDs.

    Names go through the tag rule's lookup (``find_tags``), so ``Research``
    finds ``research``. A value that names no tag, or that the rule refuses,
    is tried as a raw tag ID. Exits with an error listing the available tags
    when a value is neither.

    Args:
        ctx: CLI context
        tags: Tag names or IDs from --tag flags

    Returns:
        List of tag IDs
    """
    from chaoscypher_core.services.sources.tags import find_tags

    storage = ctx.storage_adapter
    found, not_named = find_tags(storage, ctx.database_name, list(tags))
    resolved = [tag["id"] for tag in found]
    unknown: list[str] = []
    for value in not_named:
        if storage.get_tag(value, ctx.database_name) is not None:
            resolved.append(value)
        else:
            unknown.append(value)

    if unknown:
        console.print(f"[red]Error:[/red] Unknown tag(s): {escape(', '.join(unknown))}")
        console.print(f"[dim]{escape(_available_tags_hint(ctx))}[/dim]")
        sys.exit(1)
    return resolved


def _available_tags_hint(ctx: Any) -> str:
    """The line listing the database's tags, shown after an unknown ``--tag``."""
    names = sorted(tag["name"] for tag in ctx.storage_adapter.list_tags(ctx.database_name))
    if not names:
        return "No tags exist in this database."
    return f"Available tags: {', '.join(names)}"


def _get_source_names(ctx: Any, source_ids: list[str]) -> list[str]:
    """Get display names for source IDs.

    Args:
        ctx: CLI context
        source_ids: Source IDs to look up

    Returns:
        List of source names/titles
    """
    names = []
    for sid in source_ids:
        source = ctx.storage_adapter.get_source(sid, ctx.database_name)
        if source:
            names.append(source.get("title") or source.get("filename") or sid)
        else:
            names.append(sid)
    return names


def _get_context_text(ctx: Any, context_id: str) -> str | None:
    """Get text content from a node or document.

    Args:
        ctx: CLI context
        context_id: Node ID or document ID

    Returns:
        Context text or None
    """
    # Try to get from graph nodes
    try:
        node = ctx.node_service.get_node(context_id)
        if node:
            parts = []
            if node.get("name"):
                parts.append(f"Name: {node['name']}")
            if node.get("description"):
                parts.append(f"Description: {node['description']}")
            if node.get("properties"):
                parts.append(f"Properties: {node['properties']}")
            return "\n".join(parts)
    except Exception:
        logger.debug("context_node_lookup_failed", context_id=context_id)

    # Try to get from source_processing files
    try:
        file_record = ctx.storage_adapter.get_file(context_id, ctx.database_name)
        if file_record:
            chunks = ctx.storage_adapter.list_chunks(
                ctx.database_name, source_id=context_id, include_content=True
            )
            if chunks:
                return "\n\n".join(c.get("content", "") for c in chunks[:5])
    except Exception:
        logger.debug("context_file_lookup_failed", context_id=context_id)

    return None


def _build_opening(
    context_text: str | None = None,
    custom: str | None = None,
    source_names: list[str] | None = None,
) -> tuple[str, list[str]]:
    """Build what every conversation of this session starts with.

    The system prompt holds only our own words or the user's ``--system`` text.
    Document text and document names go in notes for the user's first message.

    Args:
        context_text: Optional context text to include
        custom: Optional custom system prompt to use instead of the default
        source_names: Optional list of source names for scope info

    Returns:
        The system prompt, and one note per kind of outside text
    """
    from chaoscypher_core.services.chat.engine.constants import SYSTEM_PROMPT
    from chaoscypher_core.services.chat.engine.outside_text import outside_note

    system_prompt = custom or SYSTEM_PROMPT
    notes: list[str] = []
    if context_text:
        notes.append(
            outside_note(
                "Text from the graph entry or document the user chose as context.",
                context_text[:_MAX_CONTEXT_CHARS],
            )
        )
    if source_names:
        system_prompt += (
            "\n\nSOURCE SCOPE\n"
            "This conversation is scoped to a set of sources, named in a note at the top of the "
            "user's first message. "
            "Only use information from these sources when answering."
        )
        notes.append(
            outside_note(
                "The names of the sources this conversation is limited to.",
                "\n".join(f"- {' '.join(name.split())}" for name in source_names),
            )
        )
    return system_prompt, notes


def _create_tool_infrastructure(
    ctx: Any,
    source_ids: list[str] | None = None,
) -> tuple[Any, Any, list[dict[str, Any]]]:
    """Create the streaming chat provider, tool executor, and tool schemas.

    Routes through the same ``setup_chat_providers`` the web worker uses, so
    the CLI consumes the chunk-dict streaming protocol the shared loop expects.

    Args:
        ctx: CLI context
        source_ids: Optional source scope filter

    Returns:
        Tuple of (chat_provider, tool_executor, tools)
    """
    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.services.workflows.tools.engine.chat_callbacks import (
        provider_chat_callback,
    )
    from chaoscypher_core.streaming.chat import setup_chat_providers
    from chaoscypher_core.streaming.chat.metering import MeteredProvider

    settings = get_settings()

    # Tool LLM callbacks (e.g. the summarize tool) call the provider
    # directly — the CLI has no queue to route through. Their calls are
    # checked and counted like the turn's.
    llm_provider = ctx.llm_provider
    if llm_provider:
        llm_provider = MeteredProvider(
            llm_provider, partial(_record_call_spend, ctx), _make_spend_guard(ctx)
        )

    chat_provider, tool_executor, tools = setup_chat_providers(
        settings,
        ctx.graph_repository,
        ctx.search_repository,
        chat_id="cli",
        indexing_manager=ctx.storage_adapter,
        source_ids=source_ids,
        source_storage=ctx.storage_adapter,
        llm_chat_callback_override=provider_chat_callback(llm_provider) if llm_provider else None,
        # the context's provider: None with vector search off (keyword-only search tools)
        embedding_provider=ctx.embedding_service,
    )
    return chat_provider, tool_executor, tools


async def _run_chat_turn(
    ctx: Any,
    chat_provider: Any,
    tool_executor: Any,
    tools: list[dict[str, Any]],
    messages: list[dict[str, Any]],
) -> str:
    """Run one chat turn through the shared chat tool loop.

    Streams text and tool activity to the console via RichConsoleSink and
    prompts interactively for gated tool calls (tool_approval modes). The
    CLI thereby gets the same protections as web chat: prompt-budget
    compaction, truncation warnings, duplicate-call filtering, the
    forced-final-answer recovery, and (via ``spend_guard``) the daily LLM
    spend cap shared with the worker and extraction paths.

    Args:
        ctx: CLI context (spend-cap enforcement and recording).
        chat_provider: Streaming chat provider (chunk-dict protocol).
        tool_executor: ToolExecutorService for executing tool calls.
        tools: Tool schemas in OpenAI function calling format.
        messages: Conversation messages (mutated in place).

    Returns:
        Final assistant text content (already displayed to console).

    Raises:
        ChatTurnError: The loop reported an error for this turn.
    """
    from chaoscypher_cli.commands.chat_loop_adapter import (
        CliMessageBuilder,
        PromptApprovalBroker,
        RichConsoleSink,
    )
    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.streaming.chat.loop import ChatLoopDeps, run_chat_tool_loop

    settings = get_settings()
    sink = RichConsoleSink(console, messages, mutating_tools=settings.chat.mutating_tools)
    deps = ChatLoopDeps(
        chat_id="cli",
        provider=chat_provider,
        tool_executor=tool_executor,
        chat_service=CliMessageBuilder(),
        settings=settings,
        sink=sink,
        approval=PromptApprovalBroker(console),
        tools=tools,
        spend_guard=_make_spend_guard(ctx),
        spend_record=partial(_record_call_spend, ctx),
    )
    result = await run_chat_tool_loop(messages, deps)
    sink.finish()

    if result.error_occurred:
        msg = f"The chat turn failed during {result.error_stage or 'chat'} (see output above)."
        raise ChatTurnError(msg)
    return result.content


def _make_spend_guard(ctx: Any) -> Any:
    """Build the loop's spend guard from the CLI context.

    Mirrors the worker's chat handler: only the per-day cap applies (chat is
    not tied to a source). The counter is persisted per-database in app.db,
    so CLI chat shares the same daily ledger as extraction and web chat.

    Args:
        ctx: CLI context

    Returns:
        Async callable raising when the daily cap is reached.
    """
    from chaoscypher_core.services.llm.spend import get_llm_spend_tracker

    async def _spend_guard() -> None:
        """Raise when this database's daily LLM spend cap is already reached."""
        # Synchronous SQLite read; brief enough for the single-user CLI loop
        # (same in-loop usage as CLISourceProcessingService extraction).
        get_llm_spend_tracker().check_and_raise(
            None,
            ctx.settings,
            adapter=ctx.storage_adapter,
            database_name=ctx.database_name,
        )

    return _spend_guard


async def _record_call_spend(ctx: Any, tokens: int) -> None:
    """Record one model call of the turn against the persisted daily cap.

    The loop calls this as each call ends (finished, failed or stopped), the
    way the worker's background chat does.

    Args:
        ctx: CLI context
        tokens: The call's tokens (the provider's count, or an estimate)
    """
    from chaoscypher_core.services.llm.spend import get_llm_spend_tracker

    get_llm_spend_tracker().record(
        None,
        tokens,
        adapter=ctx.storage_adapter,
        database_name=ctx.database_name,
    )


# Matches [[node:ID|Label]] and [[edge:ID|Label]] entity references
_ENTITY_REF_RE = re.compile(
    r"\[\[(node|edge)[_:\-./\s][a-zA-Z_]*[a-f0-9-]+\|([^\]]+)\]\]",
    re.IGNORECASE,
)

# Matches [[cite:ALIAS_OR_ID:Sn|label]] chunk citations. The ID group
# mirrors core CHUNK_CITATION_PATTERN: hex UUIDs, C-aliases, and prefixed
# lexicon-import ids (chunk_<hex>) — never arbitrary letter junk.
_CITE_RE = re.compile(
    r"\[\[cite:((?:[a-z]+_)?[a-f0-9-]+)[:#](S\d+(?:[,;]\s*S\d+)*)(?:\|([^\]]+))?\]\]",
    re.IGNORECASE,
)

# Matches ANY [[cite:...]] marker — used to hide malformed ones the strict
# pattern can't render (e.g. mixed refs like [[cite:C1:S15,C17|f]])
_LOOSE_CITE_RE = re.compile(r"\[\[cite:[^\]]*\]\]", re.IGNORECASE)


def _build_citation_data(
    messages: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Build mapping from chunk aliases to chunk data for citation resolution.

    Extracts chunk alias, original content, sentence offsets, and filename
    from tool result messages so citations can be resolved during streaming.

    Args:
        messages: Conversation messages including tool results.

    Returns:
        Mapping of alias (e.g. "C0") to chunk data dict.
    """
    citation_data: dict[str, dict[str, Any]] = {}
    for msg in messages:
        if msg.get("role") != "tool":
            continue
        content = msg.get("content")
        if not content:
            continue
        try:
            data = json.loads(content) if isinstance(content, str) else content
        except json.JSONDecodeError, TypeError:
            continue
        if not isinstance(data, dict):
            continue
        for key in ("chunks", "related_chunks"):
            chunk_list = data.get(key)
            if not isinstance(chunk_list, list):
                continue
            for chunk in chunk_list:
                if not isinstance(chunk, dict) or "chunk_alias" not in chunk:
                    continue
                alias = chunk["chunk_alias"].upper()
                meta = chunk.get("chunk_metadata") or {}
                entry = {
                    "original_content": chunk.get("original_content", ""),
                    "sentence_offsets": meta.get("sentence_offsets", [])
                    if isinstance(meta, dict)
                    else [],
                    "filename": chunk.get("filename", "source"),
                }
                citation_data[alias] = entry
                # Also key by the real chunk id so markers that already carry
                # a uuid / prefixed id (rather than a C-alias) resolve too.
                chunk_id = chunk.get("chunk_id")
                if chunk_id:
                    citation_data[chunk_id] = entry
    return citation_data


def _resolve_citation_text(
    alias: str,
    sentence_refs: str,
    citation_data: dict[str, dict[str, Any]],
) -> tuple[str | None, str]:
    """Resolve a citation alias and sentence refs to actual text.

    Args:
        alias: Chunk alias (e.g. "C0") or UUID.
        sentence_refs: Comma-separated sentence refs like "S1,S3".
        citation_data: Chunk alias → data mapping.

    Returns:
        Tuple of (sentence_text or None, filename).
    """
    # Aliases are stored uppercased (C0, C1, …); real chunk ids (uuid or
    # prefixed chunk_<hex>) are stored verbatim — try both spellings.
    chunk = citation_data.get(alias.upper()) or citation_data.get(alias)
    if not chunk:
        return None, "source"

    filename = without_controls(str(chunk.get("filename") or "source"))
    offsets = chunk.get("sentence_offsets", [])
    original = chunk.get("original_content", "")
    if not (offsets and original):
        return None, filename

    indices = [int(s) - 1 for s in re.findall(r"S(\d+)", sentence_refs, re.IGNORECASE)]
    sentences = [
        original[offsets[idx]["start"] : offsets[idx]["end"]]
        for idx in indices
        if 0 <= idx < len(offsets)
    ]
    return (without_controls(" ".join(sentences)) if sentences else None), filename


class _StreamWriter:
    """Streaming text writer that transforms references in real-time.

    Buffers text only when a potential ``[[`` reference is detected.
    Entity references become bold labels; chunk citations are resolved
    to sentence text and rendered as terminal blockquotes.
    """

    def __init__(
        self,
        citation_data: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """Initialize with an optional citation lookup table."""
        self._buffer = ""
        self._citation_data = citation_data or {}

    def write(self, delta: str) -> None:
        """Write a text delta, transforming references.

        Args:
            delta: Text chunk from the LLM stream
        """
        # the model's escape sequences could hide or cut what is printed after them
        self._buffer += without_controls(delta)
        self._flush_safe()

    def close(self) -> None:
        """Flush any remaining buffered text."""
        if self._buffer:
            _write_raw(self._transform(self._buffer))
            self._buffer = ""

    def _flush_safe(self) -> None:
        """Flush text that can't be part of an incomplete reference."""
        last_open = self._buffer.rfind("[[")
        if last_open != -1 and "]]" not in self._buffer[last_open:]:
            safe = self._buffer[:last_open]
            if safe:
                _write_raw(self._transform(safe))
            self._buffer = self._buffer[last_open:]
        else:
            _write_raw(self._transform(self._buffer))
            self._buffer = ""

    def _transform(self, text: str) -> str:
        """Transform entity references and citations in text.

        Args:
            text: Text potentially containing references

        Returns:
            Text with references replaced
        """
        if "[[" not in text:
            return text
        return _transform_entity_refs(self._transform_citations(text))

    def _transform_citations(self, text: str) -> str:
        """Replace citation markers with resolved sentence text.

        Args:
            text: Text potentially containing [[cite:...]] markers

        Returns:
            Text with citations resolved to blockquotes or labels
        """
        if "[[cite:" not in text.lower():
            return text

        def _replace(match: re.Match[str]) -> str:
            alias = match.group(1)
            sentence_refs = match.group(2)
            label = match.group(3) or "source"

            sentence_text, filename = _resolve_citation_text(
                alias, sentence_refs, self._citation_data
            )
            if not sentence_text:
                # Can't resolve — show filename reference
                if console.is_terminal:
                    return f"\033[2m[{label}]\033[0m"
                return f"[{label}]"

            # Render as a terminal blockquote
            display_label = label if label != "source" else filename
            if console.is_terminal:
                lines = ["\n"]
                lines.extend(
                    f"\033[2;3m  \u2502 {line}\033[0m\n" for line in sentence_text.split("\n")
                )
                lines.append(f"\033[2m  \u2514\u2500 {display_label}\033[0m\n")
                return "".join(lines)
            lines = ["\n"]
            for line in sentence_text.split("\n"):
                lines.append(f"  | {line}\n")
            lines.append(f"  -- {display_label}\n")
            return "".join(lines)

        transformed = _CITE_RE.sub(_replace, text)
        # Hide malformed markers the strict pattern can't parse (mixed refs
        # like [[cite:C1:S15,C17|f]]) instead of printing them raw.
        return _LOOSE_CITE_RE.sub("", transformed)


def _transform_entity_refs(text: str) -> str:
    r"""Replace entity references with bold labels.

    ``[[node:node_abc123|Pierre]]`` becomes ``\\033[1mPierre\\033[0m``.

    Args:
        text: Text potentially containing entity references

    Returns:
        Text with references replaced
    """
    if console.is_terminal:
        return _ENTITY_REF_RE.sub(lambda m: f"\033[1m{m.group(2)}\033[0m", text)
    return _ENTITY_REF_RE.sub(lambda m: m.group(2), text)


def _write_raw(text: str) -> None:
    """Write raw text to console output without Rich formatting.

    Args:
        text: Text to write
    """
    console.file.write(text)
    console.file.flush()


def _summarize_args(args: dict) -> tuple[str, bool]:
    """Summarize tool call arguments for display.

    Args:
        args: Tool call arguments dict

    Returns:
        Short summary string, and whether it leaves something out
    """
    parts = []
    shortened = len(args) > 3
    for key, value in list(args.items())[:3]:
        v = str(value)
        if len(v) > 40:
            v = v[:37] + "..."
            shortened = True
        parts.append(f"{key}={v}")
    if len(args) > 3:
        parts.append("...")
    return ", ".join(parts), shortened


def _close_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Cancel pending tasks and close the session event loop.

    Args:
        loop: The chat session's event loop
    """
    try:
        cancel_pending_tasks(loop)
        run_to_completion(loop, loop.shutdown_asyncgens())
    except Exception:
        logger.debug("chat_loop_close_failed", exc_info=True)
    finally:
        loop.close()


def _send_message(
    ctx: Any,
    message: str,
    opening: tuple[str, list[str]],
    chat_provider: Any,
    tools: list[Any],
    tool_executor: Any,
    loop: asyncio.AbstractEventLoop,
) -> None:
    """Send a single message and display the response.

    Args:
        ctx: CLI context
        message: User message
        opening: The system prompt, and the notes for the first user message
        chat_provider: Streaming chat provider
        tools: Tool schemas
        tool_executor: ToolExecutorService instance
        loop: Session event loop

    Raises:
        ChatTurnError: The turn errored (caller exits non-zero).
    """
    from chaoscypher_core.services.chat.engine.outside_text import with_notes

    system_prompt, notes = opening
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": with_notes(notes, message)},
    ]

    loop.run_until_complete(_run_chat_turn(ctx, chat_provider, tool_executor, tools, messages))


def _interactive_chat(
    ctx: Any,
    opening: tuple[str, list[str]],
    chat_provider: Any,
    tools: list[Any],
    tool_executor: Any,
    loop: asyncio.AbstractEventLoop,
    source_ids: list[str] | None = None,
) -> None:
    """Run an interactive chat session.

    Args:
        ctx: CLI context
        opening: The system prompt, and the notes for the first user message
        chat_provider: Streaming chat provider
        tools: Tool schemas
        tool_executor: ToolExecutorService instance
        loop: Session event loop (reused across turns)
        source_ids: Optional source scope filter
    """
    from chaoscypher_core.services.chat.engine.outside_text import with_notes
    from chaoscypher_core.streaming.chat.messages import without_our_line

    scope_hint = ""
    if source_ids:
        scope_hint = "\nType '/scope' to view current source scope.\n"

    console.print(
        Panel(
            "[bold]Interactive Chat Mode[/bold]\n\n"
            "Type your messages and press Enter to send.\n"
            "Type 'exit' or 'quit' to end the chat.\n"
            f"Type 'clear' to start a new conversation.{scope_hint}",
            title="Chaos Cypher Chat",
            border_style="cyan",
        )
    )

    system_prompt, notes = opening
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]

    while True:
        try:
            user_input = Prompt.ask("\n[bold cyan]You[/bold cyan]")

            if not user_input.strip():
                continue

            if user_input.lower() in ("exit", "quit", "q"):
                console.print("[dim]Goodbye![/dim]")
                break

            if user_input.lower() == "clear":
                messages = [{"role": "system", "content": system_prompt}]
                console.print("[dim]Conversation cleared.[/dim]")
                continue

            if user_input.lower() == "/scope":
                if source_ids:
                    names = _get_source_names(ctx, source_ids)
                    console.print("\n[dim]Current scope:[/dim]")
                    for name in names:
                        console.print(f"  [dim]- {escape(name)}[/dim]")
                else:
                    console.print("[dim]No source scope — all sources accessible.[/dim]")
                continue

            if user_input.lower() == "help":
                scope_help = "  /scope - Show current source scope\n" if source_ids else ""
                console.print(
                    "\n[dim]Commands:[/dim]\n"
                    "  exit, quit, q - End the chat\n"
                    "  clear - Start a new conversation\n"
                    f"{scope_help}"
                    "  help - Show this help message\n"
                )
                continue

            # Add user message; the first of a conversation carries the notes
            content = with_notes(notes if len(messages) == 1 else [], user_input)
            messages.append({"role": "user", "content": content})

            # Get response with tool calling
            console.print("\n[bold green]Assistant[/bold green]")

            content = loop.run_until_complete(
                _run_chat_turn(ctx, chat_provider, tool_executor, tools, messages)
            )

            # Add assistant message to history (without tool call details); our own
            # line about an answer that was not written is not for the model
            if written := without_our_line(content):
                messages.append({"role": "assistant", "content": written})

        except KeyboardInterrupt:
            console.print("\n[dim]Chat ended.[/dim]")
            break
        except Exception as e:
            print_caught_error(e, console=console)
            continue
