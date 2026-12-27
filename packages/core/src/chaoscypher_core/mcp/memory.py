# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The memory tools' handlers: ``remember``, ``recall``, ``list_memories``, ``digest``.

A memory is the import pipeline run on one text: a source of type ``memory`` carrying who
said it, in which scope and from when, chunked, indexed and extracted with the KNOWN
ENTITIES list seeded from the graph, so its "Pierre" lands on the Pierre node. The answer
is plain text sized for a small model: what was remembered, what it linked, the facts.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import structlog
from mcp.types import CallToolResult, TextContent

from chaoscypher_core.adapters.sqlite.repos import memory_audit
from chaoscypher_core.adapters.sqlite.repos.memory_audit import count_forgotten
from chaoscypher_core.mcp.memory_erase import COPIES_STAY, erase_cached, left_lines
from chaoscypher_core.mcp.memory_link import (
    LinkOutcome,
    LinkView,
    MemoryLinker,
    configured_memory_packs,
    link_repository,
    link_view,
    new_claim_token,
)
from chaoscypher_core.mcp.memory_relink import not_linked_line
from chaoscypher_core.mcp.memory_seed import (
    memory_rows,
    node_by_label,
    readable_rows,
)
from chaoscypher_core.mcp.provenance import GraphProvenance
from chaoscypher_core.mcp.secrets import looks_like_secret
from chaoscypher_core.models import (
    MEMORY_SOURCE_TYPE,
    MemoryLinkState,
    is_memory_source,
    scope_name,
)
from chaoscypher_core.policy import (
    MEMORY_INSTRUCTION_LINE_MAX_LENGTH,
    MEMORY_INSTRUCTION_LINES_MAX,
)
from chaoscypher_core.services.graph.memory.supersession import (
    edges_at,
    recompute_single_valued,
    single_valued_of_packs,
    single_valued_pairs,
    subjects_of,
)
from chaoscypher_core.services.sources.engine.extraction.domains.packs import packs_choice
from chaoscypher_core.services.workflows.tools.engine.memory_render import (
    EMPTY_RECALL,
    INDENT,
    PASSAGE_LIMIT,
    SENTENCE_CHARS,
    Provenance,
    cut_on_word,
    cut_to_budget,
    fact_line,
    render_recall,
    tag,
)
from chaoscypher_core.utils.id import generate_hex_id
from chaoscypher_core.utils.logging.privacy import log_failure, private_text
from chaoscypher_core.utils.retry import is_sqlite_lock_error
from chaoscypher_core.utils.tool_failure import discard_failed_work, tool_failure


if TYPE_CHECKING:
    from chaoscypher_core.bootstrap import Engine
    from chaoscypher_core.models import Edge, SourceDeletion
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol
    from chaoscypher_core.services.workflows.tools.engine.executor import ToolExecutorService
    from chaoscypher_core.settings import EngineSettings

logger = structlog.get_logger(__name__)

# The status copy (spec 2026-10-24 § 4.3, D19): this module owns it, verbatim.
NO_FACTS = "Linked: none (no facts found; the text is kept as a note)"
TIMED_OUT_LINE = "Not linked yet: the model did not answer in time. Kept as a note; it links later."
FAILED_LINE = "Not linked yet: the model failed. Kept as a note; it links later."
NO_MODEL_LINE = (
    "Not linked yet: no extraction model is set up. Kept as a note; it links once one is."
)
UNINDEXED_LINE = "Not indexed yet: storing its text stopped partway. Kept; recall may miss it until it links later."
"""``remember``'s line when the row was written and its chunks were not, twice over."""
LATER_LINE = "Not linked yet: linking runs later. Kept as a note."
"""``remember``'s line when ``mcp.memory.link_on_remember`` is off: stored, left pending."""
NOT_STORED = "Not stored: the database is busy. Try again."
GONE_LINE = "Forgotten before it was linked."


def _session(engine: Engine) -> Any:
    """The engine's open storage session (the audit rows live beside the sources)."""
    session = engine.storage_adapter.session
    if session is None:
        msg = "the engine's storage is not connected"
        raise RuntimeError(msg)
    return session


def text_answer(text: str, *, error: bool = False) -> CallToolResult:
    """One text block as the tool result, flagged as an error when ``error``."""
    return CallToolResult(content=[TextContent(type="text", text=text)], isError=error)


def _parse_date(value: str | None) -> date | None:
    """A ``YYYY-MM-DD`` date; None for empty; ValueError for anything else."""
    if not value:
        return None
    return date.fromisoformat(value)


SCOPES_REFUSED = "scope must be a list of scope names, at least one"
SCOPE_REFUSED = "scope must be a scope name (a string)"


def parse_scopes(args: Mapping[str, Any]) -> frozenset[str] | None | str:
    """A tool's ``scope`` list: the scopes it reads, None (omitted) for every scope, or the refusal.

    The one reading of the argument (``recall``, ``list_memories``, ``digest``, ``facts``, ``forget``):
    a list of names, each matched exactly, the memories of any of them read together. A
    scope only ever narrows: an empty list, a blank name or a bare string is refused
    (:data:`SCOPES_REFUSED`), never read as every scope.
    """
    value = args.get("scope")
    if value is None:
        return None
    if not isinstance(value, list) or not value:
        return SCOPES_REFUSED
    names = [scope_name(v) for v in value]
    if any(name is None for name in names):
        return SCOPES_REFUSED
    return frozenset(n for n in names if n is not None)  # as remember filed them (scope_name)


