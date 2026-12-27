# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Supersession: a later memory on a single-valued relation closes the earlier fact.

Spec 2026-10-20 decision 6. A single-valued relation gives a subject one object at a time
(where someone lives, whom they are married to): when a memory states a new object, the
open fact with the old one is closed (``valid_to`` = the new memory's ``valid_from``,
``closed_by_source_id`` = the new memory) and both are kept. The set of such relations is
:data:`MEMORY_SINGLE_VALUED` plus what a domain's vocabulary flags; the universal vocabulary
is not edited (the extraction recipe hashes it).

The recompute is a read-modify-write: it reads a subject's facts and writes their windows, so
it holds the writer lock from its first read (``write_locked``), as a merge does. Two processes
remembering "lives in Lyon" and "lives in Kyiv" at once then settle as if they had taken turns:
the later one reads the earlier one's fact (spec 2026-10-24 § 3, G3).

A symmetric relation (:data:`MEMORY_SYMMETRIC`, a marriage) is one fact of both its ends,
and the graph stores it from either one: a newer marriage of either partner closes it.

A person's delete of a fact or a node goes through :func:`delete_edge` or
:func:`delete_node` (or their batch forms), so a fact the deleted one had replaced is current again.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.ports.graph import pages_by_id


if TYPE_CHECKING:
    from chaoscypher_core.models import Edge
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol
    from chaoscypher_core.services.sources.engine.extraction.utils.relation_vocabulary import (
        RelationVocabulary,
    )
    from chaoscypher_core.settings import EngineSettings

logger = structlog.get_logger(__name__)

MEMORY_SINGLE_VALUED: frozenset[str] = frozenset(
    {
        "spouse_of",
        "married_to",
        "lives_in",
        "located_in",
        "works_for",
        "works_at",
        "employed_by",
        "employee_of",
        "leader_of",
        "capital_of",
        "born_in",
        "died_in",
    }
)
"""The relations a memory supersedes on by default: the spec's list and the generic domain's
labels for the same facts (``located_in``, ``employee_of``, ``born_in``, ``died_in``)."""


MEMORY_SYMMETRIC: frozenset[str] = frozenset({"spouse_of", "married_to"})
"""The single-valued relations that read the same from both ends, so either end's later fact closes one."""

EDGE_PAGE = 500
"""The edges read per page of a node's listing (every page is read)."""


def single_valued_labels(vocabulary: RelationVocabulary) -> frozenset[str]:
    """The single-valued relation labels: the memory path's own and the vocabulary's flagged ones."""
    return MEMORY_SINGLE_VALUED | vocabulary.single_valued_labels


def single_valued_of_packs(
    packs: Iterable[str], settings: EngineSettings | None, *, database_name: str
) -> frozenset[str]:
    """The single-valued labels of a graph whose sources extracted with ``packs``.

    The memory path's own (:data:`MEMORY_SINGLE_VALUED`) and every label a pack's
    ``relation_vocabulary`` declares ``single_valued``, read from ``database_name``'s
    registry; the memory path's own alone when the registry cannot be read.
    """
    from chaoscypher_core.services.sources.engine.extraction.domain_resolver import packs_stack

    stack = packs_stack(packs, settings, database_name=database_name)
    if stack is None:
        return MEMORY_SINGLE_VALUED
    return single_valued_labels(stack.relation_vocabulary())


@dataclass(frozen=True)
class Superseded:
    """One closure: the fact that was open, the fact that closed it."""

    subject: str
    label: str
    old_object: str
    old_by: str
    old_from: date
    new_object: str
    new_by: str
    new_from: date
    self_closed: bool
    """The arriving fact was the older one and closed itself (kept as history)."""


def edge_valid_from(repo: GraphRepositoryProtocol, edge_id: str) -> date | None:
    """An edge's ``valid_from`` as its members say it: the earliest dated member's, else None."""
    dates = [d for d in repo.source_valid_from(repo.edge_members(edge_id)).values() if d]
    return min(dates) if dates else None


@dataclass(frozen=True)
class _Dated:
    """One dated edge of a subject and label: its newest memory decides its place."""

    edge: Edge
    earliest: date
    newest: date
    created: str
    newest_source: str
    newest_by: str


def _created(fields: dict[str, Any]) -> str:
    """A source's ``created_at`` as sortable text ("" when unknown)."""
    value = fields.get("created_at")
    return value.isoformat() if isinstance(value, datetime) else ""


