# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What counts as an extraction answer repeating itself: one copy for the stream and the parser.

The rule (owner's decision, 2026-12-24): only an answer that repeats itself is
stopped early, and **a stop needs the same text written again**. For an entity
that is its name, type, sentence and description; for a relationship its two entities,
its relation and its evidence; for a property its value. One relation proved by
ten different sentences is ten statements, and a list that gives every guest of
five parties the same relation is a long list: neither is a loop.

A limit alone never ends an answer. Reaching a limit is the moment to look for
repetition, and the look goes on at every line after it, so an answer that
starts to repeat later is stopped then. An answer that does not repeat runs
until it is finished or meets the model's own output-token limit. Entity numbers
out of range are mistakes, not repetition: the parser drops those lines and they
stop nothing.

The shares below come from 2,288 recorded probe answers of 22 models
(2026-12-23/24). They define the word "repeats", so they are constants here; the
limits that say when to look are settings (``ExtractionSettings.loop_*``).
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from typing import Any


LIST_REPEATS = 5
"""Lines written before, among the latest of a whole list, that make it repeat: at least so many"""

LIST_SHARE = 0.1
"""... and at least this share, so a long varied answer may restate a few."""

RUN_REPEATS = 3
"""The same for the lines of one pair or one property, of which a limit holds five or six:
at least so many"""

RUN_SHARE = 0.5
"""... and at least this share: one line written twice among others is no loop. A loop of any
length gets here three lines after it starts over, so asking for more only stops it later."""

_WORDS = re.compile(r"[\w+#]+")


def folded(*texts: object) -> str:
    """``texts`` as they are compared: case, spacing and punctuation do not make a new one."""
    return "|".join(
        " ".join(_WORDS.findall(str(text).casefold())) or str(text).strip() for text in texts
    )


class RepeatWindow:
    """How many of the latest ``size`` texts had been written before (in the whole answer).

    Counting the latest texts, not all of them, stops an answer that begins to
    repeat after a long varied start as soon as one that did so from the first.
    """

    def __init__(self, size: int, *, repeats: int, share: float) -> None:
        """Watch the latest ``size`` texts, or as many as a verdict needs when that is more."""
        self._least, self._share = repeats, share
        self._seen: set[str] = set()
        self._latest: deque[bool] = deque(maxlen=max(2 * repeats, size))

    def add(self, text: str) -> None:
        """Take the next text of the answer (:func:`folded`)."""
        self._latest.append(text in self._seen)
        self._seen.add(text)

    @property
    def repeats(self) -> int:
        """The latest texts that were repeats."""
        return sum(self._latest)

    @property
    def repeating(self) -> bool:
        """Whether that is enough to call the answer repeating."""
        return self.repeats >= max(self._least, self._share * len(self._latest))


class RelationshipRepeatGuard:
    """The relationship repeat rules for one (source, target) pair or one (source, relation).

    Shared by the stream detector (``ai_entities._StreamLoopDetector``, which
    stops the answer at the first line this flags) and the post-hoc parser
    (``line_parser.parse_extraction_output``, which skips the lines this flags
    and keeps the rest), so a line the stream looked at and let through is not
    thrown away by the parser. (The stream does not look at lines behind a
    bullet; the parser does.) Every rule flags only a line that was written
    before, with the same evidence:

    - ``repeated_pair``: a (source, target) pair has ``max_same_pair`` lines or
      more, and half of its latest ones were written before.
    - ``repeated_line``: the line has been written ``max_identical`` times,
      consecutively or not.
    - ``repeated_roster``: one (source, relation) has more lines than the entity
      count plus ``max_same_pair``, and more than ``max_same_pair`` of them (and
      than :data:`LIST_SHARE`) were written before: a list cycling through its
      targets. Only checked when the entity count is known (> 0).
    """

    def __init__(self, *, max_identical: int, max_same_pair: int) -> None:
        """Bind the limits (``loop_max_source_type_repeat``, ``loop_max_same_pair``)."""
        self.max_identical = max_identical
        self.max_same_pair = max_same_pair
        self._lines: Counter[str] = Counter()
        self._pair_lines: Counter[tuple[str, str]] = Counter()
        self._pairs: defaultdict[tuple[str, str], RepeatWindow] = defaultdict(
            lambda: RepeatWindow(max_same_pair, repeats=RUN_REPEATS, share=RUN_SHARE)
        )
        self._roster_lines: Counter[tuple[str, str]] = Counter()
        self._roster_repeats: Counter[tuple[str, str]] = Counter()

    @classmethod
    def from_settings(cls, extraction_cfg: Any) -> RelationshipRepeatGuard:
        """The guard under ``ExtractionSettings``' limits."""
        return cls(
            max_identical=extraction_cfg.loop_max_source_type_repeat,
            max_same_pair=extraction_cfg.loop_max_same_pair,
        )

    def check(
        self, source: object, relation: str, target: object, entity_count: int, said: str = ""
    ) -> str | None:
        """Count one line; the rule it breaks (its log reason), or None.

        ``said`` is what the line gives as its evidence (the justification).
        """
        src, tgt = str(source).strip(), str(target).strip()
        pair, roster = (src, tgt), (src, folded(relation))
        line = relationship_text(src, relation, tgt, said)
        self._lines[line] += 1
        self._pair_lines[pair] += 1
        self._pairs[pair].add(line)
        self._roster_lines[roster] += 1
        if self._lines[line] == 1:
            return None
        self._roster_repeats[roster] += 1

        if self._pair_lines[pair] >= self.max_same_pair and self._pairs[pair].repeating:
            return "repeated_pair"
        if self._lines[line] >= self.max_identical:
            return "repeated_line"
        if (
            entity_count > 0
            and self._roster_lines[roster] > entity_count + self.max_same_pair
            and self._roster_repeats[roster]
            > max(self.max_same_pair, LIST_SHARE * self._roster_lines[roster])
        ):
            return "repeated_roster"
        return None


def relationship_text(source: object, relation: str, target: object, said: str) -> str:
    """What must come back for a relationship line to be written again."""
    return f"{source}|{target}|{folded(relation, said)}"


class PropertyRun:
    """The consecutive ``P|`` lines for one entity and key, and whether their values come back.

    One person can have many nicknames, so many values under one key are no
    repetition, and one of them written twice is none either; half of the latest
    ``limit`` values written again is.
    """

    def __init__(self, limit: int) -> None:
        """Start before the first property line."""
        self._limit = limit
        self._key: tuple[str, str] | None = None
        self.reset()

    def add(self, entity: str, key: str, value: str) -> None:
        """Take the next property line."""
        if (entity, key) != self._key:
            self.reset()
            self._key = (entity, key)
        self._length += 1
        self._values.add(folded(value))

    def reset(self) -> None:
        """An entity line, or another key, ends the run."""
        self._key, self._length = None, 0
        self._values = RepeatWindow(self._limit, repeats=RUN_REPEATS, share=RUN_SHARE)

    @property
    def repeating(self) -> bool:
        """Whether the run is past the limit and repeats itself."""
        return self._length >= self._limit and self._values.repeating


__all__ = [
    "LIST_REPEATS",
    "LIST_SHARE",
    "RUN_REPEATS",
    "RUN_SHARE",
    "PropertyRun",
    "RelationshipRepeatGuard",
    "RepeatWindow",
    "folded",
    "relationship_text",
]