def remembered_line(by: str, valid_from: date, text: str, handle: str) -> str:
    """The receipt's first line: ``Remembered [by DATE] "TEXT" (memory HANDLE)``.

    ``handle`` is the memory's forget handle (:func:`memory_handle` over every memory), so
    the caller can forget or replace what it just stored; ``facts`` notes handles the same way.
    """
    quoted = cut_on_word(text, SENTENCE_CHARS)
    return f'Remembered [{by} {valid_from.isoformat()}] "{quoted}" (memory {handle})'


BOTH_KEPT = "Both kept."


def _read_with(engine: Engine, source_id: str) -> frozenset[str]:
    """The memories ``remember``'s answer may quote beside the one it stored.

    The enabled ones, and with a scope only that scope's: a caller filing under one scope
    learns nothing another scope's memories say.
    """
    rows = readable_rows(memory_rows(engine))
    scope = next((r.get("memory_scope") for r in rows if r["id"] == source_id), None)
    return frozenset(r["id"] for r in rows if scope is None or r.get("memory_scope") == scope)


def _shared_end(edge: Edge, other: Edge) -> str | None:
    """The subject two facts of one label share: the source, or either end of a symmetric label."""
    if edge.label != other.label:
        return None
    ends = subjects_of(other)
    return next((node_id for node_id in subjects_of(edge) if node_id in ends), None)


def _object_of(edge: Edge, subject_id: str) -> str:
    """The end of ``edge`` that is not ``subject_id``."""
    return edge.target_node_id if edge.source_node_id == subject_id else edge.source_node_id


def changed_lines(engine: Engine, source_id: str) -> list[str]:
    """``Changed:`` per fact the memory closed, ``Noted:`` per fact of its own it closed as older.

    Spec decision 6's exact copy: ``->`` is the one arrow in a memory tool's output. Only
    facts the memories of :func:`_read_with` state are named, with those memories' ``by``
    and dates: a fact of another scope, or of a switched-off memory, is closed without a word.
    """
    graph = engine.graph_repository
    read = _read_with(engine, source_id)
    prov = GraphProvenance(engine, only=read)
    labels: dict[str, str] = {}

    def label_of(node_id: str) -> str:
        if node_id not in labels:
            labels[node_id] = _label(graph, node_id)
        return labels[node_id]

    def readable(edge: Edge) -> bool:
        return not read.isdisjoint(graph.edge_members(edge.id))

    def dated(edge: Edge) -> str:
        """The fact's ``[by DATE]``, without its closing date: the line says what replaced it."""
        p = prov.for_edge(edge.id)
        return tag(memory_provenance(by=p.by, valid_from=p.valid_from))

    own = graph.memory_source_fields([source_id]).get(source_id, {})
    # this memory's own statement, whatever the fact's earliest date (a restated fact)
    new_tag = tag(memory_provenance(by=own.get("memory_by"), valid_from=own.get("valid_from")))
    stated = [e for eid in graph.member_edge_ids(source_id) if (e := graph.get_edge(eid))]
    lines: list[str] = []
    for closed in filter(readable, graph.edges_closed_by(source_id)):
        found = next(
            ((s, e) for e in stated if e.valid_to is None and (s := _shared_end(closed, e))), None
        )
        if found is None:
            continue
        subject, new = found
        lines.append(
            f"Changed: {label_of(subject)} {closed.label} "
            f"{label_of(_object_of(closed, subject))} {dated(closed)} -> "
            f"{label_of(_object_of(new, subject))} {new_tag}. {BOTH_KEPT}"
        )
    for edge in stated:
        if edge.valid_to is None or edge.closed_by_source_id == source_id:
            continue
        found = next(
            (
                (subject, e)
                for subject in subjects_of(edge)
                for e in edges_at(graph, subject, edge.label)
                if e.id != edge.id and e.valid_to is None and readable(e)
            ),
            None,
        )
        if found is None:
            continue
        subject, newer = found
        lines.append(
            f"Noted: {label_of(subject)} {edge.label} {label_of(_object_of(edge, subject))} "
            f"{dated(edge)} is older than {label_of(_object_of(newer, subject))} "
            f"{tag(prov.for_edge(newer.id))}; kept as history."
        )
    return lines


def linked_lines(engine: Engine, source_id: str) -> list[str]:
    """``Linked:`` (the nodes the memory attests) and ``Facts:`` (its edges), or :data:`NO_FACTS`."""
    graph = engine.graph_repository
    nodes = graph.get_nodes_batch(graph.member_node_ids(source_id), include_embedding=False)
    if not nodes:
        return [NO_FACTS]
    labels = {n.id: n.label for n in nodes}
    lines = ["Linked: " + ", ".join(f"{n.label} ({n.entity_type or 'Entity'})" for n in nodes)]
    for edge_id in graph.member_edge_ids(source_id):
        edge = graph.get_edge(edge_id)
        if edge is None:
            continue
        subject = labels.get(edge.source_node_id) or _label(graph, edge.source_node_id)
        obj = labels.get(edge.target_node_id) or _label(graph, edge.target_node_id)
        lines.append(f"Facts: {subject} {edge.label} {obj}")
    return lines


