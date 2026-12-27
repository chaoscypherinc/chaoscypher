# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``facts``: one subject's facts as history, open and closed, each with its forget handles.

Spec 2026-12-15 § 12.2. A fact is an edge out of the subject that a memory states, or an
edge into it whose label is symmetric or has an inverse in the stating memories' packs,
written from the subject's side (§ 12.6); it is listed with its validity window and
sentence (``fact_line``) and the handles of every read memory that states it, so forgetting
a fact is forgetting those memories with ``forget`` (the one delete path: a fact goes when
the last source stating it goes). With a scope, a memory of another scope is neither named
nor hinted at, though it can keep the fact from going. Facts only a document or a pack states are left out:
they are no one's memory and ``forget`` cannot remove them. A disabled memory is not
read, as recall does not read it: its facts, sentences and handles are not shown.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from chaoscypher_core.mcp.memory import (
    link_views,
    memory_handle,
    nothing_about,
    parse_scopes,
    text_answer,
)
from chaoscypher_core.mcp.memory_relink import not_linked_line
from chaoscypher_core.mcp.memory_seed import memory_rows, nodes_by_label, readable_rows
from chaoscypher_core.mcp.provenance import GraphProvenance, seen_valid_to, source_kind
from chaoscypher_core.ports.graph import pages_by_id
from chaoscypher_core.services.sources.engine.deduplication.name_identity import fold
from chaoscypher_core.services.sources.engine.extraction.domain_resolver import (
    packs_stack,
    sources_packs,
    stack_inverse_relationships,
    stack_symmetric_relationships,
)
from chaoscypher_core.services.sources.engine.extraction.utils.entity_cleaner import (
    RelationshipOrientation,
)
from chaoscypher_core.services.sources.engine.extraction.utils.relation_vocabulary import (
    canonical_edge_label,
)
from chaoscypher_core.services.workflows.tools.engine.memory_render import (
    INDENT,
    cut_framed,
    fact_line,
)
from chaoscypher_core.utils.logging.privacy import private_text


if TYPE_CHECKING:
    from mcp.types import CallToolResult

    from chaoscypher_core.bootstrap import Engine
    from chaoscypher_core.models import Edge, Node
    from chaoscypher_core.services.workflows.tools.engine.memory_render import Provenance
    from chaoscypher_core.settings import EngineSettings


EDGE_PAGE = 500
"""The edges read per page of a subject's listing (every page is read, never a capped one)."""

SWITCHED_OFF = "switched-off memory"
"""What else states a fact when a disabled memory does: ``also in a switched-off memory``."""


@dataclass(frozen=True)
class _Fact:
    """One listed fact: its edges, its label and object as the subject reads them, its handles.

    Most facts have one edge; a fact stored both ways (a symmetric label stated in each
    direction, or an inverse pair the commit wrote both edges of) has one per direction.
    """

    edges: tuple[Edge, ...]
    label: str  # canonical; for an edge into the subject, its label from the subject's side
    obj: str
    handles: tuple[str, ...]
    elsewhere: tuple[str, ...]  # "document", "pack", SWITCHED_OFF: who else states it
    since: date | None  # from when it holds, as the read memories date it
    closed: date | None  # when it was replaced, as the read memories show it (seen_valid_to)

    @property
    def edge(self) -> Edge:
        """The first edge (all of a fact's edges share its window)."""
        return self.edges[0]

    def provenance(self, prov: GraphProvenance) -> Provenance:
        """The first edge's provenance that has a sentence (an inverse edge has no citation)."""
        found = [prov.for_edge(e.id) for e in self.edges]
        return next((p for p in found if p.sentence), found[0])


@dataclass(frozen=True)
class FactsAnswer:
    """The ``facts`` answer: ``head`` and ``foot`` are always shown, ``body`` is cut to fit."""

    head: list[str]  # each subject's count and label index
    body: list[str]  # the facts
    foot: list[str]  # what is not linked yet

    def lines(self) -> list[str]:
        """Every line, uncut."""
        return [*self.head, *self.body, *self.foot]


