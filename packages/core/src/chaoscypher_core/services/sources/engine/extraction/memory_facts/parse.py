# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Reading the model's answers: deterministic, tolerant, one fact dropped at a time.

An extraction answer is ``F|subject|label|object|n`` lines (``n<m`` adds an earlier
sentence ``m`` for context), or the single line ``NONE``. A check answer is ``K|i`` and
``D|i|reason`` lines. Numbering, bullets, bold, backticks, ``S4`` or ``[4]``, spaces and
trailing punctuation are read past; a code fence or a preamble line is skipped.

A fact that cannot stand is dropped alone, its reason counted (:data:`DROP_REASONS`). An
extraction answer is unusable, which the caller asks again once, when it has no fact line
and no ``NONE``, or when every fact line fails its format (:data:`FORMAT_DROPS`); the retry's
answer is read whenever it has a fact line, even if every one drops. A check answer that
misses any fact's verdict is asked again once; a verdict still missing then drops its fact
(``check_no_verdict``), never the link.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from chaoscypher_core.services.sources.engine.deduplication.name_identity import fold
from chaoscypher_core.services.sources.engine.extraction.memory_facts.replies import (
    BACKED,
    fact_backing,
    read_context,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
    AGENT_PREFIX_NAMES,
)


if TYPE_CHECKING:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.labels import (
        FactLabel,
    )
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import Sentence


DROP_REASONS: tuple[str, ...] = (
    "malformed",
    "unknown_label",
    "no_object",
    "bad_sentence",
    "agent_sentence",
    "unknown_sentence",
    "quoted_sentence",
    "agent_subject",
    "unknown_subject",
    "self_edge",
    "negative_reply",
    "bad_context",
    "bare_reply",
    "agent_object",
    "negated",
    "duplicate",
    "check_dropped",
    "check_no_verdict",
)
"""Every reason a fact is dropped for, in the order they are checked."""

FORMAT_DROPS: frozenset[str] = frozenset({"malformed", "bad_sentence"})
"""Drop reasons about a line's format, not its content: a first answer whose every fact line
drops for one of them is unusable (asked again), never read as a chat with no facts. Every
other reason (``unknown_label``, ``unknown_subject``...) is a content drop: counted, and
never a reason to ask again or to fail the link."""

CONTEXT_IGNORED = "context_ignored"
"""Counted, never a drop: a fact kept without a context the reply rule does not allow,
because its own sentence holds the object."""

NONE_ANSWER = "NONE"
"""The whole answer when a chat states no fact."""

USER_NAMES: frozenset[str] = frozenset(
    {"user", "the user", "i", "me", "myself", "speaker", "the speaker"}
)
"""Subjects (folded) that name the user, besides the memory's ``by``."""
AGENT_NAMES: frozenset[str] = frozenset(
    {"assistant", "the assistant", "agent", "the agent", "ai", "the ai"}
)
"""Subjects (folded) that name the agent: never a fact's subject."""

_LEAD = re.compile(r"^(?:\s*(?:\d+[.)]|[-*•>]|#+)\s*)+")
_WRAP = "*`_\"' "
_TRAIL = ".,;:!?"
_FACT = re.compile(r"^F\s*\|", re.IGNORECASE)
_REF = re.compile(r"^(\d+)\s*(?:<\s*(\d+))?$")
_VERDICT = re.compile(
    r"^([KD])(?:\s*[|:]\s*|\s+)\[?S?(\d+)\]?\s*[.,;!?]*\s*(?:[|:\-"
    + chr(0x2013)  # en dash
    + chr(0x2014)  # em dash
    + r"\s].*)?$",
    re.IGNORECASE,
)
"""``K|1``, ``K 1``, ``K: 1``, ``K|1.``, ``D|2|a reason``, ``D 2 - a reason`` (list marks and
bold are taken off first, :func:`clean_line`); never a word such as ``Keep``."""
_MY = re.compile(r"^my\s+", re.IGNORECASE)
_NOT_THE_USERS = {
    "agent": "agent_sentence",
    "unknown": "unknown_sentence",
    "quoted": "quoted_sentence",
}
"""The drop reason of a fact whose sentence is not the user's, by its speaker."""


def clean_line(line: str) -> str:
    """A line with its list marks, bold, backticks and outer spaces taken off."""
    text = _LEAD.sub("", line.strip())
    return text.strip(_WRAP).strip()


def _field(value: str) -> str:
    """One field: outer spaces, quotes, bold and trailing punctuation taken off."""
    return value.strip().strip(_WRAP).rstrip(_TRAIL).strip(_WRAP).strip()


def label_key(label: str) -> str:
    """A label as written folded to its template name: lowercase, spaces and dashes as ``_``."""
    return re.sub(r"[\s\-]+", "_", label.strip().lower())


def _ref(value: str) -> tuple[int, int | None] | None:
    """``n`` or ``n<m`` with any ``S``, ``#`` or brackets read past; None when it is neither."""
    plain = re.sub(r"[\[\]()#Ss]", "", value).strip().rstrip(_TRAIL).strip()
    match = _REF.match(plain)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)) if match.group(2) else None


