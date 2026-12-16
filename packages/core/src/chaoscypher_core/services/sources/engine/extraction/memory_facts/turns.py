# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Who said each line of a memory, and its numbered sentences: decided by code, never by the model.

A memory with packs is a chat. Speaker parsing fails closed: a sentence is the user's only
when nothing marks it as someone else's.

- **Prefixes.** A line starting a user name (:data:`USER_PREFIX_NAMES`: ``User``, ``Human``,
  ``Me``) is the user's; one starting an agent name
  (:data:`AGENT_PREFIX_NAMES`: ``Assistant``, ``AI``, ``Claude``, ``Tsukumo``, ``Agent``,
  ``Bot``, ``ChatGPT``, ``GPT``, ``Gemini``, ``Copilot``, ``Bard``, ``Llama``, ``Mistral``,
  ``System``, ``Model``, ``Bing``, with or without ``(not the user)``) is the agent's. Before matching, a line loses
  its byte-order mark and zero-width characters; the name's case is ignored, markdown bold
  or italics may wrap it, and spaces may stand before the colon.
- **Inline prefixes.** A chat flattened onto one line (``User: Hi. Assistant: ...``) is split
  at every capitalised prefix inside it, so the agent's words never ride in a user turn. In a
  chat of several lines a user's line is split at an inline agent prefix only (``I like
  tea. Assistant: You love jazz.``), and an agent's line is never split: its sample
  dialogue (``Like this. User: I love jazz.``) stays the agent's. The cost: a ``User:`` that
  an agent's message holds on a line of its own reads as the user's (callers quote it).