def _label(graph: Any, node_id: str) -> str:
    """A node's label, else its id when the node is gone."""
    node = graph.get_node(node_id, include_embedding=False)
    return node.label if node is not None else node_id


@dataclass(frozen=True)
class MemoryArgs:
    """``remember``'s arguments, parsed and defaulted."""

    text: str
    by: str
    scope: str | None
    valid_from: date
    about: tuple[str, ...]
    instructions: tuple[str, ...] = ()


INSTRUCTIONS_REFUSED = "instructions must be a list of short lines"


def _instructions(value: object) -> tuple[str, ...] | None:
    """``remember``'s ``instructions``: the non-blank lines, ``()`` for none; None when malformed.

    Each line's whitespace, newlines included, is collapsed to single spaces, so a line stays
    one bullet of the prompt. More than :data:`MEMORY_INSTRUCTION_LINES_MAX` lines, or a line
    longer than :data:`MEMORY_INSTRUCTION_LINE_MAX_LENGTH` once collapsed, is malformed:
    refused whole, never cut.
    """
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    lines = tuple(" ".join(v.split()) for v in value)
    lines = tuple(line for line in lines if line)
    if len(lines) > MEMORY_INSTRUCTION_LINES_MAX or any(
        len(line) > MEMORY_INSTRUCTION_LINE_MAX_LENGTH for line in lines
    ):
        return None
    return lines


def parse_memory_args(args: dict[str, Any], settings: EngineSettings) -> MemoryArgs | str:
    """The parsed arguments, or the refusal text (a secret, a bad date, no text)."""
    text = str(args.get("text") or "").strip()
    if not text:
        return "text is required"
    kind = looks_like_secret(text) if settings.mcp.memory.secret_check else None
    if kind is not None:
        return f"Not stored: this looks like a {kind}. Memories never hold keys or passwords."
    try:
        valid_from = _parse_date(args.get("valid_from")) or datetime.now(UTC).date()
    except ValueError:
        return "valid_from must be YYYY-MM-DD"
    instructions = _instructions(args.get("instructions"))
    if instructions is None:
        return INSTRUCTIONS_REFUSED
    # an empty or blank scope is no scope (a model fills an optional argument with ""),
    # anything but a string is refused; a name keeps no outer spaces (scope_name)
    raw_scope = args.get("scope")
    if raw_scope is not None and not isinstance(raw_scope, str):
        return SCOPE_REFUSED
    scope = scope_name(raw_scope)
    return MemoryArgs(
        instructions=instructions,
        text=text,
        by=str(args.get("by") or settings.mcp.memory.default_by),
        scope=scope,
        valid_from=valid_from,
        about=tuple(a.strip() for a in str(args.get("about") or "").split(",") if a.strip()),
    )


def link_status_lines(engine: Engine, source_id: str, outcome: LinkOutcome) -> list[str]:
    """The lines after ``Remembered``: what the memory linked, or why it is not linked yet."""
    if outcome in (LinkOutcome.LINKED, LinkOutcome.ALREADY_LINKED):
        # linked_lines answers NO_FACTS for a memory that attests nothing
        return [*linked_lines(engine, source_id), *changed_lines(engine, source_id)]
    by_outcome = {
        LinkOutcome.LINKED_EMPTY: NO_FACTS,
        LinkOutcome.TIMED_OUT: TIMED_OUT_LINE,
        LinkOutcome.ELSEWHERE: TIMED_OUT_LINE,
        LinkOutcome.FAILED: FAILED_LINE,
        LinkOutcome.UNINDEXED: UNINDEXED_LINE,
        LinkOutcome.NO_MODEL: NO_MODEL_LINE,
        LinkOutcome.GONE: GONE_LINE,
    }
    return [by_outcome[outcome]]


def link_suffix(view: LinkView, attempts: int) -> str:
    """The end of a memory's ``list_memories`` line: its link state, nothing when linked."""
    if view is LinkView.FAILED:
        tries = "1 try" if attempts == 1 else f"{attempts} tries"
        return f" (not linked yet: the model failed, {tries})"
    return {
        LinkView.PENDING: " (not linked yet)",
        LinkView.LINKING: " (linking)",
        LinkView.INTERRUPTED: " (not linked yet: interrupted)",
        LinkView.NO_MODEL: " (not linked yet: no extraction model)",
        LinkView.LINKED_EMPTY: " (no facts found)",
        LinkView.LINKED: "",
    }[view]


def link_views(
    engine: Engine,
    *,
    source_ids: Collection[str] | None = None,
    scopes: frozenset[str] | None = None,
) -> dict[str, tuple[LinkView, int]]:
    """Each memory's link view and failed-attempt count, read on a fresh session."""
    now = datetime.now(UTC)
    rows = link_repository(engine).link_rows(
        engine.database_name, source_ids=source_ids, scopes=scopes
    )
    return {row.id: (link_view(row, now), row.recovery_attempts) for row in rows}


