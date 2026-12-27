# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The relationship repeat rules: one copy for the stream and the parser, never a roster.

Regression (2026-12-20 Glimmer 1.5 run): the stream loop detector and the
post-hoc parser keyed a consecutive streak on (source, relation), so a
correct roster ("Sergeant Ilyin wrote to X" for ten different people, probe
E8-hard) aborted the relationship pass for every model, as it would on a
real book. Both now run :class:`RelationshipRepeatGuard`: a pair past its limit
that repeats itself, the identical-line count and a (source, relation) with
more lines than there are entities plus the same-pair limit (slack for a
roster that restates a fact). Every shape below is flagged at the same line by
the stream (which stops there) and the parser (which skips the flagged lines).
Since 2026-12-24 a line counts as repeated only when its relation and its
evidence come back too: six facts about two people, or one relation proved by six
sentences, are no loop.

Loop shapes, with N entities known and the default limits (same pair 6,
identical line 10):

====================================  ==============================
shape                                 first flagged line
====================================  ==============================
roster of N-1 distinct targets        none
same roster, two lines restated       none
roster cycling in-range targets       N+7 (source/relation past N+6)
one pair, always another relation     none
the same, a line of it again later    none
the same, starting over later         its third line again
one relation, always a new sentence   none
an entity with itself, new relations  none
identical line                        6 (same pair)
identical line, same-pair cap raised  10 (identical line)
same target, cycling relation words   6 (same pair)
two identical lines interleaved       11 (same pair, first line's 6th)
one line again in other punctuation   6 (same pair)
====================================  ==============================
"""

from __future__ import annotations

import pytest

from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
    _StreamLoopDetector,
    replay_harvest_output,
)
from chaoscypher_core.services.sources.engine.extraction.utils.line_parser import (
    parse_extraction_output,
)
from chaoscypher_core.services.sources.engine.extraction.utils.repetition import (
    RelationshipRepeatGuard,
)
from chaoscypher_core.settings import ExtractionSettings


N = 31
"""Entities known to the relationship pass (the source and thirty others)."""

ENTITIES = "".join(
    f"E|Person {i}|Person||0.9|S1|Person {i} is named in the roster.\n" for i in range(N)
)


def _line(target: int, relation: str = "wrote_to", source: int = 0, said: str = "") -> str:
    said = said or f"Ilyin wrote to Person {target}."
    return f"R|{source}|{target}|{relation}|0.9|S1|{said}"


ROSTER = [_line(t) for t in range(1, N)]
CYCLING_ROSTER = ROSTER * 3
RESTATED_ROSTER = [*ROSTER, _line(3), _line(7)]  # two facts cited again from other sentences
IDENTICAL = [_line(1)] * 30
NEAR_LOOP = [_line(1, ("knows", "loves", "met")[i % 3]) for i in range(30)]
INTERLEAVED = [_line(1), _line(2)] * 15
VARIED_PAIR = [_line(1, f"relation {i}") for i in range(30)]
ONE_LINE_AGAIN = [*VARIED_PAIR, _line(1, "relation 7")]
STARTS_OVER = VARIED_PAIR * 2
LETTERS = [_line(1, said=f"He wrote letter {i}.") for i in range(30)]
OTHER_PUNCTUATION = [_line(1, said=s) for s in ("He wrote, twice.", "he wrote  twice")] * 15
SELF_PAIR = [_line(4, f"relation {i}", source=4) for i in range(30)]


def _stream_flags(lines: list[str], cfg: ExtractionSettings) -> int | None:
    """The 1-based line the stream detector aborts at, or None."""
    detector = _StreamLoopDetector(cfg, known_entity_count=N)
    return next((n for n, line in enumerate(lines, 1) if detector.check_line(line, 0)), None)


def _parser_flags(lines: list[str], cfg: ExtractionSettings) -> int | None:
    """The 1-based first line the parser skips, or None when it keeps every line."""
    _e, kept, _p = parse_extraction_output(
        ENTITIES,
        "\n".join(lines),
        max_source_type_repeat=cfg.loop_max_source_type_repeat,
        max_same_pair=cfg.loop_max_same_pair,
    )
    written = [(int(line.split("|")[2]), line.split("|")[3]) for line in lines]
    for n, (target, relation) in enumerate(written, 1):
        if n > len(kept) or (kept[n - 1]["target"], kept[n - 1]["type"]) != (target, relation):
            return n
    return None


@pytest.mark.parametrize(
    ("lines", "cfg", "flagged_at"),
    [
        (ROSTER, ExtractionSettings(), None),
        (RESTATED_ROSTER, ExtractionSettings(), None),
        (CYCLING_ROSTER, ExtractionSettings(), N + 7),
        (IDENTICAL, ExtractionSettings(), 6),
        (IDENTICAL, ExtractionSettings(loop_max_same_pair=50), 10),
        (NEAR_LOOP, ExtractionSettings(), 6),
        (INTERLEAVED, ExtractionSettings(), 11),
        (VARIED_PAIR, ExtractionSettings(), None),
        (ONE_LINE_AGAIN, ExtractionSettings(), None),
        (STARTS_OVER, ExtractionSettings(), 33),
        (LETTERS, ExtractionSettings(), None),
        (OTHER_PUNCTUATION, ExtractionSettings(), 6),
        (SELF_PAIR, ExtractionSettings(), None),
    ],
    ids=[
        "roster",
        "restated-roster",
        "cycling-roster",
        "identical",
        "identical-pair-cap-raised",
        "near-loop",
        "a-b",
        "varied-pair",
        "varied-pair-one-line-again",
        "varied-pair-starts-over",
        "letters",
        "other-punctuation",
        "self-pair",
    ],
)
def test_the_stream_and_the_parser_flag_the_same_line(
    lines: list[str], cfg: ExtractionSettings, flagged_at: int | None
) -> None:
    assert _stream_flags(lines, cfg) == flagged_at
    assert _parser_flags(lines, cfg) == flagged_at


@pytest.mark.asyncio
async def test_a_roster_of_distinct_targets_streams_to_the_end() -> None:
    """Thirty targets from one source under one relation: not a loop (the old rule cut it at 10)."""
    cfg = ExtractionSettings()
    assert cfg.loop_max_source_type_repeat < len(ROSTER)
    content, finish, aborted = await replay_harvest_output(
        "\n".join(ROSTER) + "\n", cfg, known_entity_count=N
    )
    assert (aborted, finish) == (False, "stop")
    assert content.count("\n") == len(ROSTER)


def test_the_parser_keeps_the_lines_after_a_flagged_one() -> None:
    """A submitted answer loses only its repeats, never what follows them."""
    lines = [*IDENTICAL[:12], _line(5, "commands"), _line(6, "commands")]
    _e, kept, _p = parse_extraction_output(ENTITIES, "\n".join(lines))
    assert [(r["target"], r["type"]) for r in kept] == [(1, "wrote_to")] * 5 + [
        (5, "commands"),
        (6, "commands"),
    ]


def test_the_key_folds_case_and_spacing_of_the_relation() -> None:
    guard = RelationshipRepeatGuard(max_identical=3, max_same_pair=50)
    assert guard.check(0, "wrote_to", 1, 10) is None
    assert guard.check("0", "Wrote_To ", "1", 10) is None
    assert guard.check(0, "wrote_to", 1, 10) == "repeated_line"
    assert guard.check(0, "wrote_to", 2, 10) is None  # another target is another line
    assert guard.check(0, "wrote_to", 1, 10, "a new sentence") is None


def test_a_roster_with_new_evidence_for_every_line_is_no_cycle() -> None:
    """Thirty people written to three times each, in ninety different letters."""
    guard = RelationshipRepeatGuard(max_identical=10, max_same_pair=6)
    assert all(guard.check(0, "wrote_to", n % 30, 31, f"letter {n}") is None for n in range(90))


def test_a_few_restated_lines_in_a_very_long_roster_are_no_cycle() -> None:
    guard = RelationshipRepeatGuard(max_identical=10, max_same_pair=6)
    targets = [*range(200), *range(8), *range(200, 300)]
    assert all(guard.check(0, "knows", t, 100, "x") is None for t in targets)


def test_the_past_entity_count_rule_needs_a_known_count() -> None:
    guard = RelationshipRepeatGuard(max_identical=50, max_same_pair=50)
    assert all(guard.check(0, "knows", t, 0) is None for t in range(1, 40))


def test_a_raised_pair_limit_still_wants_half_of_the_lines_repeated() -> None:
    guard = RelationshipRepeatGuard(max_identical=50, max_same_pair=12)
    said = [*range(9), 0, 1, 2]
    assert all(guard.check(0, "knows", 1, 31, str(n)) is None for n in said)
    assert [guard.check(0, "knows", 1, 31, str(n)) for n in (3, 4, 5)] == [
        None,
        None,
        "repeated_pair",
    ]