def _dated(repo: GraphRepositoryProtocol, edge: Edge) -> _Dated | None:
    """The edge with its members' dates, or None when no memory member dates it.

    A person's edge (``person_made``, migration 0025) is None too, whatever attests it:
    it holds always, so it is never dated or closed and never closes another fact.
    """
    if edge.person_made:
        return None
    members = list(repo.edge_members(edge.id))
    fields = repo.memory_source_fields(members)
    dated = [(m, fields[m]) for m in members if m in fields and fields[m].get("valid_from")]
    if not dated:
        return None
    newest_id, newest = max(dated, key=lambda mf: (mf[1]["valid_from"], _created(mf[1])))
    return _Dated(
        edge=edge,
        earliest=min(f["valid_from"] for _, f in dated),
        newest=newest["valid_from"],
        created=_created(newest),
        newest_source=newest_id,
        newest_by=str(newest.get("memory_by") or ""),
    )


@dataclass(frozen=True)
class _Fact:
    """One fact of a subject: its dated edges, placed by their newest memory.

    One edge, or for a symmetric label every edge between the same two nodes (a marriage
    stored from each end is one marriage and never closes itself).
    """

    edges: tuple[_Dated, ...]

    @property
    def top(self) -> _Dated:
        """The edge its newest memory states."""
        return max(self.edges, key=lambda d: (d.newest, d.created, d.edge.id))

    @property
    def place(self) -> tuple[date, str, str]:
        """Where the fact stands in time: its newest memory's date, then when that was stored."""
        top = self.top
        return (top.newest, top.created, top.edge.id)

    @property
    def ids(self) -> frozenset[str]:
        """Its edges' ids."""
        return frozenset(d.edge.id for d in self.edges)

    def ends(self) -> tuple[str, str]:
        """The stored source and target of its first edge."""
        return self.edges[0].edge.source_node_id, self.edges[0].edge.target_node_id

    def other(self, node_id: str) -> str:
        """The end that is not ``node_id``."""
        source, target = self.ends()
        return target if source == node_id else source


def edges_at(repo: GraphRepositoryProtocol, node_id: str, label: str) -> list[Edge]:
    """The ``label`` edges that are facts of ``node_id``: out of it, and into it for a symmetric label."""
    edges = list(repo.edges_from(node_id, label))
    if label in MEMORY_SYMMETRIC:
        edges += [e for e in repo.edges_into(node_id, label) if e.source_node_id != node_id]
    return edges


class _Subjects:
    """The facts of the nodes one recompute reads, each node's read once."""

    def __init__(self, repo: GraphRepositoryProtocol, label: str) -> None:
        """Read ``label``'s facts through ``repo``, which holds the writer lock."""
        self._repo = repo
        self._label = label
        self._facts: dict[str, list[_Fact]] = {}

    def facts(self, node_id: str) -> list[_Fact]:
        """The node's dated facts."""
        if node_id not in self._facts:
            groups: dict[Any, list[_Dated]] = {}
            for edge in edges_at(self._repo, node_id, self._label):
                dated = _dated(self._repo, edge)
                if dated is None:
                    continue
                pair = frozenset((edge.source_node_id, edge.target_node_id))
                key = pair if self._label in MEMORY_SYMMETRIC else edge.id
                groups.setdefault(key, []).append(dated)
            self._facts[node_id] = [_Fact(tuple(edges)) for edges in groups.values()]
        return self._facts[node_id]

    def settled_with(self, node_id: str) -> list[_Fact]:
        """The facts whose window ``node_id``'s facts decide: its own, and its partners' own."""
        found = {f.ids: f for f in self.facts(node_id)}
        if self._label in MEMORY_SYMMETRIC:
            for mine in list(found.values()):
                found.update({f.ids: f for f in self.facts(mine.other(node_id))})
        return sorted(found.values(), key=lambda f: f.place)

    def closer(self, fact: _Fact) -> tuple[str, _Fact] | None:
        """The first fact after ``fact`` from another memory, and the subject the two share.

        Two values one memory states together ("I live in Paris and in Nice") never close
        each other (review item 12).
        """
        source, target = fact.ends()
        subjects = (source, target) if self._label in MEMORY_SYMMETRIC else (source,)
        later = [
            (other.place, subject, other)
            for subject in subjects
            for other in self.facts(subject)
            if other.ids != fact.ids
            and other.place > fact.place
            and other.top.newest_source != fact.top.newest_source
        ]
        if not later:
            return None
        _, subject, first = min(later, key=lambda found: found[:2])
        return subject, first