async def _store(
    engine: Engine, parsed: MemoryArgs, source_id: str, token: str
) -> Exception | None:
    """Store the memory, its row written already claimed by ``token``.

    Returns what stopped it when no row was written, None when one was.

    The claim keeps a relink off the row while it is stored: a relink in that window would
    chunk and index it alongside the store. The row carries the text (``full_text``), so a
    store that fails after the row is written is not lost: the link chunks it again from the
    kept text, or, with ``link_on_remember`` off, this does so at once, so recall finds the
    memory before any relink. It carries the packs too (``mcp.memory.packs`` now), so every link of it
    extracts with the same packs.
    """
    packs = configured_memory_packs(engine)
    claim: dict[str, Any] = {
        "memory_link_state": MemoryLinkState.LINKING.value,
        "memory_link_claim": token,
        "last_activity_at": datetime.now(UTC),
    }
    fields = {
        "forced_packs": list(packs),
        "memory_instructions": list(parsed.instructions) or None,
        "memory_about": list(parsed.about) or None,
        "memory_by": parsed.by,
        "memory_scope": parsed.scope,
        "valid_from": parsed.valid_from.isoformat(),
        "full_text": parsed.text,
        **claim,
    }
    try:
        await engine.process_document(
            parsed.text,
            source_id=source_id,
            filename=f"memory-{source_id[:8]}.txt",
            auto_confirm=True,
            forced_domain=packs_choice(packs),
            source_type=MEMORY_SOURCE_TYPE,
            source_fields=fields,
            extract=False,
        )
    except Exception as error:
        # what comes next reads and writes on the same session: never on what the failure left
        discard_failed_work(engine.graph_repository, engine.storage_adapter.session)
        if engine.storage_adapter.get_source(source_id, engine.database_name) is None:
            log_failure(logger, "memory_not_stored", error, source_id=source_id)
            return error
        log_failure(logger, "memory_store_incomplete", error, source_id=source_id)
        if not engine.settings.mcp.memory.link_on_remember:  # else the link chunks it next
            await _chunk_again(engine, source_id, parsed.text)
    return None


def _not_stored(error: Exception) -> str:
    """The answer when no row was written: only a busy database is told to try again.

    A fixed sentence either way: the error's own text may quote the memory.
    """
    return NOT_STORED if is_sqlite_lock_error(error) else str(tool_failure(error)["error"])


async def _chunk_again(engine: Engine, source_id: str, text: str) -> None:
    """Chunk a memory whose store failed partway once more; a failure is logged, never raised.

    The row keeps the text either way, and the next relink chunks it again.
    """
    try:
        await engine.chunk_and_index(source_id, text)
    except Exception as error:
        discard_failed_work(engine.graph_repository, engine.storage_adapter.session)
        log_failure(logger, "memory_not_searchable_yet", error, source_id=source_id)


async def _release_after_store(engine: Engine, source_id: str, token: str) -> None:
    """Release the store's claim to ``pending`` (link-later); a failure is logged, never raised.

    The memory is stored either way: its answer must still say so. An unreleased claim
    goes stale (``CLAIM_STALE_SECONDS``) and the next relink takes the row over.
    """
    try:
        await asyncio.to_thread(link_repository(engine).release, source_id, token)
    except Exception as error:
        log_failure(logger, "memory_claim_not_released", error, source_id=source_id)


async def handle_remember(
    engine: Engine, args: dict[str, Any], settings: EngineSettings, linker: MemoryLinker
) -> CallToolResult:
    """Store one memory, link it while the wait lasts, and answer with what it linked or why not.

    With ``mcp.memory.link_on_remember`` off the memory is stored pending and not linked
    here: ``chaoscypher memory relink`` (or the start-up sweep) links it later.
    """
    with private_text():  # a failure's log may quote the memory
        return await _remember(engine, args, settings, linker)


async def _remember(
    engine: Engine, args: dict[str, Any], settings: EngineSettings, linker: MemoryLinker
) -> CallToolResult:
    """:func:`handle_remember`'s body, run inside ``private_text()``."""
    parsed = parse_memory_args(args, settings)
    if isinstance(parsed, str):
        return text_answer(parsed, error=True)
    source_id = generate_hex_id()
    link_now = settings.mcp.memory.link_on_remember
    token = new_claim_token()
    try:
        failure = await _store(engine, parsed, source_id, token)
    finally:
        if not link_now:  # stored or not, the row (if any) goes back to pending for a relink
            await _release_after_store(engine, source_id, token)
    if failure is not None:
        return text_answer(_not_stored(failure), error=True)
    # over every memory of every scope, as forget resolves it: never ambiguous to forget,
    # and long enough to stay so while it is kept (REMEMBERED_HANDLE_MIN)
    ids = [r["id"] for r in memory_rows(engine)]
    handle = memory_handle(source_id, ids, minimum=REMEMBERED_HANDLE_MIN)
    first = remembered_line(parsed.by, parsed.valid_from, parsed.text, handle)
    if not link_now:  # link_on_remember off: a relink links it later
        return text_answer(cut_to_budget([first, LATER_LINE], settings.mcp.memory.result_chars))
    task = linker.spawn(source_id, token=token)
    try:
        outcome = await asyncio.wait_for(
            asyncio.shield(task), timeout=settings.mcp.memory.wait_seconds
        )
    except TimeoutError:
        logger.info("memory_still_linking", source_id=source_id)
        outcome = LinkOutcome.TIMED_OUT
    except Exception as error:
        # the row exists and keeps the text: never an error, or the agent stores it twice
        log_failure(logger, "memory_link_raised", error, source_id=source_id)
        outcome = LinkOutcome.FAILED
    lines = [first, *link_status_lines(engine, source_id, outcome)]
    return text_answer(cut_to_budget(lines, settings.mcp.memory.result_chars))