- **Unknown speakers.** In a chat with any recognised prefix, another ``Name:`` that starts
  :data:`TRANSCRIPT_SPEAKER_LINES` lines or more (``Mom:``, ``Narrator:``) is a transcript
  speaker, ``unknown``: it never backs a fact. A ``Name:`` seen once before a whole
  sentence ("Mom: I have diabetes.") is someone else's for that line only. Before anything
  else ("Shoe size: 43"), and always for :data:`CONTINUATION_NAMES` ("PS: I moved to
  Berlin."), it is part of the line, which continues the speaker before it.
- **Quoted text.** A line starting ``>`` (:data:`QUOTE_MARK`) is ``quoted``: pasted by the
  user, never the user's own statement. It keeps the turn it stands in.
- A line with no prefix continues the speaker before it; text before any prefix, and a text
  with no prefixes at all, are the user's: what ``remember`` means for a plain caller.

Each line (or inline part) is split into sentences on its own, numbered through the chat
from 1, each with its turn: a recognised or unknown prefix starts a new turn.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from chaoscypher_core.services.sources.engine.extraction.utils.sentence_splitter import (
    split_into_sentences,
)


USER_PREFIX = "User:"
"""How a chat marks the user's own lines."""
AGENT_PREFIX = "Assistant (not the user):"
"""How a chat marks the agent's lines: context, never the user's facts."""
AGENT_SHORT_PREFIX = "Assistant:"
"""The short form of :data:`AGENT_PREFIX`, read the same way."""
AGENT_PREFIX_NAMES: tuple[str, ...] = (
    "assistant", "ai", "claude", "tsukumo", "agent", "bot", "chatgpt", "gpt", "gemini",
    "copilot", "bard", "llama", "mistral", "system", "model", "bing",
)  # fmt: skip
"""Every name that marks an agent's line (any case), with or without ``(not the user)``."""
USER_PREFIX_NAMES: tuple[str, ...] = ("user", "human", "me")
"""Every name that marks the user's line (any case): ``Human:`` transcripts, ``Me:`` notes."""
TRANSCRIPT_SPEAKER_LINES = 2
"""How many lines another ``Name:`` must start to be a transcript speaker (``unknown``)."""
CONTINUATION_NAMES: frozenset[str] = frozenset(
    {"ps", "p.s", "p.s.", "nb", "n.b", "note", "edit", "update"}
)
"""``Name:`` words that always continue the speaker ("PS: I moved to Berlin.")."""
_VERBS = frozenset({
    "am", "is", "are", "was", "were", "be", "been", "have", "has", "had", "do", "does", "did",
    "will", "would", "can", "could", "should", "may", "might", "must", "go", "went", "got",
    "think", "know", "want", "need", "like", "love", "live", "work", "said", "say",
})  # fmt: skip
"""Common verbs: a one-off ``Name:`` line of :data:`_SENTENCE_WORDS` words holding one
speaks a sentence."""
_SENTENCE_WORDS = 5
"""A verb plus at least four words."""
QUOTE_MARK = ">"
"""A line starting with it is quoted text (after the invisible characters are taken off)."""

Speaker = Literal["user", "agent", "quoted", "unknown"]

_INVISIBLE_CODES = (0xFEFF, 0x200B, 0x200C, 0x200D, 0x2060, 0xAD)
"""A byte-order mark, the zero-width space and joiners, the word joiner, the soft hyphen."""
_INVISIBLE = re.compile("[" + "".join(map(chr, _INVISIBLE_CODES)) + "]")
_MARK = r"[*_]{0,3}"
_PAREN = r"(?:\s*\(\s*(?i:not\s+the\s+user)\s*\))?"
_NAMES = "|".join((*USER_PREFIX_NAMES, *AGENT_PREFIX_NAMES))
_LINE_PREFIX = re.compile(rf"^\s*{_MARK}\s*(?P<name>(?i:{_NAMES})){_PAREN}\s*{_MARK}\s*:\s*{_MARK}")
_WRITTEN = {"ai": ("AI",), "gpt": ("GPT",), "chatgpt": ("ChatGPT", "CHATGPT", "Chatgpt")}
"""How a name is written inline when its capitalised form is not the usual one."""
_CAPITALISED = "|".join(
    "|".join(_WRITTEN.get(n, (n.upper(), n.capitalize())))
    for n in (*USER_PREFIX_NAMES, *AGENT_PREFIX_NAMES)
)
_INLINE_PREFIX = re.compile(
    rf"(?<!\S){_MARK}(?P<name>{_CAPITALISED}){_PAREN}{_MARK}\s*:{_MARK}(?=\s|$)"
)
_OTHER_PREFIX = re.compile(
    rf"^\s*{_MARK}\s*[A-Za-z][\w'.-]*(?:\s+[A-Za-z][\w'.-]*){{0,2}}\s*{_MARK}\s*:\s*{_MARK}(?=\s|$)"
)
_OTHER_NAME_CHARS = 32


def _speaker_of(name: str) -> Speaker:
    """``user`` for a user prefix name, any other name ``agent``."""
    return "user" if name.lower() in USER_PREFIX_NAMES else "agent"


SPEAKER_PREFIXES: tuple[tuple[str, Speaker], ...] = (
    (AGENT_PREFIX, "agent"),
    (AGENT_SHORT_PREFIX, "agent"),
    (USER_PREFIX, "user"),
)
"""The canonical prefixes callers write, the longest agent form first."""


@dataclass(frozen=True)
class Sentence:
    """One numbered sentence of a chat, with who said it."""

    number: int
    """1-based, through the whole chat."""
    speaker: Speaker
    text: str
    """The sentence as written, without its line's prefix."""
    turn: int = 0
    """The turn it stands in: 0 before any prefix, then one more at each prefix."""


@dataclass(frozen=True)
class Line:
    """One non-blank line (or inline part) of a chat, its prefix taken off."""

    speaker: Speaker
    text: str
    turn: int


def visible(line: str) -> str:
    """``line`` without its byte-order mark and zero-width characters."""
    return _INVISIBLE.sub("", line)


def line_speaker(line: str) -> tuple[Speaker | None, str]:
    """The speaker ``line``'s own recognised prefix names (None for none), and the line without it."""
    clean = visible(line)
    match = _LINE_PREFIX.match(clean)
    if match is None:
        return None, line
    return _speaker_of(match.group("name")), clean[match.end() :]


def inline_parts(line: str) -> list[tuple[Speaker | None, str]]:
    """``line`` split at the prefixes inside it: the lead (speaker None) and each prefixed part.

    A blank lead is left out. The line's own leading prefix counts as one.
    """
    clean = visible(line)
    parts: list[tuple[Speaker | None, str]] = []
    first = _LINE_PREFIX.match(clean)
    speaker: Speaker | None = _speaker_of(first.group("name")) if first else None
    start = first.end() if first else 0
    for match in _INLINE_PREFIX.finditer(clean, start):
        parts.append((speaker, clean[start : match.start()]))
        speaker, start = _speaker_of(match.group("name")), match.end()
    parts.append((speaker, clean[start:]))
    return [(s, t.strip()) for s, t in parts if t.strip() or s is not None]


def _quoted(line: str) -> bool:
    """Whether the line is quoted (starts with the quote mark after any indent)."""
    return line.lstrip().startswith(QUOTE_MARK)


def _has_prefix(lines: Sequence[str], flat: bool) -> bool:
    """Whether a line starts a recognised prefix (or, in a flattened chat, holds one)."""
    return any(
        _LINE_PREFIX.match(line) or (flat and _INLINE_PREFIX.search(line))
        for line in lines
        if not _quoted(line)
    )


def _other_prefix(line: str) -> int:
    """The end of an unrecognised ``Name:`` prefix at the line's start, else 0."""
    match = _OTHER_PREFIX.match(line)
    if match is None or len(_other_name(line, match.end())) > _OTHER_NAME_CHARS:
        return 0
    return match.end()


def _other_name(line: str, end: int) -> str:
    """The label before ``end``, its markup and colon stripped, lowercased, spaces single."""
    return " ".join(line[:end].strip(" *_:").lower().split())


def _transcript_speakers(lines: Sequence[str]) -> frozenset[str]:
    """The other ``Name:`` prefixes that start :data:`TRANSCRIPT_SPEAKER_LINES` lines or more."""
    seen: dict[str, int] = {}
    for line in lines:
        if not _quoted(line) and not _LINE_PREFIX.match(line) and (end := _other_prefix(line)):
            name = _other_name(line, end)
            seen[name] = seen.get(name, 0) + 1
    return frozenset(
        n
        for n, count in seen.items()
        if count >= TRANSCRIPT_SPEAKER_LINES and n not in CONTINUATION_NAMES
    )


def chat_lines(text: str) -> list[Line]:
    """The non-blank lines of ``text`` with speaker and turn.

    Only a chat flattened onto one line is split at its inline prefixes: inside a chat of
    several lines an agent's ``User: ...`` (a sample dialogue) stays the agent's words.
    """
    lines = [visible(raw) for raw in text.splitlines()]
    flat = sum(1 for line in lines if line.strip()) == 1
    prefixed = _has_prefix(lines, flat)
    speakers = _transcript_speakers(lines) if prefixed else frozenset()
    out: list[Line] = []
    speaker: Speaker = "user"
    turn = 0
    for line in lines:
        if _quoted(line):
            quoted = line.lstrip().lstrip(QUOTE_MARK + " \t").strip()
            if quoted:
                out.append(Line("quoted", quoted, turn))
            continue
        clean = line
        end = _other_prefix(line) if prefixed and not _LINE_PREFIX.match(line) else 0
        name = _other_name(line, end) if end else ""
        if name in speakers:
            speaker, turn, clean = "unknown", turn + 1, line[end:]
        elif name and name not in CONTINUATION_NAMES and _speaks(line[end:]):
            # a one-off speaker before a whole sentence: someone else, this line only
            out.append(Line("unknown", line[end:].strip(), turn + 1))
            turn += 2
            continue
        for named, part in _line_parts(clean, prefixed=prefixed, flat=flat, current=speaker):
            if named is not None:
                speaker, turn = named, turn + 1
            if part:
                out.append(Line(speaker, part, turn))
    return out


def _speaks(text: str) -> bool:
    """Whether the text after a one-off ``Name:`` is a whole sentence.

    It is when it has two words or more ending in ``.``, ``!`` or ``?``, or a verb plus at
    least four words.
    """
    said = re.findall(r"[A-Za-z0-9']+", text)
    if len(said) >= 2 and text.rstrip().endswith((".", "!", "?")):
        return True
    return len(said) >= _SENTENCE_WORDS and any(w.lower() in _VERBS for w in said)


def _line_parts(
    line: str, *, prefixed: bool, flat: bool, current: Speaker
) -> list[tuple[Speaker | None, str]]:
    """A line's parts: split at inline prefixes in a flattened chat, else at its own prefix.

    In a chat of several lines a user's line (``current`` the speaker it continues) is split
    too, at an inline agent prefix only: the agent's words joined onto it are the agent's.
    An agent's line is never split, so its sample dialogue stays its own.
    """
    if not prefixed:
        return [(None, line.strip())]
    if flat:
        return inline_parts(line)
    named, rest = line_speaker(line)
    if (named or current) != "user":
        return [(named, rest.strip())]
    parts: list[tuple[Speaker | None, str]] = []
    start = 0
    for match in _INLINE_PREFIX.finditer(rest):
        if _speaker_of(match.group("name")) == "agent":
            parts.append((named, rest[start : match.start()].strip()))
            named, start = "agent", match.end()
    parts.append((named, rest[start:].strip()))
    return parts


def speaker_lines(text: str) -> list[tuple[Speaker, str]]:
    """The non-blank lines of ``text`` with their speaker, prefixes taken off, each stripped."""
    return [(line.speaker, line.text) for line in chat_lines(text)]


def numbered_sentences(text: str) -> list[Sentence]:
    """Every sentence of ``text``, numbered from 1, split within its line only."""
    out: list[Sentence] = []
    for line in chat_lines(text):
        for sentence in split_into_sentences(line.text):
            if sentence.strip():
                out.append(Sentence(len(out) + 1, line.speaker, sentence.strip(), line.turn))
    return out


WINDOW_CHARS = 6000
"""The most chat text one extraction prompt shows (its numbered lines): a longer chat is read
in windows (:func:`windows`), each prompt headed by the same rules and labels."""
_LINE_COST = 10
"""What a sentence's line adds besides its text: ``[1234 U] `` and the newline."""


LEAD_CHARS = WINDOW_CHARS // 6
"""The most of the turn before a window that its prompt shows as read-only context."""


def _pieces(sentence: Sentence, limit: int) -> list[Sentence]:
    """``sentence`` cut into pieces of at most ``limit`` characters of numbered line."""
    size = limit - _LINE_COST
    if len(sentence.text) <= size:
        return [sentence]
    text = sentence.text
    return [replace(sentence, text=text[i : i + size]) for i in range(0, len(text), size)]


def window_lead(sentences: Sequence[Sentence], window: Sequence[Sentence]) -> list[Sentence]:
    """The turn just before ``window``, shown to its prompt as read-only context.

    At most its last :data:`LEAD_CHARS` characters; a question in it may be a reply's
    context. Empty for the first window.
    """
    first = window[0].number if window else 1
    if first <= 1:
        return []
    turn = sentences[first - 2].turn
    lead: list[Sentence] = []
    size = 0
    for sentence in reversed(sentences[: first - 1]):
        size += len(sentence.text) + _LINE_COST
        if sentence.turn != turn or size > LEAD_CHARS:
            break
        lead.append(sentence)
    return lead[::-1]


def windows(sentences: Sequence[Sentence], limit: int = WINDOW_CHARS) -> list[list[Sentence]]:
    """``sentences`` in windows of at most ``limit`` characters of numbered lines, in order.

    A window holds whole turns while they fit; a turn longer than a window is split at its
    sentences, and one sentence longer than a window is hard-split at the window size, its
    pieces keeping its number. Numbers stay global, so a fact cites the same number whatever
    window it was read in.
    """
    turns: list[list[Sentence]] = []
    for sentence in (piece for s in sentences for piece in _pieces(s, limit)):
        if turns and turns[-1][-1].turn == sentence.turn:
            turns[-1].append(sentence)
        else:
            turns.append([sentence])
    out: list[list[Sentence]] = []
    size = 0
    for turn in turns:
        cost = sum(len(s.text) + _LINE_COST for s in turn)
        if out and size + cost <= limit:
            out[-1].extend(turn)
            size += cost
            continue
        if cost <= limit:
            out.append(list(turn))
            size = cost
            continue
        for sentence in turn:  # a turn too long for one window: split at its sentences
            one = len(sentence.text) + _LINE_COST
            if out and out[-1] and size + one <= limit and out[-1][-1].turn == sentence.turn:
                out[-1].append(sentence)
                size += one
            else:
                out.append([sentence])
                size = one
    return out


__all__ = [
    "AGENT_PREFIX",
    "AGENT_PREFIX_NAMES",
    "AGENT_SHORT_PREFIX",
    "QUOTE_MARK",
    "SPEAKER_PREFIXES",
    "USER_PREFIX",
    "WINDOW_CHARS",
    "Line",
    "Sentence",
    "Speaker",
    "chat_lines",
    "inline_parts",
    "line_speaker",
    "numbered_sentences",
    "speaker_lines",
    "visible",
    "window_lead",
    "windows",
]
