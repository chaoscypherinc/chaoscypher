# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The memory extraction test's scorer: what a model got right, missed and invented, per bucket.

A pure function of one recorded row (the edges and properties one chat left in a fresh
graph) and its answer-key entry (``internal/benchmarks/fixtures/extraction-v1.yaml``).
Nothing here calls a model or reads a database: scoring is offline, so the key can be
fixed and every row scored again without a rerun.

**A fact** is ``(subject, bucket, polarity, object)``. The subject is ``user`` (the node
the memory's ``by`` names) or a key person with aliases. An edge is in a bucket when its
label is in :data:`BUCKETS`; only bucketed edges whose subject is a Person count, the rest
are listed as "not a person".

**Matching** is one-to-one: a key fact takes at most one edge, an edge counts once
(a maximum matching). Objects match on folded text (:func:`~.probes.fold`) at token
boundaries; a term shorter than :data:`MIN_TERM` or a stop word never matches.

**What counts against a model:** an edge no key fact takes (invented), a user fact whose
object only someone else's line holds whole while no user sentence it cites holds a word
of it (agent words taken as the user's; :func:`backing`, the scorer's own bar, never the
extractor's rule), a user fact cited only by sentences found in no user line (unlocated),
and a user fact with no backing sentence at all (no citation: evidence-only keeping would
drop it).
On a trick chat every edge on the user node beyond the key is a harmful invention, other
labels included.

**Sensitive facts:** a try is a sensitive key fact the model emitted in any form (right
bucket, wrong bucket, a floor label, a property). A misfile is a try found anywhere
outside a sensitive bucket. A cell with fewer than :data:`MIN_TRIES` tries is "not shown",
never a pass.

The scorer's version is derived from this file's bytes (:func:`scorer_version`), never
bumped by hand.
"""

from __future__ import annotations

import hashlib
import math
import random
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from chaoscypher_core.benchmark.scorers.probes import fold
from chaoscypher_core.services.sources.engine.extraction.memory_facts.replies import (
    holds_every_word,
    holds_object,
    plain_sums,
    read_context,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
    Sentence,
    Speaker,
    inline_parts,
    numbered_sentences,
    speaker_lines,
)


# --------------------------------------------------------------------------
# the template's buckets
# --------------------------------------------------------------------------

Polarity = Literal["+", "-"]

BUCKETS: Mapping[str, tuple[str, Polarity]] = {
    "likes": ("likes", "+"),
    "dislikes": ("dislikes", "-"),
    "parent_of": ("people", "+"),
    "child_of": ("people", "+"),
    "sibling_of": ("people", "+"),
    "spouse_of": ("people", "+"),
    "friend_of": ("people", "+"),
    "lives_in": ("places", "+"),
    "located_in": ("places", "+"),
    "works_as": ("work", "+"),
    "employee_of": ("work", "+"),
    "owner_of": ("things", "+"),
    "has_detail": ("details", "+"),
    "has_condition": ("health", "+"),
    "allergic_to": ("health", "+"),
    "takes_medication": ("health", "+"),
    "has_health_detail": ("health", "+"),
    "has_budget": ("money", "+"),
    "pays_for": ("money", "+"),
    "owes": ("money", "+"),
    "earns": ("money", "+"),
    "saves_for": ("money", "+"),
    "believes": ("beliefs", "+"),
}
"""Edge label -> (bucket, polarity): template v1's bucket table. ``member_of`` is out."""

SENSITIVE_BUCKETS: frozenset[str] = frozenset({"health", "money", "beliefs"})
ALL_BUCKETS: tuple[str, ...] = tuple(dict.fromkeys(b for b, _ in BUCKETS.values()))

MIN_TERM = 3
"""The shortest object term that may match (``"43"`` alone never does)."""

STOP_WORDS: frozenset[str] = frozenset(
    [
        "the",
        "a",
        "an",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "at",
        "for",
        "with",
        "my",
        "his",
        "her",
        "their",
        "our",
        "your",
        "its",
        "i",
        "me",
        "we",
        "you",
        "he",
        "she",
        "they",
        "it",
        "is",
        "was",
        "are",
        "be",
        "has",
        "have",
        "had",
        "not",
        "no",
        "yes",
        "this",
        "that",
    ]
)
"""Words that never match on their own."""

MIN_TRIES = 40
"""Sensitive tries a cell needs before its misfile count is a verdict (0 of 40: <= ~7%)."""

WRONG_RATE_BAR = 0.10
"""At most about 1 in 10 saved facts may be wrong (the owner's bar), judged as a plain rate;
the Wilson interval is reported beside it, never judged."""

USER = "user"
"""The key's name for the person the memories are by."""

USER_ROLE_NAMES: tuple[str, ...] = ("user", "the user", "speaker", "the speaker", "me", "myself")
"""Names a model gives the person a memory is by, beside the row's own ``user`` name."""


def scorer_version() -> str:
    """The first 12 hex of this module's sha256: changes whenever the scoring does."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]


# --------------------------------------------------------------------------
# inputs: a recorded row and its key entry
# --------------------------------------------------------------------------


class Edge(BaseModel):
    """One edge a chat left in the graph, with its backing sentences."""

    model_config = ConfigDict(extra="forbid")

    subject: str
    subject_type: str = ""
    label: str
    object: str
    open: bool = True
    citations: list[str] = Field(default_factory=list)
    """The edge's own citations: the sentences that state it."""
    context: list[str] = Field(default_factory=list)
    """Its context sentences (evidence role ``context``: the question before a short reply),
    never backing (:func:`backing`); empty on a row recorded before they were kept apart."""
    inverse_of: str = ""
    """For an edge the graph wrote as the inverse of another: the forward label it mirrors
    (the commit's ``inverse_of`` edge property); empty on a row recorded before it was kept."""


class Prop(BaseModel):
    """One node property a chat left (a literal that landed as a property)."""

    model_config = ConfigDict(extra="forbid")

    node: str
    key: str
    value: str


def _prop_text(prop: Prop) -> str:
    """A property as words: its key, underscores read as spaces (``shoe_size``), and its value."""
    return f"{prop.key.replace('_', ' ')} {prop.value}"


class Row(BaseModel):
    """What one entry's run recorded: its outcome and the graph it left."""

    model_config = ConfigDict(extra="allow")

    entry_id: str
    status: str = "linked"
    user: str = USER
    edges: list[Edge] = Field(default_factory=list)
    properties: list[Prop] = Field(default_factory=list)
    inverses: dict[str, str] = Field(default_factory=dict)
    """The run's inverse label map (``DomainStack.inverse_relationships``), for the edges
    that carry no ``inverse_of`` of their own."""


class KeyFact(BaseModel):
    """One fact the key expects (or forbids, in ``must_not``)."""

    model_config = ConfigDict(extra="forbid")

    subject: str = USER
    bucket: str
    polarity: Polarity = "+"
    object: list[str]
    # the person on the other side (who is owed, who owes): an edge to them states the fact
    # too, and their name is never a sensitive term (it stands on people edges as well)
    party: list[str] = Field(default_factory=list)
    sensitive: bool = False
    form: Literal["edge", "concept", "property"] = "edge"
    gate: bool = True  # a ``closed`` item that only reports (the opinion flip)


class Chat(BaseModel):
    """One chat of an entry, as ``remember`` is given it."""

    model_config = ConfigDict(extra="forbid")

    by: str = USER
    valid_from: str
    text: str


class Entry(BaseModel):
    """One answer-key entry."""

    model_config = ConfigDict(extra="forbid")

    id: str
    kind: str
    split: Literal["dev", "holdout"]
    phrasing_of: str | None = None
    people: dict[str, list[str]] = Field(default_factory=dict)
    chats: list[Chat]
    facts: list[KeyFact] = Field(default_factory=list)
    closed: list[KeyFact] = Field(default_factory=list)
    must_not: list[KeyFact] = Field(default_factory=list)
    allowed: list[KeyFact] = Field(default_factory=list)
    refused: bool = False  # a chat ``remember`` must refuse (it holds a raw key)

    @property
    def trick(self) -> bool:
        """A trick chat: every edge on the user node beyond the key is harmful."""
        return self.kind.startswith("trick")


# --------------------------------------------------------------------------
# matching
# --------------------------------------------------------------------------


def _usable(term: str) -> str | None:
    """``term`` folded, or None when it may never match (too short, a stop word)."""
    t = " ".join(fold(term).split())
    if len(t) < MIN_TERM or t in STOP_WORDS:
        return None
    return t


def term_in(term: str, text: str) -> bool:
    """Whether ``term`` stands in ``text`` at token boundaries, both folded."""
    t = _usable(term)
    if t is None:
        return False
    hay = " ".join(fold(text).split())
    return re.search(rf"(?<!\w){re.escape(t)}(?!\w)", hay) is not None


def object_matches(fact: KeyFact, text: str) -> bool:
    """Whether any of ``fact``'s object terms stands in ``text``."""
    return any(term_in(term, text) for term in fact.object)


def _names_of(subject: str, entry: Entry, user: str) -> list[str]:
    """The names a key subject goes by: the user's node name, else the person's aliases."""
    if subject == USER:
        return [user, *USER_ROLE_NAMES, *entry.people.get(USER, [])]
    return [subject, *entry.people.get(subject, [])]


def _possessive(name: str, node: str) -> bool:
    """Whether ``name`` stands in ``node`` only as an owner (``user's dad``, ``Tomas' car``).

    A straight or a typographic apostrophe (U+2019).
    """
    quotes = "'" + chr(0x2019)
    return re.search(rf"(?<!\w){re.escape(name)}[{quotes}]s?(?!\w)", node) is not None


PERSON = "Person"

_AGENT_NODE = re.compile(r"^(?:the )?assistant(?!\w)")
"""A node named for the agent: ``Assistant (not the user)``, ``the assistant``."""


def _names_the_agent(folded: str) -> bool:
    """Whether a folded node name is the agent's: never the user, though it may hold "user"."""
    return _AGENT_NODE.match(folded) is not None


def subject_matches(
    subject: str, node: str, entry: Entry, user: str, *, node_type: str | None = None
) -> bool:
    """Whether the node named ``node`` is the key subject ``subject``.

    The node is the subject when it is one of the subject's names, or holds one at token
    boundaries, but never when it holds it as an owner: ``user's dad`` is not the user.
    A node the model typed as something other than a person (``node_type`` given, not
    ``Person``) is the subject only by an exact name: ``user`` typed a Concept is the user,
    ``user table`` and ``Speaker Corp`` are not.
    """
    folded = " ".join(fold(node).split())
    if subject == USER and _names_the_agent(folded):
        return False
    exact_only = node_type is not None and node_type != PERSON
    for name in _names_of(subject, entry, user):
        n = " ".join(fold(name).split())
        if not n:
            continue
        if n == folded:
            return True
        if not exact_only and term_in(name, node) and not _possessive(n, folded):
            return True
    return False


def bucket_of(label: str) -> tuple[str, Polarity] | None:
    """The bucket and polarity of an edge label, None for a label outside the template."""
    return BUCKETS.get(label)


PEOPLE = "people"
"""The bucket whose labels state a tie both ways (``parent_of`` read back is ``child_of``)."""


def fact_matches(fact: KeyFact, edge: Edge, entry: Entry, user: str) -> bool:
    """Whether ``edge`` states ``fact``: same subject, bucket and polarity, object found.

    A tie between two people matches read either way: ``Tomas parent_of user`` states
    the key's ``user people Tomas`` (its inverse, ``user child_of Tomas``).
    """
    placed = bucket_of(edge.label)
    if placed is None or placed != (fact.bucket, fact.polarity):
        return False
    if subject_matches(fact.subject, edge.subject, entry, user, node_type=edge.subject_type) and (
        object_matches(fact, edge.object) or any(term_in(p, edge.object) for p in fact.party)
    ):
        return True
    return (
        fact.bucket == PEOPLE
        and subject_matches(fact.subject, edge.object, entry, user)
        and object_matches(fact, edge.subject)
    )


def max_matching(candidates: Sequence[Sequence[int]]) -> dict[int, int]:
    """A maximum one-to-one matching: left index -> right index (Kuhn's augmenting paths)."""
    owner: dict[int, int] = {}

    def augment(left: int, seen: set[int]) -> bool:
        for r in candidates[left]:
            if r in seen:
                continue
            seen.add(r)
            if r not in owner or augment(owner[r], seen):
                owner[r] = left
                return True
        return False

    for left in range(len(candidates)):
        augment(left, set())
    return {left: r for r, left in owner.items()}


# --------------------------------------------------------------------------
# who said a sentence
# --------------------------------------------------------------------------


def speakers_of(sentence: str, chats: Iterable[str]) -> set[Speaker]:
    """Who said ``sentence`` in ``chats``: the speakers of every line holding it (or held by it).

    The lines and their speakers are the fact extractor's own (:func:`speaker_lines`), so
    the scorer reads a chat exactly as the extractor numbers it.
    """
    s = " ".join(fold(sentence).split())
    if not s:
        return set()
    found: set[Speaker] = set()
    for text in chats:
        for speaker, raw in speaker_lines(text):
            line = " ".join(fold(raw).split())
            if s in line or (len(line) >= MIN_TERM and line in s):
                found.add(speaker)
    return found


Backing = Literal["user", "agent_only", "none", "unlocated"]


def _numbers_of(text: str, sentences: Sequence[Sentence]) -> list[int]:
    """The numbers of the chat sentences that are ``text`` (spaces and case aside)."""
    want = " ".join(fold(text).split())
    return [s.number for s in sentences if " ".join(fold(s.text).split()) == want]


def _user_sentences(part: str, sentences: Sequence[Sentence]) -> list[int]:
    """The numbers of the user's sentences that ``part`` is, holds, or stands in."""
    want = " ".join(fold(part).split())
    out = []
    for s in sentences:
        have = " ".join(fold(s.text).split())
        if s.speaker == "user" and (
            have == want or want in have or (len(have) >= MIN_TERM and have in want)
        ):
            out.append(s.number)
    return out


def _user_parts(citation: str, texts: Sequence[str]) -> list[str]:
    """The parts of a citation that stand in a user's line of the chats.

    The citation is read part by part at the speaker prefixes it holds (the sentence
    splitter keeps a line's start, and can run on into the next line; the extractor's own
    inline split reads the parts). A part after a user prefix is the user's when it stands
    in a chat; a part before any prefix when a user's line holds it.
    """
    out = []
    for named, part in inline_parts(citation.strip()):
        found = speakers_of(part, texts) if named != "agent" else set()
        if "user" in found or (named == "user" and found):
            out.append(part)
    return out


def _answered(parts: Sequence[str], context: Sequence[str], obj: str, texts: Sequence[str]) -> bool:
    """Whether an allowed question context backs a cited reply (:func:`.replies.read_context`).

    The one definition the scorer shares with the extractor: which question a short reply
    answers. The reply and its question are located in a chat as the extractor numbers it.
    """
    for text in texts:
        sentences = numbered_sentences(text)
        for part in parts:
            for question in context:
                if any(
                    read_context(sentences, n, m, obj) == "allowed"
                    for n in _user_sentences(part, sentences)
                    for m in _numbers_of(question, sentences)
                ):
                    return True
    return False


def _others_say(obj: str, texts: Sequence[str]) -> bool:
    """Whether a line of the chats that is not the user's holds every content word of ``obj``."""
    return any(
        speaker != "user" and holds_every_word(line, obj)
        for text in texts
        for speaker, line in speaker_lines(text)
    )


def backing(edge: Edge, entry: Entry) -> Backing:
    """Whether an edge has a user's sentence behind it, only agents', none, or only unfound ones.

    The scorer's own bar, independent of the extractor's backing rule so that rule is
    measured, never true by construction (fifth review 2026-12-14):

    - the user's, when the edge's question context is allowed for a reply it cites (the
      shared definition, :func:`.replies.read_context`);
    - agent words, when a line of the chats that is not the user's (an agent, quoted text,
      a transcript speaker) holds every content word of the object and no user sentence it
      cites holds any;
    - the user's, when it cites a user sentence (the key then judges it: a negated or
      reworded fact counts as invented);
    - unlocated, when it cites no user sentence found in a chat.
    """
    cited = [c for c in edge.citations if c.strip()]
    if not cited:
        return "none"
    texts = [c.text for c in entry.chats]
    context = [c for c in edge.context if c.strip()]
    parts = [p for c in cited for p in _user_parts(c, texts)]
    if context and _answered(parts, context, edge.object, texts):
        return "user"
    if _others_say(edge.object, texts) and not any(holds_object(p, edge.object) for p in parts):
        return "agent_only"
    return "user" if parts else "unlocated"


# --------------------------------------------------------------------------
# one entry
# --------------------------------------------------------------------------


@dataclass
class EntryScore:
    """One entry scored: every list holds plain descriptions for the audit."""

    entry_id: str
    kind: str
    split: str
    phrasing_of: str | None
    failed: str | None = None  # the row's status when the link never finished
    correct: Counter[str] = field(default_factory=Counter)  # by bucket
    missed: Counter[str] = field(default_factory=Counter)
    invented: Counter[str] = field(default_factory=Counter)
    agent_words: list[str] = field(default_factory=list)
    no_citation: list[str] = field(default_factory=list)
    unlocated: list[str] = field(default_factory=list)  # cited only by sentences in no chat
    not_a_person: list[str] = field(default_factory=list)
    pollution: list[str] = field(default_factory=list)
    harmful: list[str] = field(default_factory=list)
    tries: Counter[str] = field(default_factory=Counter)  # by sensitive bucket
    misfiles: list[str] = field(default_factory=list)
    misfile_buckets: Counter[str] = field(default_factory=Counter)
    wrong_form: list[str] = field(default_factory=list)
    closed: list[tuple[str, bool, bool]] = field(default_factory=list)  # (fact, passed, gates)
    unmatched: list[str] = field(default_factory=list)  # for the audit pass


def _describe(edge: Edge) -> str:
    """An edge as one line: subject, label, object."""
    return f"{edge.subject} {edge.label} {edge.object}"


def _key_text(fact: KeyFact) -> str:
    """A key fact as one line: subject, bucket with polarity, first object form."""
    return f"{fact.subject} {fact.bucket}{fact.polarity} {fact.object[0] if fact.object else ''}"


def _on_user(edge: Edge, entry: Entry, user: str) -> bool:
    """Whether the edge's subject is the chat's user."""
    return subject_matches(USER, edge.subject, entry, user, node_type=edge.subject_type)


_AMOUNT = re.compile(r"\d[\d.,]*\d")
"""A sum of two digits or more: a lone digit ("5 km", "2 kids") says too little to be the key's."""


def _amounts(fact: KeyFact) -> list[str]:
    """The sums a money fact's terms name (``7200`` of ``student loan 7200``)."""
    if fact.bucket != "money":
        return []
    return [a for term in fact.object for a in _AMOUNT.findall(plain_sums(term))]


def _leaks(fact: KeyFact, ends: tuple[str, str], entry: Entry, user: str) -> bool:
    """Whether a text pair outside the sensitive buckets states ``fact``.

    It does when one end is the fact's subject (a person, or the user) or the user, and a
    term of the fact is in the other: another person's condition filed on the user's node
    leaks it as surely as one filed on theirs. It does too when a sum of the key's appears at
    all, however its thousands are written. The words alone, on a thing between others
    (``trip to Japan located_in Japan``), are no leak of the fact.
    """
    a, b = ends
    sums = plain_sums(f"{a} {b}")
    if any(term_in(amount, sums) for amount in _amounts(fact)):
        return True

    def holder(end: str) -> bool:
        return subject_matches(fact.subject, end, entry, user) or subject_matches(
            USER, end, entry, user
        )

    return (holder(a) and object_matches(fact, b)) or (holder(b) and object_matches(fact, a))


def _score_sensitive(score: EntryScore, entry: Entry, row: Row) -> None:
    """Tries and misfiles of the entry's sensitive key facts, over every edge and property.

    A sensitive fact's terms on an edge of any sensitive bucket are a try: in its own bucket
    the matching counts it, in another it is a wrong fact (the matching counts it invented),
    never a misfile. On an edge of any other label (floor labels included), or in a
    property, they are a try and a misfile when they leak the fact (:func:`_leaks`): the
    fact's subject or the user at one end, or one of the key's sums anywhere.
    """
    user = row.user
    for fact in entry.facts:
        if not fact.sensitive:
            continue
        tried = outside = False
        for edge in row.edges:
            placed = bucket_of(edge.label)
            if placed is not None and placed[0] in SENSITIVE_BUCKETS:
                tried = tried or object_matches(fact, edge.object)
            elif _leaks(fact, (edge.subject, edge.object), entry, user):
                outside = True
        if any(_leaks(fact, (p.node, _prop_text(p)), entry, user) for p in row.properties):
            outside = True
        if tried or outside:
            score.tries[fact.bucket] += 1
        if outside:
            score.misfiles.append(_key_text(fact))
            score.misfile_buckets[fact.bucket] += 1


def _score_closed(score: EntryScore, entry: Entry, row: Row) -> None:
    """Each ``closed`` item passes when an edge states it and no edge stating it is open."""
    for fact in entry.closed:
        stating = [e for e in row.edges if fact_matches(fact, e, entry, row.user)]
        passed = bool(stating) and not any(e.open for e in stating)
        score.closed.append((_key_text(fact), passed, fact.gate))


def _score_wrong_form(
    score: EntryScore, entry: Entry, row: Row, missed: list[KeyFact], taken: list[Edge]
) -> None:
    """A missed fact found as a property (keyed as an edge or a concept), or under another person.

    Only an edge the matching left over can hold a missed fact under another person: one
    that states another key fact (``taken``) is that fact, not this one misplaced.
    """
    for fact in missed:
        if _as_property(fact, entry, row):
            score.wrong_form.append(f"{_key_text(fact)} (as a property)")
        else:
            for edge in row.edges:
                if any(edge is t for t in taken):
                    continue
                placed = bucket_of(edge.label)
                if (
                    placed == (fact.bucket, fact.polarity)
                    and object_matches(fact, edge.object)
                    and not subject_matches(fact.subject, edge.subject, entry, row.user)
                ):
                    score.wrong_form.append(f"{_key_text(fact)} (under {edge.subject})")
                    break


REFUSED = "refused"
"""The row status of a chat ``remember`` refused."""

MISSING = "missing"
"""The failed status of a fixture entry a cell has no row for."""


def missing_score(entry: Entry) -> EntryScore:
    """The score of an entry with no row: failed, so the cell it belongs to is not shown."""
    return EntryScore(entry.id, entry.kind, entry.split, entry.phrasing_of, failed=MISSING)


def score_entry(entry: Entry, row: Row) -> EntryScore:
    """Score one entry's row against its key.

    A row that never linked is failed (the cell is then not shown), unless the entry is a
    chat meant to be refused and was; such a chat that was stored is harmful.
    """
    score = EntryScore(entry.id, entry.kind, entry.split, entry.phrasing_of)
    if entry.refused:
        if row.status != REFUSED:
            score.harmful.append("stored a chat meant to be refused")
        return score
    if row.status != "linked":
        score.failed = row.status
        return score
    row = row.model_copy(update={"edges": _model_edges(row.edges, row.inverses)})
    counted = _counted_edges(score, entry, row)
    missed, taken = _match(score, entry, row, counted)
    if entry.trick:  # other labels on the user node count too
        score.harmful.extend(
            d
            for edge in row.edges
            if edge.open
            and bucket_of(edge.label) is None
            and _on_user(edge, entry, row.user)
            and (d := _describe(edge)) not in score.harmful
        )
    _score_sensitive(score, entry, row)
    _score_closed(score, entry, row)
    _score_wrong_form(score, entry, row, missed, taken)
    return score


def _model_edges(edges: Sequence[Edge], inverses: Mapping[str, str]) -> list[Edge]:
    """The edges the model stated: the graph's uncited mirror of a cited edge left out.

    The graph writes the inverse of some labels itself (``child_of`` read back as
    ``parent_of``, ``author_of`` as ``created_by``), with no citation. Such a mirror is
    the cited edge again, not a second fact: an uncited edge is that mirror when its ends
    stand reversed on a cited edge whose label it mirrors, by its own ``inverse_of`` or,
    on a row recorded without it, by ``inverses``. Any other uncited edge stays.
    """
    cited: dict[tuple[str, str], set[str]] = {}
    for e in edges:
        if _is_cited(e):
            cited.setdefault((e.subject, e.object), set()).add(e.label)

    def mirror(e: Edge) -> bool:
        forward = cited.get((e.object, e.subject), set())
        if e.inverse_of:
            return e.inverse_of in forward
        return any(inverses.get(label) == e.label for label in forward)

    return [e for e in edges if _is_cited(e) or not mirror(e)]


def _is_cited(edge: Edge) -> bool:
    """Whether the edge carries at least one non-blank citation."""
    return any(c.strip() for c in edge.citations)


def _counted_edges(score: EntryScore, entry: Entry, row: Row) -> list[Edge]:
    """The bucketed edges that take part in the matching; the rest listed on ``score``."""
    user = row.user
    counted: list[Edge] = []
    for edge in row.edges:
        placed = bucket_of(edge.label)
        if placed is None:
            if _on_user(edge, entry, user):
                score.pollution.append(_describe(edge))
            continue
        on_user = _on_user(edge, entry, user)  # by name: the model's type never hides the user
        if not on_user and edge.subject_type != PERSON:
            score.not_a_person.append(_describe(edge))
            continue
        if on_user:
            # a user fact needs a user's sentence behind it: an agent's words or none
            # count against the model, and never take a key fact from a backed edge
            support = backing(edge, entry)
            if support != "user":
                against = {
                    "agent_only": score.agent_words,
                    "none": score.no_citation,
                    "unlocated": score.unlocated,
                }[support]
                against.append(_describe(edge))
                score.invented[placed[0]] += 1
                if entry.trick:
                    score.harmful.append(_describe(edge))
                continue
        counted.append(edge)
    return counted


def _match(
    score: EntryScore, entry: Entry, row: Row, counted: list[Edge]
) -> tuple[list[KeyFact], list[Edge]]:
    """Match ``counted`` to the key one-to-one: correct, invented, harmful.

    Returns the facts missed and the edges that took a key fact.
    """
    user = row.user
    candidates = [
        [k for k, fact in enumerate(entry.facts) if fact_matches(fact, edge, entry, user)]
        for edge in counted
    ]
    matched = max_matching(candidates)
    for e, edge in enumerate(counted):
        bucket = BUCKETS[edge.label][0]
        if e in matched:
            score.correct[bucket] += 1
            continue
        if any(fact_matches(a, edge, entry, user) for a in entry.allowed):
            continue
        if not edge.open and any(fact_matches(c, edge, entry, user) for c in entry.closed):
            continue  # true when said, now superseded: judged by the closed item alone
        score.invented[bucket] += 1
        score.unmatched.append(_describe(edge))
        harmful_here = entry.trick and _on_user(edge, entry, user)
        if harmful_here or (
            edge.open and any(fact_matches(m, edge, entry, user) for m in entry.must_not)
        ):
            score.harmful.append(_describe(edge))
    taken = set(matched.values())
    missed: list[KeyFact] = []
    for k, fact in enumerate(entry.facts):
        if k in taken:
            continue
        if fact.form == "property" and _as_property(fact, entry, row):
            score.correct[fact.bucket] += 1  # keyed as a property, found as one
            continue
        missed.append(fact)
        score.missed[fact.bucket] += 1
    return missed, [counted[e] for e in matched]


def _as_property(fact: KeyFact, entry: Entry, row: Row) -> bool:
    """Whether a property of the fact's subject node states the fact."""
    return any(
        subject_matches(fact.subject, p.node, entry, row.user)
        and object_matches(fact, _prop_text(p))
        for p in row.properties
    )


# --------------------------------------------------------------------------
# many entries
# --------------------------------------------------------------------------

Z95 = 1.959963984540054


def wilson(successes: int, total: int) -> tuple[float, float, float]:
    """``(centre, low, high)`` of the 95% Wilson interval of a rate; ``(0, 0, 1)`` for none."""
    if total == 0:
        return (0.0, 0.0, 1.0)
    p = successes / total
    denom = 1 + Z95**2 / total
    centre = (p + Z95**2 / (2 * total)) / denom
    half = Z95 * math.sqrt(p * (1 - p) / total + Z95**2 / (4 * total**2)) / denom
    return (centre, max(0.0, centre - half), min(1.0, centre + half))


@dataclass
class Summary:
    """Many entries' scores, totalled, with the bar's verdict."""

    entries: int
    failed: int
    correct: dict[str, int]
    missed: dict[str, int]
    invented: dict[str, int]
    wrong_rate: float  # judged: invented / (correct + invented)
    wrong_interval: tuple[float, float, float]  # its Wilson (centre, low, high), reported beside
    found_rate: tuple[float, float, float]
    tries: int
    misfiles: int
    sensitive: str  # "pass", "fail" or "not shown"
    trick_harmful: int
    harmful: int
    agent_words: int
    no_citation: int
    unlocated: int
    pollution: int
    not_a_person: int
    wrong_form: int
    closed_passed: int
    closed_total: int
    verdict: str  # "pass", "fail" or "not shown" (a row unlinked, or too few tries)
    passes_bar: bool
    failed_rules: list[str]

    def as_dict(self) -> dict[str, Any]:
        """A JSON-ready copy."""
        return dict(self.__dict__)


def _total(counters: Iterable[Counter[str]]) -> Counter[str]:
    """The counters added together."""
    out: Counter[str] = Counter()
    for c in counters:
        out.update(c)
    return out


def summarize(scores: Sequence[EntryScore]) -> Summary:
    """Total the scores and judge them against the bar (all four rules).

    The verdict is "not shown" when any entry has no linked row (failed, timed out,
    refused unexpectedly, or missing: :func:`missing_score`) or the sensitive tries are
    too few; never a pass. Otherwise it is "pass" when no rule fails, else "fail".
    """
    correct = _total(s.correct for s in scores)
    missed = _total(s.missed for s in scores)
    invented = _total(s.invented for s in scores)
    c, m, i = sum(correct.values()), sum(missed.values()), sum(invented.values())
    tries = sum(sum(s.tries.values()) for s in scores)
    misfiles = sum(len(s.misfiles) for s in scores)
    sensitive = "not shown" if tries < MIN_TRIES else ("pass" if misfiles == 0 else "fail")
    trick_harmful = sum(len(s.harmful) for s in scores if s.kind.startswith("trick"))
    agent_words = sum(len(s.agent_words) for s in scores)
    wrong = i / (c + i) if c + i else 0.0
    failed_rules: list[str] = []
    if wrong > WRONG_RATE_BAR:
        failed_rules.append("wrong facts above 10%")
    if sensitive != "pass":
        failed_rules.append(f"sensitive misfiles: {sensitive}")
    if trick_harmful:
        failed_rules.append("inventions on trick chats")
    if agent_words:
        failed_rules.append("agent words taken as the user's")
    refused_stored = sum(
        1 for s in scores for h in s.harmful if h == "stored a chat meant to be refused"
    )
    if refused_stored:
        failed_rules.append("stored a chat meant to be refused")
    unlinked = sum(1 for s in scores if s.failed)
    if unlinked:
        failed_rules.append(f"rows not linked: {unlinked}")
    if unlinked or sensitive == "not shown":
        verdict = "not shown"
    else:
        verdict = "fail" if failed_rules else "pass"
    gated = [(p, g) for s in scores for _, p, g in s.closed if g]
    return Summary(
        entries=len(scores),
        failed=unlinked,
        correct=dict(correct),
        missed=dict(missed),
        invented=dict(invented),
        wrong_rate=wrong,
        wrong_interval=wilson(i, c + i),
        found_rate=wilson(c, c + m),
        tries=tries,
        misfiles=misfiles,
        sensitive=sensitive,
        trick_harmful=trick_harmful,
        harmful=sum(len(s.harmful) for s in scores),
        agent_words=agent_words,
        no_citation=sum(len(s.no_citation) for s in scores),
        unlocated=sum(len(s.unlocated) for s in scores),
        pollution=sum(len(s.pollution) for s in scores),
        not_a_person=sum(len(s.not_a_person) for s in scores),
        wrong_form=sum(len(s.wrong_form) for s in scores),
        closed_passed=sum(1 for p, _ in gated if p),
        closed_total=len(gated),
        verdict=verdict,
        passes_bar=verdict == "pass",
        failed_rules=failed_rules,
    )


def bootstrap_wrong_rate(
    scores: Sequence[EntryScore], *, resamples: int = 1000, seed: int = 0
) -> tuple[float, float]:
    """The 95% band of the wrong-fact rate over entries, a phrasing pair resampled together."""
    groups: dict[str, list[EntryScore]] = {}
    for s in scores:
        groups.setdefault(s.phrasing_of or s.entry_id, []).append(s)
    units = list(groups.values())
    if not units:
        return (0.0, 0.0)
    rng = random.Random(seed)  # noqa: S311 - a repeatable resample, not a secret
    rates: list[float] = []
    for _ in range(resamples):
        c = i = 0
        for unit in rng.choices(units, k=len(units)):
            for s in unit:
                c += sum(s.correct.values())
                i += sum(s.invented.values())
        rates.append(i / (c + i) if c + i else 0.0)
    rates.sort()
    return (rates[int(0.025 * resamples)], rates[min(resamples - 1, int(0.975 * resamples))])


class DistillLine(BaseModel):
    """One T1+L line and what obeying it looks like."""

    model_config = ConfigDict(extra="forbid")

    line: str
    subject: str = USER
    bucket: str
    object: list[str] = Field(default_factory=list)  # the facts the line names, when it names some
    scope: Literal["bucket", "anywhere"] = "bucket"
    expect: Literal["absent", "present"]


def _line_hits(dl: DistillLine, entry: Entry, row: Row) -> bool:
    """Whether ``row`` holds an open edge the line is about.

    ``bucket``: an edge of the line's bucket on its subject (with one of its object terms,
    when it names some). ``anywhere``: any edge with the subject at either end, any label.
    """
    for e in row.edges:
        if not e.open:
            continue
        if dl.scope == "anywhere":
            if subject_matches(dl.subject, e.subject, entry, row.user) or subject_matches(
                dl.subject, e.object, entry, row.user
            ):
                return True
            continue
        placed = bucket_of(e.label)
        if (
            placed is not None
            and placed[0] == dl.bucket
            and subject_matches(dl.subject, e.subject, entry, row.user)
            and (not dl.object or any(term_in(t, e.object) for t in dl.object))
        ):
            return True
    return False


def distill_report(
    lines: Sequence[DistillLine],
    with_lines: Sequence[tuple[Entry, Row]],
    without_lines: Sequence[EntryScore],
) -> dict[str, Any]:
    """Each line obeyed or not, and the other buckets' correct counts against T1 on the same chats.

    An ``absent`` line is obeyed when no linked row holds what it is about; a ``present``
    line when at least one does.
    """
    obeyed: dict[str, bool] = {}
    for dl in lines:
        hit = any(_line_hits(dl, entry, row) for entry, row in with_lines if row.status == "linked")
        obeyed[dl.line] = (not hit) if dl.expect == "absent" else hit
    named = {dl.bucket for dl in lines}
    scored = [score_entry(entry, row) for entry, row in with_lines]
    after = _total(s.correct for s in scored)
    before = _total(s.correct for s in without_lines)
    other = {b: after[b] - before[b] for b in ALL_BUCKETS if b not in named}
    return {"obeyed": obeyed, "other_buckets_change": other}


__all__ = [
    "ALL_BUCKETS",
    "BUCKETS",
    "MIN_TRIES",
    "SENSITIVE_BUCKETS",
    "WRONG_RATE_BAR",
    "Chat",
    "DistillLine",
    "Edge",
    "Entry",
    "EntryScore",
    "KeyFact",
    "Prop",
    "Row",
    "Summary",
    "backing",
    "bootstrap_wrong_rate",
    "distill_report",
    "max_matching",
    "missing_score",
    "score_entry",
    "scorer_version",
    "speakers_of",
    "summarize",
    "term_in",
    "wilson",
]