# ----------------------------------------------------------------------------
# recall, list_memories, digest
# ----------------------------------------------------------------------------

NOTHING_YET = "Nothing remembered yet."
DIGEST_DAYS = 7


def nothing_about(name: str) -> str:
    """The answer about a name nothing is remembered of (``list_memories``, ``facts``)."""
    return f"Nothing remembered about {name}."


def _memory_text(engine: Engine, source_id: str) -> str:
    """A memory's text, its first chunk's (else its kept text), cut at :data:`SENTENCE_CHARS` on a word."""
    chunks, _ = engine.storage_adapter.get_chunks_by_source(source_id, page_size=1)
    if chunks:
        text = str(chunks[0].get("content") or "")
    else:  # its store never finished: the row keeps the text
        text = engine.storage_adapter.get_source_full_text(source_id, engine.database_name) or ""
    return cut_on_word(" ".join(text.split()), SENTENCE_CHARS)


def _memory_tag(row: dict[str, Any]) -> str:
    """The ``[by DATE]`` tag of a memory source row."""
    return tag(
        memory_provenance(
            by=row.get("memory_by"),
            valid_from=_parse_date(row.get("valid_from")),
        )
    )


def memory_provenance(*, by: str | None, valid_from: date | None) -> Provenance:
    """A memory's provenance from its source row alone (no sentence: the list and digest tags)."""
    return Provenance("memory", by, None, valid_from, None, None)


async def handle_list_memories(
    engine: Engine, args: dict[str, Any], settings: EngineSettings
) -> CallToolResult:
    """What was remembered, newest first: ``[by DATE] "text"`` per memory."""
    scopes = parse_scopes(args)
    if isinstance(scopes, str):
        return text_answer(scopes, error=True)
    about = str(args.get("about") or "").strip()
    limit = max(1, min(50, int(args.get("limit") or 10)))
    rows = readable_rows(memory_rows(engine, scopes))
    if about:
        node = node_by_label(engine, about)
        members = set(engine.graph_repository.node_members(node.id)) if node is not None else set()
        rows = [r for r in rows if r["id"] in members]
        if not rows:
            return text_answer(nothing_about(about))
    if not rows:
        return text_answer(NOTHING_YET)
    listed = rows[:limit]
    views = await asyncio.to_thread(link_views, engine, source_ids=[r["id"] for r in listed])
    lines = [  # a memory another process forgot between the two reads is left out
        f'{_memory_tag(r)} "{_memory_text(engine, r["id"])}"' + link_suffix(*views[r["id"]])
        for r in listed
        if r["id"] in views
    ]
    return text_answer(cut_to_budget(lines, settings.mcp.memory.result_chars))


def _since(args: dict[str, Any]) -> date | str:
    """The window's first day, or the refusal text."""
    try:
        return _parse_date(args.get("since")) or (
            datetime.now(UTC).date() - timedelta(days=DIGEST_DAYS)
        )
    except ValueError:
        return "since must be YYYY-MM-DD"