def _edges(engine: Engine, node_id: str, *, into: bool) -> Iterator[Edge]:
    """Every edge out of ``node_id`` (into it with ``into``), open and closed, from enabled sources.

    Every page is read (``pages_by_id``); ``list_edges`` keeps an edge while any source
    stating it is enabled, the visibility recall reads by.
    """
    graph = engine.graph_repository
    source, target = (None, node_id) if into else (node_id, None)
    for page in pages_by_id(
        lambda after: graph.list_edges(
            source_node_id=source, target_node_id=target, after_id=after, limit=EDGE_PAGE
        ),
        EDGE_PAGE,
    ):
        yield from page  # an EdgeWithNodes is an Edge too


class _Orientations:
    """The symmetric labels and inverse pairs of the packs that memories were linked with.

    Read as the commit reads them (the stack of the floor and the packs, its symmetric labels
    and inverse map, :meth:`RelationshipOrientation.from_domain`), from the engine's own
    database's registry, one stack per pack set; labels in their canonical form.
    """

    def __init__(self, engine: Engine) -> None:
        """Read packs under the engine's settings and database."""
        self._settings = engine.settings
        self._database = engine.database_name
        self._storage = engine.storage_adapter
        self._rows: dict[str, Mapping[str, Any]] = {}
        self._by_packs: dict[tuple[str, ...], RelationshipOrientation] = {}

    def of(self, memories: Sequence[str]) -> RelationshipOrientation:
        """The rule of the packs the ``memories`` extract with, together."""
        unread = [m for m in memories if m not in self._rows]
        if unread:
            read = self._storage.get_source_pack_rows(unread, self._database)
            self._rows.update({r["id"]: r for r in read})
        packs = sources_packs(self._rows.get(m) for m in memories)
        if packs not in self._by_packs:
            stack = packs_stack(packs, self._settings, database_name=self._database)
            inverse = stack_inverse_relationships(stack)
            self._by_packs[packs] = RelationshipOrientation.from_domain(
                symmetric_types=[
                    canonical_edge_label(s) for s in stack_symmetric_relationships(stack)
                ],
                inverse_map={
                    canonical_edge_label(a): canonical_edge_label(b) for a, b in inverse.items()
                },
            )
        return self._by_packs[packs]


def _seen_from(edge: Edge, rule: RelationshipOrientation) -> str | None:
    """The label of an edge into a subject, written from the subject's side; None when it has none.

    A symmetric label reads the same with its ends swapped, an inverse pair's label reads as its
    inverse; any other edge into the subject is someone else's fact and is not listed.
    """
    stored = canonical_edge_label(edge.label)
    if stored in rule.symmetric:
        return stored
    return rule.inverse.get(stored)


class _Sources:
    """The memories ``facts`` reads and the kind of every other source stating a fact."""

    def __init__(self, engine: Engine, scopes: frozenset[str] | None) -> None:
        """Every memory (handles stay unique over all of them) and the scopes', switched off or on."""
        rows = memory_rows(engine)
        self.order = {r["id"]: n for n, r in enumerate(rows)}
        self._sorted_ids = sorted(self.order)
        enabled = {r["id"] for r in readable_rows(rows)}
        scoped = {r["id"] for r in rows if scopes is None or r.get("memory_scope") in scopes}
        self.in_scope = scoped & enabled
        self.switched_off = scoped - enabled
        self._engine = engine
        self._kinds: dict[str, str | None] = {}

    def handle(self, memory_id: str) -> str:
        """``memory_handle`` over every memory: only an id's sorted neighbours can share its longest prefix."""
        at = bisect_left(self._sorted_ids, memory_id)
        return memory_handle(memory_id, self._sorted_ids[max(0, at - 1) : at + 2])

    def kind(self, source_id: str) -> str | None:
        """``document`` or ``pack`` for a source that is no memory; None for a missing one."""
        if source_id not in self._kinds:
            row = self._engine.storage_adapter.get_source(source_id, self._engine.database_name)
            kind = source_kind(row) if row is not None else None
            self._kinds[source_id] = {"doc": "document", "pack": "pack"}.get(kind or "")
        return self._kinds[source_id]