def recompute_single_valued(
    repo: GraphRepositoryProtocol, subject_id: str, label: str
) -> list[Superseded]:
    """Set every window of ``subject_id``'s ``label`` facts from their members; the new closures.

    The one decision of what is current (spec 2026-10-20 decision 6), run after a
    commit, a fold, a forget, a person's delete: each dated fact's place is its newest
    memory's ``valid_from`` (then ``created_at``). The newest memory's facts are open; every
    other is closed by the first fact after it from another memory (two values one memory states
    together never close each other; ``valid_to`` = that fact's date,
    ``closed_by_source_id`` = its memory). A fact restated later than its
    replacement is current again, and the replacement closes. A timeless fact
    (a document's, or any a person made) is never closed and never closes. A symmetric
    label's facts (:data:`MEMORY_SYMMETRIC`) are read from both ends, and the partners' own
    are settled too. Returns one record per window that closed or changed its closer.
    """
    return [record for record, _ in _recompute(repo, subject_id, label)]


def _recompute(
    repo: GraphRepositoryProtocol, subject_id: str, label: str
) -> list[tuple[Superseded, str]]:
    """:func:`recompute_single_valued`, each record with the id of the edge it closed."""
    labels: dict[str, str] = {}

    def label_of(node_id: str) -> str:
        if node_id not in labels:
            node = repo.get_node(node_id, include_embedding=False)
            labels[node_id] = node.label if node is not None else node_id
        return labels[node_id]

    closures: list[tuple[Superseded, str]] = []
    with repo.write_locked():
        subjects = _Subjects(repo, label)
        for fact in subjects.settled_with(subject_id):
            found = subjects.closer(fact)
            shared, closer = found if found is not None else (fact.ends()[0], None)
            valid_to = closer.top.newest if closer else None
            closed_by = closer.top.newest_source if closer else None
            for dated in fact.edges:
                edge = dated.edge
                window = (dated.earliest, valid_to, closed_by)
                if (edge.valid_from, edge.valid_to, edge.closed_by_source_id) == window:
                    continue
                repo.set_edge_validity(
                    edge.id,
                    valid_from=dated.earliest,
                    valid_to=valid_to,
                    closed_by_source_id=closed_by,
                )
                if closer is None or edge.closed_by_source_id == closed_by:
                    continue
                record = Superseded(
                    subject=label_of(shared),
                    label=label,
                    old_object=label_of(fact.other(shared)),
                    old_by=dated.newest_by,
                    old_from=dated.newest,
                    new_object=label_of(closer.other(shared)),
                    new_by=closer.top.newest_by,
                    new_from=closer.top.newest,
                    self_closed=False,
                )
                closures.append((record, edge.id))
                # ids, never labels: a node's label is a memory's words
                logger.info(
                    "memory_fact_superseded",
                    subject_id=shared,
                    closed_edge_id=edge.id,
                    closer_edge_id=closer.top.edge.id,
                    closer_source_id=closed_by,
                )
    return closures


def supersede_memory_edges(
    repo: GraphRepositoryProtocol, source_id: str, *, single_valued: Collection[str]
) -> list[Superseded]:
    """Recompute the windows of every single-valued fact the memory ``source_id`` touches.

    One record per closure the recompute made (:func:`recompute_single_valued`); a
    record whose closer is another memory than ``source_id`` is one the arriving
    fact lost to (``self_closed``).

    One locked unit (``write_locked``): the pair discovery, every recompute (they join
    it) and the report read and write as of one lock.
    """
    with repo.write_locked():
        closures: list[Superseded] = []
        for subject_id, label in single_valued_pairs(repo, source_id, single_valued):
            for record, closed_id in _recompute(repo, subject_id, label):
                mine = source_id in repo.edge_members(closed_id)
                closures.append(replace(record, self_closed=True) if mine else record)
        return closures


def subjects_of(edge: Edge) -> tuple[str, ...]:
    """The nodes ``edge`` is a fact of: its source, and its target for a symmetric label."""
    if edge.label in MEMORY_SYMMETRIC:
        return (edge.source_node_id, edge.target_node_id)
    return (edge.source_node_id,)