def digest_lines(engine: Engine, scopes: frozenset[str] | None, since: date) -> list[str]:
    """The digest: the window's memories and facts, what was replaced, what was forgotten.

    A fact's ``by``, dates and sentence come from the enabled memories of ``scopes`` only
    (``GraphProvenance(only=...)`` over their union), and a replaced fact no such memory
    states is left out: neither another scope's words nor a switched-off memory's show.
    """
    in_scope = readable_rows(memory_rows(engine, scopes))
    read = {r["id"] for r in in_scope}
    prov = GraphProvenance(engine, only=read)
    graph = engine.graph_repository
    rows = [r for r in in_scope if str(r.get("created_at") or "")[:10] >= since.isoformat()]
    added: dict[str, list[str]] = defaultdict(list)
    facts = 0
    for row in rows:
        for edge_id in graph.member_edge_ids(row["id"]):
            edge = graph.get_edge(edge_id)
            if edge is None:
                continue
            nodes = {
                n.id: n.label
                for n in graph.get_nodes_batch(
                    [edge.source_node_id, edge.target_node_id], include_embedding=False
                )
            }
            subject = nodes.get(edge.source_node_id, edge.source_node_id)
            obj = nodes.get(edge.target_node_id, edge.target_node_id)
            line = INDENT + fact_line(subject, edge.label, obj, prov.for_edge(edge_id))
            if line not in added[subject]:
                added[subject].append(line)
                facts += 1
    lines = [f"Since {since.isoformat()}: {len(rows)} memories, {facts} facts added."]
    if added:
        lines.append("Added:")
        for subject, fact_lines in added.items():
            lines.append(f"{subject}:")
            lines.extend(fact_lines)
    replaced: list[str] = []
    for row in rows:
        for closed in graph.edges_closed_by(row["id"]):
            if read.isdisjoint(graph.edge_members(closed.id)):
                continue
            nodes = {
                n.id: n.label
                for n in graph.get_nodes_batch(
                    [closed.source_node_id, closed.target_node_id], include_embedding=False
                )
            }
            replaced.append(
                INDENT
                + fact_line(
                    nodes.get(closed.source_node_id, closed.source_node_id),
                    closed.label,
                    nodes.get(closed.target_node_id, closed.target_node_id),
                    prov.for_edge(closed.id),
                )
            )
    if replaced:
        lines.append("Replaced:")
        lines.extend(replaced)
    else:
        lines.append("Replaced: none")
    forgotten = count_forgotten(_session(engine), engine.database_name, since.isoformat(), scopes)
    lines.append(f"Forgotten: {forgotten}")
    # every memory of the scope, not only the window's: the line reports a present state
    waiting = not_linked_line(view for view, _ in link_views(engine, scopes=scopes).values())
    if waiting is not None:
        lines.append(waiting)
    return lines


async def handle_digest(
    engine: Engine, args: dict[str, Any], settings: EngineSettings
) -> CallToolResult:
    """What a window added: ``Since DATE: N memories, M facts added.`` and the facts."""
    since = _since(args)
    if isinstance(since, str):
        return text_answer(since, error=True)
    scopes = parse_scopes(args)
    if isinstance(scopes, str):
        return text_answer(scopes, error=True)
    lines = digest_lines(engine, scopes, since)
    return text_answer(cut_to_budget(lines, settings.mcp.memory.result_chars))


async def handle_recall(
    engine: Engine,
    args: dict[str, Any],
    settings: EngineSettings,
    executor: ToolExecutorService,
) -> CallToolResult:
    """The dated chats plain search finds, then the documents' passages (spec 2026-12-15 § 10).

    Plain search is the semantic and keyword search over the chunks
    (``hybrid_retrieval``): no graph search and no model call, so a memory is recalled
    from the moment it is stored, linked or not. It runs twice: over the memories in the
    asked scopes (``scope``, a list; every scope when omitted) said by ``as_of`` (``mcp.memory.recall_chunks`` chunks), so neither a
    document nor a later chat takes a chat's place, and over the documents and packs
    (:data:`PASSAGE_LIMIT` chunks). The query is the person's words: it runs inside
    :func:`private_text`, so a log line of the search withholds it.
    """
    query = str(args.get("query") or "").strip()
    if not query:
        return text_answer("query is required", error=True)
    try:
        as_of = _parse_date(args.get("as_of"))
    except ValueError:
        return text_answer("as_of must be YYYY-MM-DD", error=True)
    scopes = parse_scopes(args)
    if isinstance(scopes, str):
        return text_answer(scopes, error=True)
    with private_text():
        return await _recall(engine, args, settings, executor, query, as_of, scopes)


def _said_by(row: Mapping[str, Any], as_of: date | None) -> bool:
    """Whether a memory row was said by ``as_of`` (an undated one always was)."""
    said = str(row.get("valid_from") or "")[:10]
    return as_of is None or not said or said <= as_of.isoformat()


async def _recall(
    engine: Engine,
    args: dict[str, Any],
    settings: EngineSettings,
    executor: ToolExecutorService,
    query: str,
    as_of: date | None,
    scopes: frozenset[str] | None,
) -> CallToolResult:
    """:func:`handle_recall`'s two searches and their rendering.

    With several ``scopes`` their memories are searched together, under one budget.
    """
    sources = engine.storage_adapter.list_source_scopes()
    memory_ids = [
        r["id"]
        for r in sources
        if is_memory_source(r)
        and (scopes is None or r["memory_scope"] in scopes)
        and _said_by(r, as_of)
    ]
    # what is no memory (documents, packs) is always in scope (spec § 8b)
    other_ids = [r["id"] for r in sources if not is_memory_source(r)]
    if not memory_ids and not other_ids:
        return text_answer(EMPTY_RECALL)
    search = executor.graphrag_handlers.hybrid_retrieval
    memory = settings.mcp.memory
    nothing: dict[str, Any] = {"success": True, "chunks": []}
    memories = (
        await search(query, limit=memory.recall_chunks, source_ids=memory_ids)
        if memory_ids
        else nothing
    )
    passages = (
        await search(query, limit=PASSAGE_LIMIT, source_ids=other_ids) if other_ids else nothing
    )
    text = render_recall(
        memories,
        passages,
        GraphProvenance(engine),
        budget=memory.result_chars,
        more=bool(args.get("more")),
    )
    return text_answer(text)