def _members(engine: Engine, edge: Edge) -> list[str]:
    """The sources stating ``edge``; an edge written before memberships: its home source."""
    members = list(engine.graph_repository.edge_members(edge.id))
    if not members and edge.source_id:
        members = [edge.source_id]
    return members


def _facts(
    engine: Engine,
    node: Node,
    label: str | None,
    sources: _Sources,
    rules: _Orientations,
    prov: GraphProvenance,
) -> list[_Fact]:
    """The node's facts an enabled memory of the scope states, each with those memories' handles.

    The edges out of the node, and the edges into it whose label reads from the node's side
    (:func:`_seen_from`, by the packs of the memories stating the edge). One fact stored both
    ways (a symmetric label stated in each direction) is listed once, with both edges' handles.
    A fact's dates are ``prov``'s, the ones its line prints: an unread memory's never decide.
    ``label`` is canonical (:func:`canonical_edge_label`) and compared with the labels as read.
    """
    # (label as read, the other node, window) -> its edges, its memories, who else states it
    found: dict[tuple[Any, ...], tuple[tuple[Edge, ...], set[str], set[str]]] = {}

    def add(edge: Edge, seen_as: str, other: str, members: list[str]) -> None:
        since = prov.for_edge(edge.id).valid_from
        key = (seen_as, other, since, seen_valid_to(edge, sources.in_scope))
        edges, stating, elsewhere = found.get(key, ((), set(), set()))
        others = {k for m in members if m not in sources.order and (k := sources.kind(m))}
        if not sources.switched_off.isdisjoint(members):
            others.add(SWITCHED_OFF)  # its handle stays hidden, as recall hides the memory
        memories = sources.in_scope.intersection(members)
        found[key] = ((*edges, edge), stating | memories, elsewhere | others)

    def stated(edge: Edge) -> list[str] | None:
        members = _members(engine, edge)
        return members if any(m in sources.in_scope for m in members) else None

    for edge in _edges(engine, node.id, into=False):
        seen_as = canonical_edge_label(edge.label)
        if label in (None, seen_as) and (members := stated(edge)) is not None:
            add(edge, seen_as, edge.target_node_id, members)
    for edge in _edges(engine, node.id, into=True):
        if edge.source_node_id == node.id or (members := stated(edge)) is None:
            continue
        seen = _seen_from(edge, rules.of([m for m in members if m in sources.order]))
        if seen is not None and label in (None, seen):
            add(edge, seen, edge.source_node_id, members)

    graph = engine.graph_repository
    names: dict[str, str] = {}
    facts: list[_Fact] = []
    for (seen_as, other, since, closed), (edges, stating, elsewhere) in found.items():
        if other not in names:
            obj = graph.get_node(other, include_embedding=False)
            names[other] = obj.label if obj else other
        memories = sorted(stating, key=sources.order.__getitem__)
        handles = tuple(sources.handle(m) for m in memories)
        also = tuple(sorted(elsewhere))
        facts.append(_Fact(edges, seen_as, names[other], handles, also, since, closed))
    return facts


def _rank(fact: _Fact) -> tuple[Any, ...]:
    """Open facts first, newest ``valid_from`` first; then closed ones, newest closing first.

    Closed as the read memories show it (:attr:`_Fact.closed`): a fact another scope's memory
    replaced reads as open.

    Ties fall to the folded object, then the first handle: never the edge's random id.
    """
    closed = fact.closed is not None
    when = (fact.closed if closed else fact.since) or date.min
    return (closed, -when.toordinal(), fold(fact.obj), fact.handles)