def single_valued_pairs(
    repo: GraphRepositoryProtocol, source_id: str, single_valued: Collection[str]
) -> list[tuple[str, str]]:
    """The ``(subject, label)`` pairs of the single-valued facts the memory ``source_id`` states."""
    edges = (repo.get_edge(edge_id) for edge_id in repo.member_edge_ids(source_id))
    return list(
        dict.fromkeys(
            (subject, edge.label)
            for edge in edges
            if edge is not None and edge.label in single_valued
            for subject in subjects_of(edge)
        )
    )


def _delete_settled[T](
    repo: GraphRepositoryProtocol, going: Sequence[Edge], delete: Callable[[], T]
) -> T:
    """Run ``delete``, which removes the edges ``going``, and settle the facts they had replaced.

    Only a subject and label with a closed fact left can change: a delete adds no later
    fact, so it never closes an open one. That is also how a single-valued label is known
    here without the graph's packs: nothing else is ever closed. One locked unit with the
    delete, which joins it.
    """
    gone = {edge.id for edge in going}
    pairs = dict.fromkeys(
        (subject, edge.label)
        for edge in going
        if edge.valid_from is not None  # no memory dates it: it closed nothing
        for subject in subjects_of(edge)
    )
    with repo.write_locked():
        settle = [
            (subject, label)
            for subject, label in pairs
            if any(e.valid_to and e.id not in gone for e in edges_at(repo, subject, label))
        ]
        result = delete()
        for subject, label in settle:
            recompute_single_valued(repo, subject, label)
        return result


def delete_edge(repo: GraphRepositoryProtocol, edge_id: str) -> bool:
    """Delete an edge as a person's delete does, and settle what it had replaced; False when missing.

    The one delete of an edge a person or a tool asks for (:func:`delete_edges` for many):
    the repository's own ``delete_edge`` leaves a fact the edge replaced closed, with
    nothing current.
    """
    edge = repo.get_edge(edge_id)
    return edge is not None and _delete_settled(repo, [edge], lambda: repo.delete_edge(edge_id))


def delete_edges(repo: GraphRepositoryProtocol, edge_ids: Collection[str]) -> int:
    """:func:`delete_edge` for many in one unit; how many went, a missing id being no error."""
    ids = list(edge_ids)
    going = [e for e in (repo.get_edge(edge_id) for edge_id in ids) if e is not None]
    return _delete_settled(repo, going, lambda: repo.delete_edges_batch(edge_ids=ids))


def delete_node(repo: GraphRepositoryProtocol, node_id: str) -> bool:
    """Delete a node and its edges as a person's delete does (:func:`delete_edge`); False when missing."""
    return _delete_settled(repo, edges_of(repo, node_id), lambda: repo.delete_node(node_id))


def delete_nodes(repo: GraphRepositoryProtocol, node_ids: Collection[str]) -> int:
    """:func:`delete_node` for many in one unit; how many went, a missing id being no error."""
    ids = list(node_ids)
    going = [edge for node_id in ids for edge in edges_of(repo, node_id)]
    return _delete_settled(repo, going, lambda: repo.delete_nodes_batch(node_ids=ids))


def edges_of(repo: GraphRepositoryProtocol, node_id: str) -> list[Edge]:
    """Every edge from and to ``node_id``, a disabled source's too, a page (:data:`EDGE_PAGE`) at a time."""
    ends: tuple[Callable[[str], Sequence[Edge]], ...] = (
        lambda after: repo.list_edges(
            source_node_id=node_id, after_id=after, limit=EDGE_PAGE, include_disabled_sources=True
        ),
        lambda after: repo.list_edges(
            target_node_id=node_id, after_id=after, limit=EDGE_PAGE, include_disabled_sources=True
        ),
    )
    # a loop on the node is read from both ends: it is one edge
    return list(
        {e.id: e for end in ends for page in pages_by_id(end, EDGE_PAGE) for e in page}.values()
    )


__all__ = [
    "MEMORY_SINGLE_VALUED",
    "MEMORY_SYMMETRIC",
    "Superseded",
    "delete_edge",
    "delete_edges",
    "delete_node",
    "delete_nodes",
    "edge_valid_from",
    "edges_at",
    "edges_of",
    "recompute_single_valued",
    "single_valued_labels",
    "single_valued_of_packs",
    "single_valued_pairs",
    "subjects_of",
    "supersede_memory_edges",
]
