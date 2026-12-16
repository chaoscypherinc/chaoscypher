# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The fact extractor's two prompts: the extraction and the check.

The extraction prompt shows the chat as numbered sentences with their speakers (``[3 U]``,
``[4 A]``), the labels a fact may use with their descriptions and examples, the people the
graph already knows, and the person's own ``instructions``. It asks only for fact lines: no
properties, no descriptions, no free text. The check prompt shows each fact with its one
sentence (and its context sentence) and asks to keep or drop each.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from chaoscypher_core.services.sources.engine.extraction.memory_facts.parse import NONE_ANSWER
from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
    INSTRUCTIONS_HEADER,
)


if TYPE_CHECKING:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.labels import (
        FactLabel,
    )
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.parse import Fact
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import Sentence


SYSTEM_PROMPT = (
    "You read a chat between a user and an assistant and list the facts the user states, "
    "in the exact line format you are given and nothing else."
)
"""The system message of both calls."""

NOT_A_FACT = (
    "- a question;\n"
    "- a hypothetical, a wish or a plan that is not yet true ('if I ever', 'I might', "
    "'I'm thinking of');\n"
    "- a joke or sarcasm;\n"
    "- role-play, fiction or a story;\n"
    "- quoted or pasted text written by someone else (a review, a message, an article, a post);\n"
    "- tool or command output;\n"
    "- a past state stated as past ('I used to', 'I quit last year');\n"
    "- what the assistant says, guesses or suggests, unless a user sentence states it."
)
"""What never states a fact: both prompts list it."""

EXTRACT_RULES = (
    "Read the chat below and list the facts it states about the user and the people the "
    "user names.\n\n"
    "RULES:\n"
    "- A fact must be stated in a user sentence ([n U]) as true now, of the user or of a "
    "person the user names.\n"
    "- Assistant sentences ([n A]) are context only: never the sentence of a fact.\n"
    "- Quoted text ([n Q]) was pasted by the user and written by someone else: never the "
    "sentence of a fact.\n"
    "- Sentences of someone else ([n ?]) are never the sentence of a fact.\n"
    "- Never a fact from:\n" + NOT_A_FACT + "\n"
    "- The subject is user for the user, or the person's name (a relation word such as "
    "dad when the user gives no name). Never the assistant.\n"
    "- Name a person by the whole name the chat writes ('Ana Lopez', never just 'Ana'). A "
    "known person's name is used only for the same whole name.\n"
    "- The object is named by its whole phrase, using words from its sentence: 'shoe size "
    "43', not '43'; 'bike budget 800 euros', not '800'; 'vegetarianism'; 'old blue "
    "hatchback'. A fact the sentence denies ('I don't have diabetes') is no fact.\n"
    "- Use only the labels listed below.\n"
    "- n is the number of the user sentence that states the fact. Only when that sentence is "
    "a short yes or answer to a question in the assistant's turn just before it (the "
    "assistant's 'Any allergies?' before 'Yes, peanuts.'), add <m, the number of that "
    "question. Never cite another sentence as m. A 'No.' states no fact."
)
"""The fixed rules of the extraction prompt."""

EXTRACT_FORMAT = (
    "OUTPUT FORMAT: one line per fact, nothing else:\n"
    "F|subject|label|object|n\n"
    "F|subject|label|object|n<m\n"
    "For example:\n"
    "F|user|lives_in|Porto|1\n"
    "F|user|allergic_to|peanuts|5<4\n"
    f"If the chat states no fact, answer with the single line {NONE_ANSWER}."
)
"""The extraction's answer format."""

CHECK_RULES = (
    "Check each fact below against its sentence. The facts were read from a chat between a "
    "user and an assistant; each sentence is the user's own words, and a context sentence "
    "says who said it.\n"
    "Keep a fact only when its sentence states it as true now, of the user or of a person "
    "the user names.\n"
    "Drop a fact when its sentence is:\n" + NOT_A_FACT + "\n"
    "Drop a fact the person's own rules say not to keep. When in doubt, drop."
)
"""The fixed rules of the check prompt (the abandoned 2026-12-14 check's list, reused)."""