# ----------------------------------------------------------------------------
# forget
# ----------------------------------------------------------------------------

HANDLE_MIN = 6
"""The shortest handle ``forget`` takes, and the floor of the handles the reading tools print."""
REMEMBERED_HANDLE_MIN = 12
"""The floor of the handle ``remember`` prints: a caller keeps it to forget or replace that
memory later, so it must stay unique while other memories arrive (``forget`` takes any prefix
of at least :data:`HANDLE_MIN`)."""
PREVIEW_MATCHES = 5
NEEDS_HANDLE = "Say which: confirm needs a handle."


def memory_handle(source_id: str, all_ids: Collection[str], minimum: int = HANDLE_MIN) -> str:
    """The shortest prefix of ``source_id``, at least ``minimum`` long, unique in ``all_ids``."""
    others = [i for i in all_ids if i != source_id]
    for n in range(minimum, len(source_id) + 1):
        prefix = source_id[:n]
        if not any(o.startswith(prefix) for o in others):
            return prefix
    return source_id


def resolve_handle(handle: str, all_ids: Collection[str]) -> str:
    """The one id ``handle`` is a prefix of, else the refusal text (too short, none, or several)."""
    if len(handle) < HANDLE_MIN:
        return f"Handle {handle} is too short; a handle has at least {HANDLE_MIN} characters."
    matches = sorted(i for i in all_ids if i.startswith(handle))
    if not matches:
        return f"No memory has handle {handle}."
    if len(matches) == 1:
        return matches[0]
    needed = max(len(memory_handle(m, matches)) for m in matches)
    return f"Handle {handle} is ambiguous; use {needed} characters."


def _single_valued_pairs(engine: Engine, source_id: str) -> list[tuple[str, str]]:
    """The (subject, label) pairs of the memory's single-valued facts, to recompute after it goes."""
    from chaoscypher_core.services.graph.management.release import graph_packs

    graph = engine.graph_repository
    packs = graph_packs(graph, engine.storage_adapter, engine.database_name, include=[source_id])
    labels = single_valued_of_packs(packs, engine.settings, database_name=engine.database_name)
    return single_valued_pairs(graph, source_id, labels)


def _fact_counts(
    engine: Engine, source_id: str, unseen: Collection[str] = frozenset()
) -> tuple[int, int]:
    """``(go, stays)``: the source's member edges with one member, and the rest.

    A member in ``unseen`` (a memory outside the asked scope) is not counted: "stays" would
    say that such a memory exists and states the same fact.
    """
    graph = engine.graph_repository
    go = stays = 0
    for edge_id in graph.member_edge_ids(source_id):
        if len(graph.edge_members(edge_id).keys() - set(unseen)) <= 1:
            go += 1
        else:
            stays += 1
    return go, stays