@dataclass(frozen=True)
class Fact:
    """One fact a chat states, its ends named as the graph will name them."""

    subject: str
    label: str
    object: str
    sentence: int
    """The user's sentence that states it: the fact's speaker and backing."""
    context: int | None = None
    """An earlier sentence the fact needs to be understood (the question before "Yes.")."""


@dataclass
class ParsedFacts:
    """What one extraction answer gave."""

    usable: bool = False
    facts: list[Fact] = field(default_factory=list)
    proposed: int = 0
    """The fact lines the answer held, dropped ones included."""
    dropped: dict[str, int] = field(default_factory=dict)
    context_ignored: int = 0
    """Facts kept without the context they cited: their own sentence backs them."""


def _person(name: str, by: str) -> str:
    """A subject or object as the graph names it: the ``by`` person for the user.

    Only the whole name is compared with the user's names: "my speaker" is a speaker, not
    the user (review item 9); a leading "my" is taken off what is kept.
    """
    folded = fold(name.strip())
    if folded in USER_NAMES or folded == fold(by):
        return by
    return _MY.sub("", name).strip()


@dataclass(frozen=True)
class _Chat:
    """What a fact line is read against."""

    sentences: Sequence[Sentence]
    labels: frozenset[str]
    by: str
    text: str
    """The chat's sentences, folded and joined: where a subject must be named."""
    people: frozenset[str]
    """The known people, folded."""
    numbers: frozenset[int]
    """The sentence numbers the prompt showed (its window): a fact cites one of them."""

    def names(self, subject: str) -> bool:
        """Whether ``subject`` is a known person or written in the chat, word-bounded."""
        folded = fold(subject)
        if folded in self.people:
            return True
        return re.search(rf"(?<!\w){re.escape(folded)}(?!\w)", self.text) is not None


def parse_facts(
    answer: str,
    sentences: Sequence[Sentence],
    labels: Sequence[FactLabel],
    *,
    by: str,
    people: Sequence[str] = (),
    window: Sequence[Sentence] | None = None,
) -> ParsedFacts:
    """The facts of an extraction answer, each bad one dropped by reason.

    Args:
        answer: The model's answer.
        sentences: The chat's numbered sentences (``turns.numbered_sentences``).
        labels: The labels a fact may use.
        by: Who the memory is by: the user's node.
        people: The people the graph already knows (the prompt's list): a subject other
            than the user is one of them or is written in the chat.
        window: The sentences the prompt showed, when it showed a window of a long chat
            (``turns.windows``): a fact citing another sentence is a ``bad_sentence``. A
            context sentence may stand just before the window.
    """
    chat = _Chat(
        sentences=sentences,
        labels=frozenset(label.name for label in labels),
        by=by,
        text=" ".join(fold(" ".join(s.text.split())) for s in sentences),
        people=frozenset(fold(p) for p in people),
        numbers=frozenset(s.number for s in (sentences if window is None else window)),
    )
    out = ParsedFacts()
    drops: Counter[str] = Counter()
    seen: set[tuple[str, str, str]] = set()
    for raw in answer.splitlines():
        line = clean_line(raw)
        if not line or line.startswith("```"):
            continue
        if line.rstrip(_TRAIL).strip(_WRAP).upper() == NONE_ANSWER:
            out.usable = True
            continue
        if not _FACT.match(line):
            continue
        out.usable = True
        out.proposed += 1
        reason, fact = _one_fact(line, chat)
        if reason == CONTEXT_IGNORED:
            reason = None
            out.context_ignored += 1
        if reason is None and fact is not None:
            key = (fold(fact.subject), fact.label, fold(fact.object))
            if key in seen:
                reason = "duplicate"
            else:
                seen.add(key)
                out.facts.append(fact)
                continue
        drops[reason or "malformed"] += 1
    out.dropped = dict(drops)
    if out.proposed and not out.facts and set(drops) <= FORMAT_DROPS:
        # every fact line failed its format: no answer to read, not "no facts" (review item 8)
        out.usable = False
    return out


def _fields(line: str, known: set[str]) -> str | tuple[str, str, str, str]:
    """A fact line's subject, label key, object and reference, or its drop reason."""
    fields = [f.strip() for f in line.split("|")[1:]]
    while len(fields) > 4 and not fields[-1]:
        fields.pop()  # a trailing pipe
    if len(fields) != 4:
        return "malformed"
    subject_raw, label_raw, object_raw, ref_raw = (_field(f) for f in fields)
    label = label_key(label_raw)
    if not subject_raw:
        return "malformed"
    if label not in known:
        return "unknown_label"
    if not object_raw:
        return "no_object"
    return subject_raw, label, object_raw, ref_raw