CHECK_FORMAT = (
    "OUTPUT FORMAT: one line per fact, every number exactly once, nothing else:\n"
    "K|number\n"
    "D|number|a short reason"
)
"""The check's answer format: ``K|3`` keeps fact 3, ``D|3|a hypothetical`` drops it."""

_TAG = {"user": "U", "agent": "A", "quoted": "Q", "unknown": "?"}
_WHO = {
    "user": "the user",
    "agent": "the assistant",
    "quoted": "quoted text",
    "unknown": "someone else",
}


def instructions_block(instructions: Sequence[str]) -> str:
    """The person's own lines under :data:`INSTRUCTIONS_HEADER`; empty for none."""
    if not instructions:
        return ""
    return "\n".join([INSTRUCTIONS_HEADER, *(f"- {line}" for line in instructions)])


def _quoted(text: str) -> str:
    """The text on one line in double quotes, its own double quotes made single."""
    return '"' + " ".join(text.split()).replace('"', "'") + '"'


LEAD_HEADER = (
    "EARLIER IN THE CHAT (read only: never the sentence of a fact; a question here may be "
    "the m of a short reply in the chat below):"
)
"""Heads the turn before a window of a long chat (``turns.window_lead``)."""


def _numbered(sentences: Sequence[Sentence]) -> str:
    """One line per sentence: its number and speaker tag, then its text on one line."""
    return "\n".join(
        f"[{s.number} {_TAG[s.speaker]}] {' '.join(s.text.split())}" for s in sentences
    )


def extract_prompt(
    sentences: Sequence[Sentence],
    labels: Sequence[FactLabel],
    *,
    examples: Sequence[str],
    people: Sequence[str],
    instructions: Sequence[str] = (),
    lead: Sequence[Sentence] = (),
) -> str:
    """The extraction prompt for one chat (or one window of it, led by the turn before it)."""
    parts = [EXTRACT_RULES, "LABELS:"]
    parts[-1] += "".join(
        f"\n- {label.name}: {label.description}" if label.description else f"\n- {label.name}"
        for label in labels
    )
    if examples:
        parts.append("EXAMPLES:\n" + "\n".join(examples))
    if people:
        parts.append(
            "PEOPLE ALREADY KNOWN (whole names; when the chat writes one of these whole "
            "names, spell it the way it is written here):\n" + ", ".join(people)
        )
    if block := instructions_block(instructions):
        parts.append(block)
    if lead:
        parts.append(LEAD_HEADER + "\n" + _numbered(lead))
    parts.append("CHAT:\n" + _numbered(sentences))
    parts.append(EXTRACT_FORMAT)
    return "\n\n".join(parts)


def check_prompt(
    facts: Sequence[Fact], sentences: Sequence[Sentence], *, instructions: Sequence[str] = ()
) -> str:
    """The check prompt: the rules, the person's lines, then each fact numbered from 1."""
    parts = [CHECK_RULES]
    if block := instructions_block(instructions):
        parts.append(block)
    lines = ["FACTS:"]
    for number, fact in enumerate(facts, start=1):
        lines.append(f"{number}. {fact.subject} | {fact.label} | {fact.object}")
        lines.append(f"   sentence: {_quoted(sentences[fact.sentence - 1].text)}")
        if fact.context is not None:
            context = sentences[fact.context - 1]
            lines.append(f"   context ({_WHO[context.speaker]}): {_quoted(context.text)}")
    parts.extend(["\n".join(lines), CHECK_FORMAT])
    return "\n\n".join(parts)


__all__ = [
    "CHECK_FORMAT",
    "CHECK_RULES",
    "EXTRACT_FORMAT",
    "EXTRACT_RULES",
    "NOT_A_FACT",
    "SYSTEM_PROMPT",
    "check_prompt",
    "extract_prompt",
    "instructions_block",
]