def _matching_memories(
    engine: Engine, query: str, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The memories whose chunks the keyword index returns for ``query``, in hit order, each once."""
    by_id = {r["id"]: r for r in rows}
    if not query.strip() or not by_id:
        return []
    hits = engine.search_repository.keyword_search(
        query, limit=PREVIEW_MATCHES * 4, item_type="chunk", source_ids=list(by_id)
    )
    matched: list[dict[str, Any]] = []
    for item_id, _ in hits:
        chunk = engine.storage_adapter.get_chunk(
            str(item_id).removeprefix("chunk:"), engine.database_name
        )
        source_id = str((chunk or {}).get("source_id") or "")
        if source_id in by_id and by_id[source_id] not in matched:
            matched.append(by_id[source_id])
    return matched


COUNTS_IN_SCOPE = "Counts are within these scopes only."
"""Under a scoped preview's matches, always: a fact it says goes may be stated outside them."""


def forget_preview(
    engine: Engine,
    matched: list[dict[str, Any]],
    all_ids: Collection[str],
    *,
    scopes: frozenset[str] | None = None,
    unseen: Collection[str] = frozenset(),
) -> list[str]:
    """The numbered matches with their handles and counts, and how to confirm one.

    ``all_ids`` are the memories of ``scopes``, ``unseen`` those outside them. The line that
    says how to confirm repeats the scope, so a caller that copies it keeps its filter.
    """
    lines: list[str] = []
    for n, row in enumerate(matched[:PREVIEW_MATCHES], start=1):
        handle = memory_handle(row["id"], all_ids)
        go, stays = _fact_counts(engine, row["id"], unseen)
        elsewhere = " (also stated elsewhere)" if stays else ""
        lines.append(
            f'{n}. {handle} {_memory_tag(row)} "{_memory_text(engine, row["id"])}" '
            f"- {go} facts go, {stays} stays{elsewhere}"
        )
    if len(matched) > PREVIEW_MATCHES:
        lines.append(f"{len(matched) - PREVIEW_MATCHES} more, narrow the query.")
    if matched and scopes is not None:
        lines.append(COUNTS_IN_SCOPE)
    if matched:
        first = memory_handle(matched[0]["id"], all_ids)
        scope = (
            "" if scopes is None else f", scope={json.dumps(sorted(scopes), ensure_ascii=False)}"
        )
        lines.append(f'To forget one: forget(handle="{first}", confirm=true{scope})')
    else:
        lines.append("No memory matches.")
    return lines


async def remove_source(
    engine: Engine,
    source_id: str,
    *,
    commit_with: Callable[[GraphRepositoryProtocol], None] | None = None,
) -> tuple[SourceDeletion, tuple[str, ...]]:
    """Delete a source and refresh the graph it released: the one delete path of the server.

    ``commit_with`` runs inside the delete's transaction (``SourceService.delete_source``).
    The refresh after the commit is best-effort: once the delete commits it stands. Also
    returned: where a deleted memory's words could not be cleared yet.
    """
    from chaoscypher_core.services.graph.management.release import refresh_after_release
    from chaoscypher_core.services.graph.management.source import SourceService

    database_name = engine.settings.current_database
    sms = SourceService(
        repository=engine.storage_adapter, database_name=database_name, settings=engine.settings
    )
    deleted = sms.delete_source(
        source_id, search_repo=engine.search_repository, commit_with=commit_with
    )
    left_on_disk = await refresh_after_release(
        engine.storage_adapter,
        database_name,
        deleted.released,
        embedder=engine.embedding_provider,
        search=engine.search_repository,
    )
    return deleted, left_on_disk


async def handle_forget(
    engine: Engine, args: dict[str, Any], settings: EngineSettings
) -> CallToolResult:
    """Preview what a query matches, or forget one memory by its handle with ``confirm``.

    With ``scope`` only those scopes' memories exist for the call: a query matches no other,
    and another scope's handle is answered as one no memory has. A filter the caller sets on
    itself, not a limit on the caller: the next call may leave it out.
    """
    scopes = parse_scopes(args)
    if isinstance(scopes, str):
        return text_answer(scopes, error=True)
    every = memory_rows(engine)
    rows = [r for r in every if scopes is None or r.get("memory_scope") in scopes]
    all_ids = [r["id"] for r in rows]
    unseen = frozenset(r["id"] for r in every) - set(all_ids)
    handle = str(args.get("handle") or "").strip()
    confirm = bool(args.get("confirm"))
    query = str(args.get("query") or "")
    if handle and not confirm:
        resolved = resolve_handle(handle, all_ids)
        if resolved not in all_ids:
            return text_answer(resolved, error=True)
        matched = [next(r for r in rows if r["id"] == resolved)]
        lines = forget_preview(engine, matched, all_ids, scopes=scopes, unseen=unseen)
        return text_answer(cut_to_budget(lines, settings.mcp.memory.result_chars))
    if not handle:
        matched = _matching_memories(engine, query, rows)
        lines = forget_preview(engine, matched, all_ids, scopes=scopes, unseen=unseen)
        if confirm:
            lines.insert(0, NEEDS_HANDLE)
        return text_answer(cut_to_budget(lines, settings.mcp.memory.result_chars))
    with private_text():  # the release and the settle log names the memory states
        return await _forget_one(
            engine, handle, rows, all_ids, unseen=None if scopes is None else unseen
        )


async def _forget_one(
    engine: Engine,
    handle: str,
    rows: list[dict[str, Any]],
    all_ids: list[str],
    *,
    unseen: frozenset[str] | None,
) -> CallToolResult:
    """:func:`handle_forget`'s confirmed branch, run inside ``private_text()``.

    ``unseen`` are the memories outside the asked scopes, None when none was asked. The
    audit row keeps the true counts. With a scope the answer says only what is stated in
    it, in the same words whether or not a memory outside it states a fact too.
    """
    resolved = resolve_handle(handle, all_ids)
    if resolved not in all_ids:
        return text_answer(resolved, error=True)
    row = next(r for r in rows if r["id"] == resolved)
    go, stays = _fact_counts(engine, resolved)
    receipt = f"Forgotten {handle}: {go} facts removed, {stays} kept."
    if unseen is not None:
        a, b = _fact_counts(engine, resolved, unseen)
        receipt = f"Forgotten {handle}: {a} facts no longer stated in these scopes, {b} still are."
    pairs = _single_valued_pairs(engine, resolved)
    link_row = await asyncio.to_thread(link_repository(engine).read_link_row, resolved)

    def settle_and_audit(graph: GraphRepositoryProtocol) -> None:
        """In the delete's transaction: settle what the memory had closed, write the audit row."""
        for subject_id, label in pairs:  # what the memory had closed is open again
            recompute_single_valued(graph, subject_id, label)
        memory_audit.record(
            _session(engine),
            engine.database_name,
            action=memory_audit.FORGET,
            handle=handle,
            by=row.get("memory_by"),
            scope=row.get("memory_scope"),
            facts_removed=go,
            facts_kept=stays,
        )

    cached_erased = await erase_cached(engine, link_row)  # before: a stop here loses nothing
    deleted, left_on_disk = await remove_source(engine, resolved, commit_with=settle_and_audit)
    if not deleted:
        return text_answer(f"No memory has handle {handle}.", error=True)
    left = left_lines(cached_erased=cached_erased, left_on_disk=left_on_disk)
    return text_answer("\n".join([receipt, *left, COPIES_STAY]))