def _handles_note(fact: _Fact) -> str:
    """`` (memory h)``, `` (memories h1, h2)``, then ``also in a document`` (``a pack``, ``a switched-off memory``)."""
    word = "memory" if len(fact.handles) == 1 else "memories"
    note = f"{word} {', '.join(fact.handles)}"
    if fact.elsewhere:
        note += ", also in " + " and ".join(f"a {kind}" for kind in fact.elsewhere)
    return f" ({note})"


def _head_lines(head: str, facts: Sequence[_Fact]) -> list[str]:
    """One subject's count and its label index (``Labels: located_in (2), owner_of (1).``)."""
    replaced = sum(1 for f in facts if f.closed is not None)
    counts = Counter(f.label for f in facts)
    index = ", ".join(f"{label} ({counts[label]})" for label in sorted(counts))
    return [f"{head}: {len(facts)} facts, {replaced} replaced.", f"Labels: {index}."]


def _body_lines(subject: str, facts: Sequence[_Fact], prov: GraphProvenance) -> list[str]:
    """One subject's facts by label, labels in alphabetical order."""
    by_label: dict[str, list[_Fact]] = defaultdict(list)
    for fact in facts:
        by_label[fact.label].append(fact)
    lines: list[str] = []
    for label in sorted(by_label):
        lines.append(f"{label}:")
        lines.extend(
            INDENT + fact_line(subject, label, f.obj, f.provenance(prov)) + _handles_note(f)
            for f in sorted(by_label[label], key=_rank)
        )
    return lines


def facts_answer(
    engine: Engine, about: str, label: str | None, scopes: frozenset[str] | None
) -> FactsAnswer:
    """The ``facts`` answer: each matching subject's facts, then what is not linked yet.

    A fact's ``by``, dates and sentence come from the enabled memories of the ``scopes``
    only (``GraphProvenance(only=...)`` over their union): a fact another scope also states
    is never quoted from it.
    """
    sources = _Sources(engine, scopes)
    wanted = canonical_edge_label(label) if label is not None else None
    rules = _Orientations(engine)
    nodes = nodes_by_label(engine, about)
    prov = GraphProvenance(engine, only=sources.in_scope)
    found = [(n, f) for n in nodes if (f := _facts(engine, n, wanted, sources, rules, prov))]
    waiting = not_linked_line(view for view, _ in link_views(engine, scopes=scopes).values())
    foot = [waiting] if waiting is not None else []
    if not found:
        return FactsAnswer([nothing_about(about)], [], foot)
    head: list[str] = []
    body: list[str] = []
    for node, facts in found:
        if len(found) > 1:
            name = f"{node.label} ({node.entity_type or 'Entity'})"
            head.extend(_head_lines(name, facts))
            body.append(f"{name}:")
        else:
            head.extend(_head_lines(node.label, facts))
        body.extend(_body_lines(node.label, facts, prov))
    return FactsAnswer(head, body, foot)


async def handle_facts(
    engine: Engine, args: dict[str, Any], settings: EngineSettings
) -> CallToolResult:
    """One subject's facts as history: ``about`` (default ``mcp.memory.default_by``), ``label``.

    Runs inside :func:`private_text`: the name and the facts are a person's words. The reads
    run on the event loop, as ``digest``'s do: they use the engine's own storage session.
    ``more`` doubles the budget, as ``recall``'s does; only the facts are cut, so the counts,
    the label index (what to ask for by ``label``) and the not-linked line always show.
    """
    about = str(args.get("about") or "").strip() or settings.mcp.memory.default_by
    label = str(args.get("label") or "").strip() or None
    scopes = parse_scopes(args)
    if isinstance(scopes, str):
        return text_answer(scopes, error=True)
    more = bool(args.get("more"))
    budget = settings.mcp.memory.result_chars * (2 if more else 1)
    with private_text():
        answer = facts_answer(engine, about, label, scopes)
    return text_answer(cut_framed(answer.head, answer.body, answer.foot, budget, more=more))


__all__ = ["EDGE_PAGE", "SWITCHED_OFF", "FactsAnswer", "facts_answer", "handle_facts"]
