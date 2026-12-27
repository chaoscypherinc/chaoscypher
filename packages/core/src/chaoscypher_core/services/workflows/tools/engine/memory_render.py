# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The memory tools' plain text: the provenance notation, recall's dated chats, and the budget cut.

``recall`` reads two plain search results (semantic and keyword search over
the chunks, no graph: ``hybrid_retrieval``'s dicts), one over the memories and
one over the documents and packs, and writes them for a small model as
chats, in the search's order: each memory is one unit, ``[by date]`` then
its whole chat compressed to the user's lines and the agent questions a
short reply answers (:func:`compress_chat`); the documents' and packs'
passages follow. Everything fits a character budget on whole lines (spec
2026-12-15 § 10: recall is plain search; facts serve the other tools).

:func:`fact_line` is the notation of the other memory tools' fact lines,
``SUBJECT LABEL OBJECT [TAG] "sentence"``, the tag from :func:`tag`. Output
is ASCII apart from the stored names and sentences: ``..`` for a window,
``...`` for a cut, ``"`` for a quote.

Where a fact or a chunk comes from, and a memory's whole text, is a
:class:`ProvenanceLookup` (``for_edge``, ``for_chunk``, ``memory_text``);
``mcp.provenance.GraphProvenance`` reads them from the graph's memberships
and the stored sources, and a test passes a dict.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol

from chaoscypher_core.services.sources.engine.extraction.memory_facts.replies import (
    answered_questions,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
    AGENT_PREFIX,
    QUOTE_MARK,
    USER_PREFIX,
    numbered_sentences,
)


if TYPE_CHECKING:
    from datetime import date


SENTENCE_CHARS = 160
"""The longest quoted sentence of the other memory tools' lines, cut on a word (:func:`cut_on_word`)."""

TITLE_CHARS = 40
"""The longest document title in a ``[doc TITLE]`` tag, cut on a word."""

PASSAGE_CHARS = 320
"""The most characters of one document passage in ``recall``: a manual's step or two, cut on a word."""

PASSAGE_MIN_CHARS = 60
"""The shortest cut passage line worth showing, its tag included."""

PASSAGE_LIMIT = 3
"""The most document passages one ``recall`` lists (``more=true`` doubles the budget, not this)."""

ELLIPSIS = "..."
"""What a cut text ends with: three ASCII dots (small tokenizers split the one-character ellipsis badly)."""

EMPTY_RECALL = "Nothing remembered about that yet."
"""``recall``'s answer when the result renders nothing."""

INDENT = "  "
"""The indent of a line under its chat head or block header."""


def cut_on_word(text: str, limit: int) -> str:
    """``text`` cut to at most ``limit`` characters on a word boundary, with :data:`ELLIPSIS`.

    The text unchanged when it fits; otherwise the longest prefix that ends
    where a word ends (the next character is whitespace) and, with the
    ellipsis appended, is at most ``limit`` characters. A first word longer
    than that is hard-cut to ``limit - 3`` characters plus the ellipsis.

    Args:
        text: The text to cut.
        limit: The most characters the result may have.
    """
    if len(text) <= limit:
        return text
    room = max(limit - len(ELLIPSIS), 0)
    for end in range(min(room, len(text) - 1), 0, -1):
        if text[end].isspace() and not text[end - 1].isspace():
            return text[:end] + ELLIPSIS
    return text[:room] + ELLIPSIS


def _one_line(text: str) -> str:
    """``text`` with every run of whitespace (newlines too) folded to one space, ends stripped."""
    return " ".join(text.split())


ProvenanceKind = Literal["memory", "doc", "pack"]
"""What a fact's source is: a memory, a document, or an imported pack."""


@dataclass(frozen=True)
class Provenance:
    """Where a fact or a chunk comes from, as the notation shows it.

    Attributes:
        kind: ``memory`` (a remembered note), ``doc`` (an ordinary document)
            or ``pack`` (an imported package).
        by: Who stated a memory (the source's ``memory_by``); None otherwise.
        name: A document's title or a pack's name; None for a memory.
        valid_from: From when the fact holds; None: timeless.
        valid_to: When a later memory closed it; None: open.
        sentence: The first stored evidence sentence, whole; None when there is none.
        chunk_id: The chunk that sentence (or this chunk) is in; never rendered.
    """

    kind: ProvenanceKind
    by: str | None
    name: str | None
    valid_from: date | None
    valid_to: date | None
    sentence: str | None
    chunk_id: str | None = None


class ProvenanceLookup(Protocol):
    """Reads the provenance of a fact (by edge id) and of a chunk (by chunk id), and a memory's text."""

    def for_edge(self, edge_id: str) -> Provenance:
        """The provenance of the fact ``edge_id`` states."""
        ...

    def for_chunk(self, chunk_id: str) -> Provenance | None:
        """The provenance of the chunk: its source's (no sentence); None when no source row holds it."""
        ...

    def memory_text(self, source_id: str) -> str | None:
        """A memory's whole text (kept on its row, else its chunks joined); None when unknown."""
        ...


def tag(p: Provenance) -> str:
    """The bracketed provenance of a fact or a chunk.

    A memory is ``[by YYYY-MM-DD]`` (``[by]`` without a date), a closed one
    ``[by YYYY-MM-DD..YYYY-MM-DD, replaced]``; a document ``[doc TITLE]``,
    the title cut at :data:`TITLE_CHARS` on a word; a pack ``[pack NAME]``.
    A part that is missing is left out (``[doc]``; a memory with no ``by``
    shows its date alone, one with neither is ``[memory]``).

    Args:
        p: The provenance.
    """
    if p.kind == "pack":
        return f"[pack {p.name}]" if p.name else "[pack]"
    if p.kind == "doc":
        title = _one_line(p.name or "")
        return f"[doc {cut_on_word(title, TITLE_CHARS)}]" if title else "[doc]"
    when = p.valid_from.isoformat() if p.valid_from else ""
    if p.valid_to is not None:
        when = f"{when}..{p.valid_to.isoformat()}, replaced"
    parts = " ".join(part for part in (p.by, when) if part)
    return f"[{parts}]" if parts else "[memory]"


def fact_line(subject: str, label: str, obj: str, p: Provenance) -> str:
    """One fact in the notation: ``SUBJECT LABEL OBJECT [TAG] "sentence"`` (spec decision 5).

    The notation of ``remember``'s, ``digest``'s and ``forget``'s fact lines.
    The sentence, when there is one, is folded to one line and cut at
    :data:`SENTENCE_CHARS` on a word.

    Args:
        subject: The fact's subject (the edge's source label).
        label: The relation label.
        obj: The fact's object (the edge's target label).
        p: The fact's provenance (:func:`tag`).
    """
    line = f"{subject} {label} {obj} {tag(p)}"
    sentence = _one_line(p.sentence or "")
    if sentence:
        line += f' "{cut_on_word(sentence, SENTENCE_CHARS)}"'
    return line


# ---------------------------------------------------------------------------
# the chats
# ---------------------------------------------------------------------------

_PREFIX: Mapping[str, str] = {"user": USER_PREFIX, "agent": AGENT_PREFIX, "quoted": QUOTE_MARK}


def compress_chat(text: str) -> list[str]:
    """A chat's lines as recall shows them: the user's, quoted and unknown sentences, and the agent questions a short reply answers.

    Agent filler ("Lovely.", "I'll remind you Thursday.") is dropped; an
    agent question just before a short user reply stays
    (:func:`~chaoscypher_core.services.sources.engine.extraction.memory_facts.replies.answered_questions`,
    the extractor's own rule), so "Mathilde." keeps "Who is he marrying?".
    Sentences are whole, never cut; consecutive kept sentences of one turn
    share a line and its speaker's prefix. A text with no sentence is one
    folded line.

    Args:
        text: The chat as stored.
    """
    return [line for line, _ in _compressed(text)]


def _compressed(text: str) -> list[tuple[str, list[str]]]:
    """:func:`compress_chat`'s lines, each with the sentences it is made of."""
    sentences = numbered_sentences(text)
    if not sentences:
        folded = _one_line(text)
        return [(folded, [folded])] if folded else []
    asked = answered_questions(sentences)
    lines: list[tuple[str, list[str]]] = []
    last: tuple[int, str] | None = None
    for s in sentences:
        if s.speaker == "agent" and s.number not in asked:
            last = None
            continue
        if last == (s.turn, s.speaker):
            line, parts = lines[-1]
            lines[-1] = (line + " " + s.text, [*parts, s.text])
            continue
        prefix = _PREFIX.get(s.speaker, "")
        lines.append((f"{prefix} {s.text}" if prefix else s.text, [s.text]))
        last = (s.turn, s.speaker)
    return lines


MIN_OVERLAP = 8
"""The fewest characters two neighbouring chunks must share to be read as overlapping
(:func:`join_chunks`): a shorter match, a full stop or a letter, is chance."""


def join_chunks(texts: Sequence[str]) -> str:
    """Chunks of one text, in order, joined back into it without their overlap.

    Each chunk's longest start (at least :data:`MIN_OVERLAP` characters) that
    the text so far ends with is the chunker's overlap and is read once; a
    chunk sharing nothing starts a new line.

    Args:
        texts: The chunks' contents in chunk order.
    """
    out = ""
    for text in texts:
        if not out:
            out = text
            continue
        shared = next(
            (
                k
                for k in range(min(len(out), len(text)), MIN_OVERLAP - 1, -1)
                if out.endswith(text[:k])
            ),
            0,
        )
        out = out + text[shared:] if shared else out + "\n" + text
    return out


PROBE_MIN_CHARS = 12
"""The shortest sentence that places its line in a hit chunk: a shorter one ("Ok.", "Yes.")
stands in many chunks and places nothing."""


MIN_WINDOW_CHARS = 300
"""The least room worth a cut chat: a chat that does not fit whole is cut to the lines
around its best hit only when this much room is left (:func:`_fill`), else it is skipped."""


MIN_LINE_CHARS = 20
"""The shortest cut chat line worth showing: a shorter scrap ("I...") says nothing."""


@dataclass
class _Unit:
    """One memory as recall shows it: its head, its whole chat's lines, and each line's best search rank."""

    head: str
    chat: list[str]
    rank: list[int | None]
    """Per line, the best (lowest) search position of a hit chunk it stands in; None for none."""

    def lines(self) -> list[str]:
        """The unit's lines: its head, then its chat."""
        return [self.head, *(INDENT + line for line in self.chat)]


def _unit(head: str, whole: str, hits: Sequence[tuple[int, str]]) -> _Unit:
    """A memory's unit: its whole chat compressed, each line with its best search rank.

    A line stands in a hit chunk when one of its sentences (:data:`PROBE_MIN_CHARS` or
    longer) does, sentence by sentence, so a long turn hit in a later chunk is placed
    there and not by its start; its rank is the best search position among those chunks.

    Args:
        head: The unit's ``[by date]`` tag.
        whole: The memory's whole text.
        hits: Each hit chunk's search position and text.
    """
    folded = [(position, _one_line(text)) for position, text in hits]
    chat: list[str] = []
    rank: list[int | None] = []
    for line, sentences in _compressed(whole):
        probes = [_one_line(s) for s in sentences if len(s) >= PROBE_MIN_CHARS]
        found = [pos for pos, text in folded if any(p in text for p in probes)]
        chat.append(line)
        rank.append(min(found) if found else None)
    return _Unit(head, chat, rank)


def _chunk_order(item: tuple[int, Mapping[str, Any]]) -> tuple[int, int]:
    """A hit chunk's place in its chat: its ``chunk_index``, else where the search put it."""
    position, chunk = item
    index = chunk.get("chunk_index")
    return (index if isinstance(index, int) else position, position)


def _units(result: Mapping[str, Any], prov: ProvenanceLookup) -> list[_Unit]:
    """The memories the search found as units in search order, each its whole chat compressed once.

    A memory's chunk read alone can start inside the agent's turn and give the
    agent's words to the user, so each unit compresses the memory's whole text
    (:meth:`ProvenanceLookup.memory_text`); where that is unknown, its hit chunks
    joined in chat order without their overlap (:func:`join_chunks`).
    """
    found: dict[str, tuple[Provenance, list[tuple[int, Mapping[str, Any]]]]] = {}
    seen: set[str] = set()
    for position, chunk in enumerate(result.get("chunks") or []):
        cid = str(chunk.get("chunk_id") or "")
        if not cid or cid in seen or not str(chunk.get("original_content") or "").strip():
            continue
        seen.add(cid)
        p = prov.for_chunk(cid)
        if p is None or p.kind != "memory":
            continue
        key = str(chunk.get("source_id") or cid)
        found.setdefault(key, (p, []))[1].append((position, chunk))
    units: list[_Unit] = []
    for key, (p, chunks) in found.items():
        ordered = [
            (pos, str(c.get("original_content"))) for pos, c in sorted(chunks, key=_chunk_order)
        ]
        whole = prov.memory_text(key) or join_chunks([text for _, text in ordered])
        units.append(_unit(tag(p), whole, ordered))
    return units


def render_passages(result: Mapping[str, Any], prov: ProvenanceLookup) -> list[str]:
    """``Passages:`` and one indented ``[TAG] "text"`` per document or pack chunk, at most a few.

    A recall over a manual needs the manual's words: a procedure ("hold the
    button, then...") rarely becomes a fact. So the chunks of
    ``result["chunks"]`` whose source is a document or a pack
    (:meth:`ProvenanceLookup.for_chunk`) are listed in retrieval order, each
    once, up to :data:`PASSAGE_LIMIT`, folded to one line and cut at
    :data:`PASSAGE_CHARS` on a word. Memory chunks are chats, never
    passages. Nothing to list is no lines.

    Args:
        result: The search result.
        prov: Where each chunk comes from.
    """
    lines: list[str] = []
    seen: set[str] = set()
    for chunk in result.get("chunks") or []:
        if len(lines) == PASSAGE_LIMIT:
            break
        cid = str(chunk.get("chunk_id") or "")
        text = _one_line(str(chunk.get("original_content") or ""))
        if not cid or cid in seen or not text:
            continue
        seen.add(cid)
        p = prov.for_chunk(cid)
        if p is not None and p.kind in ("doc", "pack"):
            lines.append(f'{INDENT}{tag(p)} "{cut_on_word(text, PASSAGE_CHARS)}"')
    return ["Passages:", *lines] if lines else []


def _more_tail(left: int, more: bool = False) -> str:
    """The line that says how many results were left out.

    It offers ``more=true`` only when the call did not already ask for more.
    """
    return f"({left} more not shown)" if more else f"({left} more, ask with more=true)"


def cut_to_budget(lines: Sequence[str], budget: int, *, more: bool = False) -> str:
    """``lines`` joined by newlines, whole lines only, at most ``budget`` characters.

    When lines are left over, the last kept line gives its place to
    ``(N more, ask with more=true)`` (``N`` counts it; ``(N more not shown)``
    when ``more`` is already on), dropping more lines while the tail would not fit.

    Args:
        lines: The lines, in order.
        budget: The most characters the result may have.
        more: The call already asked for more.
    """
    total, fit = 0, 0
    for line in lines:
        added = len(line) + (1 if fit else 0)
        if total + added > budget:
            break
        total, fit = total + added, fit + 1
    if fit == len(lines):
        return "\n".join(lines)
    for keep in range(fit - 1, -1, -1):
        text = "\n".join([*lines[:keep], _more_tail(len(lines) - keep, more)])
        if len(text) <= budget:
            return text
    return _more_tail(len(lines), more)


def cut_framed(
    head: Sequence[str],
    body: Sequence[str],
    foot: Sequence[str],
    budget: int,
    *,
    more: bool = False,
) -> str:
    """``head``, ``body`` and ``foot`` joined by newlines, only ``body`` cut (:func:`cut_to_budget`).

    The head (a count, an index of what can be asked for) and the foot (a state line) are
    always shown whole, the body cut to the room they leave. When that room cannot hold
    even the body's ``(N more ...)`` tail (or the head and foot alone do not fit), the whole
    answer is cut as one, so it never runs over ``budget``.

    Args:
        head: Lines shown first, never cut.
        body: Lines cut to the room left.
        foot: Lines shown last, never cut.
        budget: The most characters the result may have.
        more: The call already asked for more.
    """
    room = budget - _size(head) - _size(foot)
    if room >= 0 and not body:
        return "\n".join([*head, *foot])
    cut = cut_to_budget(body, room, more=more) if room > 0 else ""
    if room <= 0 or len(cut) > room:  # not even the "(N more ...)" tail fits the room left
        return cut_to_budget([*head, *body, *foot], budget, more=more)
    return "\n".join([*head, cut, *foot])


def _size(lines: Sequence[str]) -> int:
    """The characters ``lines`` take, one newline each."""
    return sum(len(line) + 1 for line in lines)


def _fill(units: Sequence[_Unit], room: int) -> list[_Unit]:
    """The units shown within ``room``, in search order: whole while they fit.

    A unit that does not fit whole is cut to the lines around its best hit to
    the room left (:func:`_trim`) when at least :data:`MIN_WINDOW_CHARS` is
    left, and shown; else it is skipped. Later units still fit in what is left.
    """
    shown: list[_Unit] = []
    for unit in units:
        cost = _size(unit.lines())
        if cost <= room:
            shown.append(unit)
            room -= cost
        elif room >= MIN_WINDOW_CHARS:
            cut = _trim(unit, room)
            if cut.chat:
                shown.append(cut)
                room -= _size(cut.lines())
    return shown


def _trim(unit: _Unit, room: int, *, cut: bool = False) -> _Unit:
    """``unit`` cut to whole chat lines within ``room``, around its best hit.

    The window starts at the line of the best-ranked hit chunk (the lowest
    search position; the chat's first line when no line is placed), then grows
    a line before (a short reply's question) and a line after in turn while
    they fit; the lines keep the chat's order. A first line larger than the
    room alone leaves no line, or with ``cut`` is cut on a word (none under
    :data:`MIN_LINE_CHARS`).
    """
    chat = unit.chat
    left = room - _size([unit.head])
    ranked = [(r, i) for i, r in enumerate(unit.rank) if r is not None]

    def cost(i: int) -> int:
        return len(INDENT) + len(chat[i]) + 1

    lo = hi = min(ranked)[1] if ranked else 0
    if not chat or cost(lo) > left:
        short = cut_on_word(chat[lo], max(left - len(INDENT) - 1, 0)) if chat and cut else ""
        short = short if len(short) >= MIN_LINE_CHARS else ""
        return replace(unit, chat=[short] if short else [], rank=[None] if short else [])
    left -= cost(lo)
    before = after = True
    while before or after:
        if before:
            before = lo > 0 and cost(lo - 1) <= left
            if before:
                lo -= 1
                left -= cost(lo)
        if after:
            after = hi + 1 < len(chat) and cost(hi + 1) <= left
            if after:
                hi += 1
                left -= cost(hi)
    return replace(unit, chat=chat[lo : hi + 1], rank=unit.rank[lo : hi + 1])


def _searched(result: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """A search result, or nothing for a failed or missing one."""
    return result if result and result.get("success") is not False else {}


def _within(quoted: Sequence[str], room: int) -> list[str]:
    """The passages' lines (header first) within ``room``: whole ones, the first cut on a word if it alone is too long."""
    for keep in range(len(quoted), 1, -1):
        if _size(quoted[:keep]) <= room:
            return list(quoted[:keep])
    if len(quoted) < 2:
        return []
    left = room - _size(quoted[:1]) - len(quoted[1]) - 1  # negative: what the line is over
    text = quoted[1][:-1]  # its closing quote comes back after the cut
    short = cut_on_word(text, len(text) + left)
    return [quoted[0], short + '"'] if len(short) - len(ELLIPSIS) >= PASSAGE_MIN_CHARS else []


def render_recall(
    memories: Mapping[str, Any],
    passages: Mapping[str, Any],
    prov: ProvenanceLookup,
    *,
    budget: int,
    more: bool,
) -> str:
    """``recall``'s answer: the dated chats in search order, then the passages, within the budget.

    ``memories`` is the search over the memories (already narrowed to the
    asked scope and day, so the chats' places are never the documents' or a
    later chat's), ``passages`` the search over the documents and packs. Each
    memory is one unit, ``[by date]`` and its whole chat compressed
    (:func:`compress_chat`, :func:`_units`). The units are shown in the
    search's order whole while they fit; one that does not fit is cut to the
    lines around its best hit when enough room is left, else skipped
    (:func:`_fill`), and a tail counts the units left out (offering
    ``more=true`` unless ``more`` is on). When no unit can show a line, the
    first is shown cut on a word, unless only a scrap of it would fit beside
    passages (:data:`MIN_LINE_CHARS`); with no passages the scrap is shown, as
    the tail alone is no answer. The document and pack passages follow
    (:func:`render_passages`), in at most half the budget beside a chat. Nothing found is :data:`EMPTY_RECALL`.

    Args:
        memories: The memory search's result (``hybrid_retrieval``'s dict).
        passages: The document search's result.
        prov: Where each chunk comes from, and each memory's whole text.
        budget: The most characters of the answer (``mcp.memory.result_chars``).
        more: Double the budget.
    """
    total = budget * 2 if more else budget
    quoted = render_passages(_searched(passages), prov)
    units = _units(_searched(memories), prov)
    if units:
        quoted = _within(quoted, total // 2)
    room = total - _size(quoted)
    shown = _fill(units, room)
    if len(shown) < len(units):  # say so, and keep room for saying it
        room -= _size([_more_tail(len(units), more)])
        shown = _fill(units, room)
    if units and not shown:
        cut = _trim(units[0], room, cut=True)
        shown = [cut] if cut.chat else []
    lines = [line for unit in shown for line in unit.lines()]
    lines += quoted
    left_out = len(units) - len(shown)
    if units and not lines:  # a speaker's name that leaves no room for the words
        lines, left_out = [cut_on_word(" ".join(units[0].lines()), room - 1)], left_out - 1
    if left_out:
        lines.append(_more_tail(left_out, more))
    if not lines:
        return EMPTY_RECALL
    if units:  # sized to fit, passages and tail included: whole memories, counted as memories
        return "\n".join(lines)
    return cut_to_budget(lines, total, more=more)


__all__ = [
    "ELLIPSIS",
    "EMPTY_RECALL",
    "INDENT",
    "PASSAGE_CHARS",
    "PASSAGE_LIMIT",
    "SENTENCE_CHARS",
    "TITLE_CHARS",
    "Provenance",
    "ProvenanceKind",
    "ProvenanceLookup",
    "compress_chat",
    "cut_framed",
    "cut_on_word",
    "cut_to_budget",
    "fact_line",
    "join_chunks",
    "render_passages",
    "render_recall",
    "tag",
]
