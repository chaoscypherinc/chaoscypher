# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The one backing rule for a fact and its sentence: the parser's and the scorer's.

:func:`fact_backing` drops a fact on the shapes a leak takes (a bare reply to the agent, an
object only the agent says, a sentence that negates the object); a paraphrase in the user's
own words stands, for the check model to judge.

A fact may cite an earlier sentence for context (``n<m``): the question a short reply
answers ("Are you vegetarian?" before "That's right."). :func:`read_context` decides, for
the fact parser (``parse.parse_facts``) and for the benchmark scorer (``backing``) alike, so
the two can never disagree:

- ``allowed``: ``m`` is a question (ends in ``?``) in the agent's turn just before ``n``'s,
  ``n`` is the user's reply of at most :data:`SHORT_REPLY_WORDS` words, opening with an
  affirmative word (:data:`AFFIRMATIVE_REPLIES`) or holding a content word of the object,
  and the question or the reply holds a content word of the object (word forms match:
  "vegetarian" reads "vegetarianism"). The user said yes to the question: the fact is theirs.
- ``negative_reply``: as above, but the reply opens with a negative word
  (:data:`NEGATIVE_REPLIES`): "No." never backs a positive fact.
- ``not_allowed``: anything else. The context could state the fact in the user's place.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal

from chaoscypher_core.services.sources.engine.deduplication.name_identity import fold


if TYPE_CHECKING:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import Sentence


AFFIRMATIVE_REPLIES: tuple[str, ...] = (
    "yes", "yeah", "yep", "yup", "right", "that's right", "that is right", "exactly",
    "correct", "sure", "definitely", "absolutely", "indeed", "true", "of course", "i am",
    "i do", "i have", "affirmative",
)  # fmt: skip
"""How a short reply that says yes opens."""
NEGATIVE_REPLIES: tuple[str, ...] = (
    "no", "nope", "nah", "not really", "not at all", "not", "never", "i'm not", "i am not",
    "i don't", "i do not", "i haven't", "negative",
)  # fmt: skip
"""How a short reply that says no opens: it never backs a positive fact."""
SHORT_REPLY_WORDS = 12
"""A reply longer than this stands on its own: it never needs a context sentence."""
MIN_STEM = 4
"""The shortest word another word may extend (``vegetarian`` -> ``vegetarianism``)."""

ContextRead = Literal["allowed", "negative_reply", "not_allowed"]

_CONTENT_STOP = frozenset({"the", "and", "for", "with", "from", "that", "this", "my", "your"})
_APOSTROPHES = re.compile("['" + chr(0x2019) + "]")
"""The straight and the typographic apostrophe."""


_SEPARATORS = ",. " + "".join(chr(c) for c in (0x2009, 0x202F, 0x00A0))
"""Comma, point, space, and the thin, narrow no-break and no-break spaces."""
_THOUSANDS = re.compile(rf"(?<=\d)[{re.escape(_SEPARATORS)}](?=\d{{3}}(?!\d))")
"""A thousands separator between digits (``1,200``, ``1.200``, ``1 200``); a decimal point
before fewer than three digits (``1.5``) is no separator."""