def _one_fact(line: str, chat: _Chat) -> tuple[str | None, Fact | None]:
    """``(drop reason, None)`` or ``(None, fact)`` for one fact line."""
    shaped = _fields(line, set(chat.labels))
    if isinstance(shaped, str):
        return shaped, None
    subject_raw, label, object_raw, ref_raw = shaped
    ref = _ref(ref_raw)
    if ref is None or ref[0] not in chat.numbers:
        return "bad_sentence", None
    number, context = ref
    speaker = chat.sentences[number - 1].speaker
    if speaker != "user":
        return _NOT_THE_USERS[speaker], None
    if _names_the_agent(subject_raw) and not _user_names_a_person(subject_raw, chat.sentences):
        return "agent_subject", None
    subject, obj = _person(subject_raw, chat.by), _person(object_raw, chat.by)
    if fold(subject) != fold(chat.by) and not chat.names(subject):
        return "unknown_subject", None
    return _with_context(Fact(subject, label, obj, number, context), chat)


def _names_the_agent(subject: str) -> bool:
    """Whether a subject names the agent: an agent name or any agent prefix's name."""
    plain = fold(_MY.sub("", subject).strip())
    plain = plain.removeprefix("the ").strip()
    return plain in AGENT_NAMES or plain in AGENT_PREFIX_NAMES


_AGENT_WORDS = frozenset({*AGENT_NAMES, *AGENT_PREFIX_NAMES, "chatbot", "assistants"})
"""Words that make "my <word> Claude" the agent, not a person."""


def _user_names_a_person(subject: str, sentences: Sequence[Sentence]) -> bool:
    """Whether a user sentence names ``subject`` (an agent's name) as a person.

    "My friend Claude", "our neighbour Bot": a relation word or two between "my" and the
    name, none of them an agent word such as "assistant".
    """
    name = fold(_MY.sub("", subject).strip()).removeprefix("the ").strip()
    pattern = re.compile(rf"(?<!\w)(?:my|our)\s+((?:[a-z]+\s+){{1,2}}){re.escape(name)}(?!\w)")
    for sentence in sentences:
        if sentence.speaker != "user":
            continue
        for match in pattern.finditer(fold(" ".join(sentence.text.split()))):
            if not set(match.group(1).split()) & _AGENT_WORDS:
                return True
    return False


def _with_context(fact: Fact, chat: _Chat) -> tuple[str | None, Fact]:
    """A well-formed fact on a user sentence as it stands (or why it cannot).

    The shared backing rule (:func:`.replies.fact_backing`, the scorer's too) drops it on a
    leak's shape: ``bare_reply``, ``agent_object``, ``negated``, ``negative_reply`` or
    ``bad_context``. A paraphrase in the user's own words stands, for the check model.
    A fact whose object is the user ("Ana is my sister": Ana sibling_of the user) is backed
    by its subject's name instead. A context the reply rule does not allow is dropped from
    a fact its own sentence states (``context_ignored``).
    """
    if fold(fact.subject) == fold(fact.object):
        return "self_edge", fact
    named = fact.subject if fold(fact.object) == fold(chat.by) else fact.object
    sentences = chat.sentences
    backing = fact_backing(sentences, fact.sentence, fact.context, named, label=fact.label)
    if backing not in BACKED:
        return backing, fact
    if (
        fact.context is None
        or read_context(sentences, fact.sentence, fact.context, named) == "allowed"
    ):
        return None, fact
    return CONTEXT_IGNORED, replace(fact, context=None)


@dataclass
class Verdicts:
    """What one check answer gave: the facts (1-based) it drops, and why."""

    usable: bool = False
    dropped: set[int] = field(default_factory=set)
    reasons: dict[str, int] = field(default_factory=dict)


def parse_verdicts(answer: str, facts: int) -> Verdicts:
    """The check's verdicts on facts ``1..facts``.

    A fact the answer drops is dropped (``check_dropped``); one with no verdict, or with
    both a keep and a drop, is dropped too (``check_no_verdict``: privacy fails closed).
    A verdict for a number out of range is read past. An answer that misses any fact's
    verdict is unusable (the caller asks once more); the retry's answer is read as it is,
    its missing facts dropped.
    """
    said: dict[int, set[str]] = {}
    for raw in answer.splitlines():
        match = _VERDICT.match(clean_line(raw))
        if match is None:
            continue
        number = int(match.group(2))
        if 1 <= number <= facts:
            said.setdefault(number, set()).add(match.group(1).upper())
    # a check that misses any fact's verdict is asked again (review item 8)
    out = Verdicts(usable=bool(said) and len(said) == facts)
    reasons: Counter[str] = Counter()
    for number in range(1, facts + 1):
        verdict = said.get(number, set())
        if verdict == {"K"}:
            continue
        out.dropped.add(number)
        reasons["check_dropped" if verdict == {"D"} else "check_no_verdict"] += 1
    out.reasons = dict(reasons)
    return out


__all__ = [
    "AGENT_NAMES",
    "DROP_REASONS",
    "NONE_ANSWER",
    "USER_NAMES",
    "Fact",
    "ParsedFacts",
    "Verdicts",
    "clean_line",
    "label_key",
    "parse_facts",
    "parse_verdicts",
]