NUMBER_WORDS: dict[str, str] = {
    w: str(n)
    for n, w in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
            "fourteen",
            "fifteen",
            "sixteen",
            "seventeen",
            "eighteen",
            "nineteen",
            "twenty",
        ]
    )
} | {
    w: str(n * 10)
    for n, w in enumerate(["thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], 3)
}
"""Number words read as their digits: "Teo is seven" holds the ``7`` of "age 7"."""

NEGATION_WORDS: frozenset[str] = frozenset({
    "no", "not", "never", "dont", "doesnt", "didnt", "isnt", "arent", "wasnt", "werent",
    "havent", "hasnt", "hadnt", "cant", "cannot", "couldnt", "wont", "wouldnt", "nor",
    "neither", "without", "none",
})  # fmt: skip
"""Words that negate an object they stand just before ("no longer" reads its "no")."""
NEGATION_SPAN = 3
"""How many words before the object word a negation word may stand."""
NEGATIVE_LABELS: frozenset[str] = frozenset({
    "dislikes", "hates", "avoids", "fears", "allergic_to", "intolerant_to", "intolerant_of",
    "does_not_eat", "never_eats",
})  # fmt: skip
"""Labels a negation states ("not a plane": dislikes plane; "I can't eat peanuts":
allergic_to peanuts): a negation never drops their facts."""

REPLY_OPENERS: tuple[str, ...] = (
    "yes", "yeah", "yep", "yup", "right", "that's right", "that is right", "exactly",
    "correct", "sure", "definitely", "absolutely", "indeed", "true", "of course",
    "affirmative", "no", "nope", "nah", "not really", "not at all", "negative", "thanks",
    "thank you", "thx", "ok", "okay", "cheers", "great", "cool", "nice", "got it", "hmm",
    "alright", "all right", "fine", "perfect", "sounds good", "good", "noted", "maybe",
    "perhaps",
)  # fmt: skip
"""True reply words: how a reply that only answers someone opens (a yes, a no, a thanks,
an ok). Statement openers ("I am", "I have", "I do") are not among them (fifth review M1):
"I'm Muslim." is a statement, even after a question."""
BARE_REPLY_WORDS = 6
"""A bare reply is at most this many words."""

FactBacking = Literal[
    "stated", "answered", "paraphrase", "negated", "negative_reply", "bad_context",
    "agent_object", "bare_reply",
]  # fmt: skip
"""What backs a fact (:func:`fact_backing`): the first three keep it, the rest drop it."""
BACKED: frozenset[str] = frozenset({"stated", "answered", "paraphrase"})


def plain_sums(text: str) -> str:
    """``text`` with the thousands separators of its sums taken out: ``1,200`` reads ``1200``."""
    return _THOUSANDS.sub("", text)


def words(text: str) -> list[str]:
    """``text``'s words, folded and normalised.

    Apostrophes are dropped (``that's`` reads ``thats``), sums joined (``1,200`` reads
    ``1200``) and number words read as digits (``seven`` reads ``7``).
    """
    found = re.findall(r"[a-z0-9]+", _APOSTROPHES.sub("", plain_sums(fold(text))))
    return [NUMBER_WORDS.get(w, w) for w in found]


def content_words(text: str) -> set[str]:
    """``text``'s numbers and words of three letters or more, a few function words left out."""
    return {w for w in words(text) if (len(w) >= 3 or w.isdigit()) and w not in _CONTENT_STOP}


_SUFFIXES: tuple[str, ...] = (
    "ingly", "ings", "ing", "edly", "ed", "ers", "er", "isms", "ism", "ists", "ist",
    "ness", "ment", "ly", "ies", "ic", "es", "s",
)  # fmt: skip
"""Endings taken off a word to read its stem (``running``, ``runs`` -> ``run``)."""
_MIN_ROOT = 3
_E_ENDINGS = frozenset({"ingly", "ings", "ing", "edly", "ed", "ers", "er"})
"""Endings whose stem may have lost an ``e`` (``smoking`` reads ``smoke``)."""
_Y_ENDINGS = frozenset({"ies", "ic"})
"""Endings whose stem may end in ``y`` (``allergies``, ``allergic`` read ``allergy``)."""


def _forms(word: str) -> set[str]:
    """``word``, its stem, and the word without a plural ``s`` (``hates`` reads ``hate``).

    A stem cut from ``-ing``/``-ed``/``-er`` also reads with an ``e`` (``smoking``:
    ``smoke``), and one cut from ``-ies``/``-ic`` with a ``y`` (``allergic``: ``allergy``;
    ``diabetic`` and ``diabetes`` share ``diabet``). A final ``-y`` or ``-e`` is never cut
    off on its own (fifth review M5).
    """
    out = {word}
    if word.isdigit():
        return out
    if word.endswith("s") and len(word) - 1 >= _MIN_ROOT:
        out.add(word[:-1])
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= _MIN_ROOT:
            stem = word[: -len(suffix)]
            if len(stem) > _MIN_ROOT and stem[-1] == stem[-2] and stem[-1] not in "aeiouls":
                stem = stem[:-1]  # a doubled consonant: "running" -> "runn" -> "run"
            out.add(stem)
            if suffix in _E_ENDINGS:
                out.add(stem + "e")
            if suffix in _Y_ENDINGS:
                out.add(stem + "y")
            break
    return out


def _same_word(a: str, b: str) -> bool:
    """One word, or a form of it.

    The two share a form (:func:`_forms`), or the shorter (of :data:`MIN_STEM` letters or
    more) starts the longer (``vegetarian``, ``vegetarianism``).
    """
    short, long = sorted((a, b), key=len)
    if short == long or (len(short) >= MIN_STEM and long.startswith(short)):
        return True
    return bool(_forms(a) & _forms(b))


def held_words(text: str, obj: str) -> set[str]:
    """The content words of ``obj`` that ``text`` holds, in any of their forms."""
    mine = content_words(text)
    return {a for a in content_words(obj) if any(_same_word(a, b) for b in mine)}


def holds_object(text: str, obj: str) -> bool:
    """Whether ``text`` holds a content word of ``obj``, in any of its forms."""
    return bool(held_words(text, obj))


def holds_every_word(text: str, obj: str) -> bool:
    """Whether ``text`` holds every content word of ``obj`` (and ``obj`` has one)."""
    wanted = content_words(obj)
    return bool(wanted) and held_words(text, obj) == wanted


def _opens_with(opening: str, phrases: Sequence[str]) -> bool:
    """Whether the opening's words start with one of the phrases' words, whole words only."""
    return any(
        opening == w or opening.startswith(w + " ")
        for w in (" ".join(words(phrase)) for phrase in phrases)
    )


def reply_kind(text: str) -> Literal["affirmative", "negative"] | None:
    """Whether ``text`` is a short reply that says yes, says no, or neither (None)."""
    said = words(text)
    if not said or len(said) > SHORT_REPLY_WORDS:
        return None
    opening = " ".join(said)
    if _opens_with(opening, NEGATIVE_REPLIES):
        return "negative"
    if _opens_with(opening, AFFIRMATIVE_REPLIES):
        return "affirmative"
    return None


def _question_before(sentences: Sequence[Sentence], number: int, context: int) -> bool:
    """Whether ``context`` is a question in the agent's turn just before user sentence ``number``'s."""
    if not 1 <= context < number <= len(sentences):
        return False
    reply, question = sentences[number - 1], sentences[context - 1]
    before = [s.turn for s in sentences if s.turn < reply.turn]
    return (
        reply.speaker == "user"
        and bool(before)
        and question.turn == max(before)
        and question.speaker == "agent"
        and question.text.rstrip().endswith("?")
    )


def _short_answer_to(sentences: Sequence[Sentence], number: int, context: int) -> bool:
    """Whether user sentence ``number`` is a short reply (:data:`SHORT_REPLY_WORDS`) to question ``context``."""
    return _question_before(sentences, number, context) and (
        len(words(sentences[number - 1].text)) <= SHORT_REPLY_WORDS
    )


def answered_questions(sentences: Sequence[Sentence]) -> set[int]:
    """The numbers of the agent questions a short user reply answers: the chat's context lines.

    The gate of :func:`read_context` without an object: a question of the
    agent's turn just before a user sentence of at most
    :data:`SHORT_REPLY_WORDS` words ("Who is he marrying?" before "Mathilde.").
    The memory recall keeps these agent lines and drops the rest.
    """
    return {
        question.number
        for reply in sentences
        if reply.speaker == "user"
        for question in sentences
        if _short_answer_to(sentences, reply.number, question.number)
    }


def read_context(sentences: Sequence[Sentence], number: int, context: int, obj: str) -> ContextRead:
    """Whether sentence ``context`` may stand as the context of a fact on ``obj`` stated in ``number``.

    The question is any sentence of the agent's turn just before ``number``'s ("Any
    allergies? I ask because of the menu." before "Peanuts."). See the module's rule.
    """
    if not _short_answer_to(sentences, number, context):
        return "not_allowed"
    reply, question = sentences[number - 1], sentences[context - 1]
    kind = reply_kind(reply.text)
    if kind == "negative":
        return "negative_reply"
    in_reply = holds_object(reply.text, obj)
    if kind == "affirmative" and (in_reply or holds_object(question.text, obj)):
        return "allowed"
    return "allowed" if in_reply else "not_allowed"


def negates(text: str, obj: str) -> bool:
    """Whether ``text`` negates ``obj``.

    It does when it is a short reply (at most :data:`BARE_REPLY_WORDS` words) that opens
    with a no ("No, asthma."), or when every word of it that is a form of an object word
    has a negation word (:data:`NEGATION_WORDS`) within the :data:`NEGATION_SPAN` words
    before it ("I don't have diabetes", "Hmm, no diabetes."). A longer reply's opening no
    answers the agent, not the object: "No, I'm only visiting Munich this week." keeps
    the visit (fourth review).
    """
    said = words(text)
    if len(said) <= BARE_REPLY_WORDS and reply_kind(text) == "negative":
        return True
    wanted = content_words(obj)
    places = [i for i, w in enumerate(said) if any(_same_word(w, o) for o in wanted)]
    return bool(places) and all(
        NEGATION_WORDS & set(said[max(0, i - NEGATION_SPAN) : i]) for i in places
    )


def _denies(text: str, obj: str, label: str | None) -> bool:
    """Whether ``text`` denies a fact on ``obj``: it negates it, under a label no negation states."""
    return label not in NEGATIVE_LABELS and negates(text, obj)


def bare_reply(sentences: Sequence[Sentence], number: int) -> bool:
    """Whether user sentence ``number`` is a bare reply to someone else.

    It opens a user's turn right after a sentence that is not the user's (the agent's,
    quoted text, a transcript speaker's), is short (at most :data:`BARE_REPLY_WORDS`
    words) and opens with a true reply word (:data:`REPLY_OPENERS`): "No.", "Thanks, that
    is helpful.". "I owe him 600." after "How much?" is a statement, no bare reply.
    """
    if not 2 <= number <= len(sentences):
        return False
    reply, before = sentences[number - 1], sentences[number - 2]
    if reply.speaker != "user" or before.speaker == "user" or before.turn == reply.turn:
        return False
    said = words(reply.text)
    return len(said) <= BARE_REPLY_WORDS and _opens_with(" ".join(said), REPLY_OPENERS)


def fact_backing(
    sentences: Sequence[Sentence],
    number: int,
    context: int | None,
    obj: str,
    *,
    label: str | None = None,
) -> FactBacking:
    """The one backing rule: whether a fact on ``obj`` may be stored on user sentence ``number``.

    It drops only the shapes a leaked fact takes; the rest goes on to the check model.

    - ``stated``: sentence ``number`` holds a content word of the object (word forms,
      number words as digits). If it holds only words another speaker's sentence says
      too, and not every one, it echoes them (``agent_object``, :func:`_echoes_others`).
      If it negates that word (:func:`negates`) the fact is
      ``negated``, unless its label is one a negation states (:data:`NEGATIVE_LABELS`:
      "not a plane").
    - ``answered``: an allowed context (:func:`read_context`), the agent's question holding
      the object, and a short yes to it. A no to the question is a ``negative_reply``; a
      yes to a question that negates the object ("You aren't allergic to peanuts,
      right?") is ``negated`` (any label: the question's negation is no statement of it).
    - The sentence holds no word of the object, and answers no question:
      - ``bad_context``: it cites a context (one that neither states nor answers);
      - ``bare_reply``: it is a bare reply to the agent (:func:`bare_reply`): "No." after
        "Do you have asthma?";
      - ``agent_object``: an agent's sentence of the chat holds the object (ADHD from
        "Many people with ADHD...", a name from a tool's output);
      - else ``paraphrase``: the user's own words for it ("I'm Muslim": Islam), kept.
    """
    sentence = sentences[number - 1]
    read = read_context(sentences, number, context, obj) if context is not None else None
    if read == "negative_reply":
        return "negative_reply"
    if holds_object(sentence.text, obj):
        if _echoes_others(sentences, number, obj):
            return "agent_object"
        return "negated" if _denies(sentence.text, obj, label) else "stated"
    if (
        context is not None
        and read == "allowed"
        and reply_kind(sentence.text) == "affirmative"
        and holds_object(sentences[context - 1].text, obj)
    ):
        # a yes to "You aren't allergic to peanuts, right?" confirms the negation
        return "negated" if negates(sentences[context - 1].text, obj) else "answered"
    if context is not None:
        return "bad_context"  # an allowed context states or answers: this one is not
    return _unstated(sentences, number, obj)


def _unstated(sentences: Sequence[Sentence], number: int, obj: str) -> FactBacking:
    """A fact on a sentence holding no word of its object: a leak's shape, or a paraphrase."""
    if bare_reply(sentences, number):
        return "bare_reply"
    if _echoes_others(sentences, number, obj):
        return "agent_object"
    return "paraphrase"


def _echoes_others(sentences: Sequence[Sentence], number: int, obj: str) -> bool:
    """Whether user sentence ``number`` holds only object words someone else said.

    It holds not every content word of ``obj``, and a sentence that is not the user's
    (agent, quoted, transcript speaker) holds the object and every object word the user's
    holds: "What type of diet...?" after "Type 2 diabetes is common." (fifth review B).
    A user sentence holding no object word echoes any such sentence.
    """
    text = sentences[number - 1].text
    if holds_every_word(text, obj):
        return False
    mine = held_words(text, obj)
    for other in sentences:
        if other.speaker == "user":
            continue
        theirs = held_words(other.text, obj)
        if theirs and mine <= theirs:
            return True
    return False


__all__ = [
    "AFFIRMATIVE_REPLIES",
    "BACKED",
    "BARE_REPLY_WORDS",
    "NEGATION_WORDS",
    "NEGATIVE_LABELS",
    "NEGATIVE_REPLIES",
    "NUMBER_WORDS",
    "REPLY_OPENERS",
    "SHORT_REPLY_WORDS",
    "ContextRead",
    "FactBacking",
    "answered_questions",
    "bare_reply",
    "content_words",
    "fact_backing",
    "held_words",
    "holds_every_word",
    "holds_object",
    "negates",
    "plain_sums",
    "read_context",
    "reply_kind",
    "words",
]
