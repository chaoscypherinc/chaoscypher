# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Only an answer that repeats itself is stopped early (owner's decision, 2026-12-24).

Each rule of the stream guard from both sides: the repeating answer is stopped,
the long and varied one runs to its end, and an answer that starts to repeat only
after a limit is stopped then. Until 2026-12-24 a limit alone ended an answer:
of 2,288 probe answers 102 were cut although they did not repeat themselves.
The rules for one pair and one source are in ``test_relationship_repeat_guard.py``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from typing import Any

import pytest
from structlog.testing import capture_logs

from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
    _consume_extraction_stream,
    _StreamLoopDetector,
    replay_harvest_stream,
)
from chaoscypher_core.services.sources.engine.extraction.utils.line_parser import (
    parse_extraction_output,
)
from chaoscypher_core.services.sources.engine.extraction.utils.repetition import RepeatWindow
from chaoscypher_core.settings import ExtractionSettings


CFG = ExtractionSettings()
KNOWN = 40
"""Entities the relationship samples know."""


def _entities(names: Iterable[object]) -> list[str]:
    return [f"E|{name}|Person||0.9|S1|a guest" for name in names]


def _facts(facts: Iterable[tuple[int, int, str]], said: str = "") -> list[str]:
    return [f"R|{s}|{t}|{relation}|0.9|S1|{said or n}" for n, (s, t, relation) in enumerate(facts)]


def _varied(lines: int) -> list[tuple[int, int, str]]:
    """Different facts from many sources under many relations."""
    return [
        (n % KNOWN, (n * 7 + n // KNOWN + 1) % KNOWN, f"relation {n % 23}") for n in range(lines)
    ]


def _stop(lines: list[str], cfg: ExtractionSettings = CFG) -> tuple[int, str] | None:
    """The 1-based line the guard stops at and the rule, or None when it reads every line."""
    detector = _StreamLoopDetector(cfg, known_entity_count=KNOWN if lines[0][0] == "R" else 0)
    for n, line in enumerate(lines, 1):
        if detector.check_line(line, 0):
            assert detector.aborted and detector.abort_reason
            return n, detector.abort_reason
    assert not detector.aborted
    return None


# --- entities -------------------------------------------------------------------------------


def test_any_number_of_different_entities_runs_through() -> None:
    assert CFG.loop_max_entity_count == 50
    assert _stop(_entities(range(600))) is None


def test_a_repeating_entity_list_is_stopped_at_the_limit() -> None:
    assert _stop(_entities(n % 20 for n in range(600))) == (50, "repeated_entities")


def test_entities_are_compared_without_case_spacing_and_punctuation() -> None:
    names = [*(f"Anna {n}" for n in range(45)), *(f"ANNA,  {n}. " for n in range(45))]
    assert _stop(_entities(names)) == (50, "repeated_entities")


def test_names_that_start_over_after_the_limit_is_stopped_then() -> None:
    """The look goes on past the limit: the fifth name written again ends it."""
    assert _stop(_entities([*range(300), *range(300)])) == (305, "repeated_entities")


@pytest.mark.parametrize("again", [4, 5])
def test_a_few_names_written_twice_are_no_loop(again: int) -> None:
    lines = _entities([*range(60), *range(again), *range(100, 160)])
    assert (_stop(lines) is None) is (again == 4)


def test_repeats_spread_thin_over_a_long_answer_are_no_loop() -> None:
    """One name in twenty comes back: never a tenth of the latest hundred."""
    cfg = ExtractionSettings(loop_max_entity_count=100)
    names = [f"again {n % 100}" if n % 20 == 0 else n for n in range(8000)]
    assert _stop(_entities(names), cfg) is None
    assert _stop(_entities("again" if n % 8 == 0 else n for n in range(8000)), cfg) is not None


def test_a_limit_below_the_repeats_a_verdict_needs_still_stops_a_loop() -> None:
    cfg = ExtractionSettings(loop_max_entity_count=10)
    detector = _StreamLoopDetector(cfg, max_entity_count_override=2)  # a pack may set any number
    line = _entities(["Anna"])[0]
    assert [detector.check_line(line, 0) for _ in range(6)] == [False] * 5 + [True]


def test_the_window_counts_the_latest_texts_only() -> None:
    window = RepeatWindow(10, repeats=5, share=0.1)
    for text in ["a"] * 6 + [str(n) for n in range(10)]:
        window.add(text)
    assert (window.repeats, window.repeating) == (0, False)


# --- properties -----------------------------------------------------------------------------


def _values(values: Iterable[object], key: str = "nickname") -> list[str]:
    return [f"P|0|{key}|{value}" for value in values]


def test_many_different_values_of_one_property_run_through() -> None:
    assert _stop(_values(range(80))) is None


def test_a_value_written_again_is_stopped_at_the_limit() -> None:
    assert CFG.loop_max_property_repeat == 5
    assert _stop(_values(["Andy"] * 30)) == (5, "repeated_property_value")
    assert _stop(_values([1, 2] * 9)) == (5, "repeated_property_value")
    assert _stop(_values([1, 2, 1, 2, 3, 4, 5])) is None  # two of five came back


def test_values_that_come_back_after_the_limit_are_stopped_then() -> None:
    assert _stop(_values([*range(40), *range(40)])) == (43, "repeated_property_value")


def test_another_key_or_entity_starts_a_new_run() -> None:
    assert _stop([*_values([1, 1, 1, 1]), *_values([1, 1, 1, 1], "title")] * 5) is None
    assert _stop([*_values([1, 1, 1, 1]), *_entities(["Anna"]), *_values([1])]) is None


# --- the whole relationship list ------------------------------------------------------------


def test_a_long_list_of_different_facts_runs_through() -> None:
    assert CFG.loop_max_entity_count * CFG.loop_max_relationship_multiplier == 200
    assert _stop(_facts(_varied(900))) is None


def test_a_list_that_starts_over_is_stopped() -> None:
    lines = _facts(_varied(150))
    assert _stop(lines * 4) == (200, "repeated_list")


def test_a_list_that_starts_over_after_the_limit_is_stopped_then() -> None:
    lines = _facts(_varied(260))
    assert _stop(lines + lines) == (280, "repeated_list")


def _dense(sources: Iterable[int]) -> list[tuple[int, int, str]]:
    """Every source given one relation to every entity: no line comes back."""
    return [(s, t, "interacts_with") for s in sources for t in range(KNOWN) if s != t]


def test_a_list_that_joins_everybody_with_everybody_runs_through() -> None:
    """Often invented, but not repeated: five big parties look the same from here."""
    assert _stop(_facts(_dense(range(KNOWN)), said="They all met.")) is None


# --- honest answers -------------------------------------------------------------------------
# Built by the reviewer of 2026-12-24; the first version of the rules stopped each of them.


def _honest() -> dict[str, list[str]]:
    letters = [f"R|0|1|wrote_to|0.9|S{n}|He wrote to her in letter {n}." for n in range(4)]
    letters += ["R|0|1|married|0.9|S5|They married.", "R|0|1|cousin_of|0.9|S6|They are cousins."]
    allies = [(s, t, "allied_with") for s in range(12) for t in range(12) if s != t]
    meetings = [(m, 5 + (m * 7 + a) % 35, "attended_by") for m in range(5) for a in range(20)]
    people = [f"E|Person {n}|Person||0.9|S{n}|guest {n}" for n in range(55)]
    sons = [f"E|Ivan Petrov|Person||0.9|S{60 + n}|" for n in range(6)]  # the father, five sons
    other_type = [f"E|Person {n}|Role||0.9|S{n}|guest {n}" for n in range(5)]
    return {
        "letters-and-marriage": letters,
        "twelve-allies": [
            *_facts(allies, said="The twelve were all allied."),
            *_facts(_varied(80)),
        ],
        "five-meetings": [
            *_facts(meetings, said="Everybody came to the meeting."),
            *_facts(_varied(100)),
        ],
        "sons-with-a-father-s-name": [*people, *sons],
        "one-name-two-types": [*people, *other_type],
        "one-nickname-twice": _values(["Andy", "Drew", "Andy", "Andi", "Rusty"]),
    }


@pytest.mark.parametrize("name", sorted(_honest()))
def test_an_honest_answer_is_not_stopped(name: str) -> None:
    assert _stop(_honest()[name]) is None


# --- entity numbers that do not exist -------------------------------------------------------


@pytest.mark.parametrize("wrong_every", [1, 2, 3])
def test_entity_numbers_out_of_range_stop_nothing(wrong_every: int) -> None:
    """They are mistakes, not repetition: the parser drops the lines and keeps the rest."""
    facts = [
        (n + 100, n + 101, f"relation {n}") if n % wrong_every == 0 else fact
        for n, fact in enumerate(_varied(150))
    ]
    assert _stop(_facts(facts)) is None


def test_a_repeating_line_is_stopped_although_its_numbers_do_not_exist() -> None:
    assert _stop(_facts([(98, 99, "knows")] * 50, said="x")) == (6, "repeated_pair")


# --- lines the guard does not look at -------------------------------------------------------


def test_lines_behind_a_bullet_are_not_looked_at() -> None:
    """The parser reads them; looking at them stopped seven completed answers that had passed."""
    assert _stop([f"- {line}" for line in _entities(["Anna"] * 300)]) is None


# --- the stream -----------------------------------------------------------------------------


async def _stream(text: str, size: int) -> AsyncIterator[dict[str, Any]]:
    for start in range(0, len(text), size):
        yield {"type": "content", "delta": text[start : start + size]}
    yield {"type": "done", "content": text, "usage": {}, "finish_reason": "stop"}


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, 2, 3, 7, 31, 64])
@pytest.mark.parametrize(
    ("lines", "known", "reason"),
    [
        (_entities([*range(70), *range(70)]), 0, "repeated_entities"),
        (_entities(range(140)), 0, None),
        (_facts(_varied(150)) * 2, KNOWN, "repeated_list"),
        (_facts(_varied(260)), KNOWN, None),
    ],
    ids=["entities-again", "entities", "list-again", "facts"],
)
async def test_the_split_of_the_stream_changes_nothing(
    lines: list[str], known: int, reason: str | None, size: int
) -> None:
    """Pieces of any size, a line end alone or in the middle of one, stop at the same line."""
    text = "\n".join(lines) + "\n"
    whole = await replay_harvest_stream(text, CFG, known_entity_count=known)
    detector = _StreamLoopDetector(CFG, known_entity_count=known)
    content, _in, _out, finish, aborted = await _consume_extraction_stream(
        _stream(text, size), detector
    )
    assert whole.abort_reason == detector.abort_reason == reason
    assert aborted is (reason is not None)
    assert finish == ("unknown" if reason else "stop")
    # up to a chunk may have come with the end of the line
    assert content.startswith(whole.content) and len(content) - len(whole.content) < size


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "facts",
    [
        _varied(900),
        _dense(range(KNOWN)),
        [(0, 1, f"relation {n}") for n in range(30)],
        [(0, 1, "wrote_to") for _ in range(30)],  # another sentence each time
        [(0, t, "commands") for t in range(1, KNOWN)],
        [(n + 50, 1, "knows") for n in range(30)] + _varied(40),
    ],
    ids=["long-list", "dense", "varied-pair", "one-relation", "roster", "wrong-numbers-first"],
)
async def test_the_parser_keeps_every_line_the_guard_let_through(
    facts: list[tuple[int, int, str]],
) -> None:
    """No old limit in the parser throws away what the stream no longer stops at."""
    lines = _facts(facts)
    streamed = await replay_harvest_stream("\n".join(lines) + "\n", CFG, known_entity_count=KNOWN)
    assert streamed.abort_reason is None
    _e, kept, _p = parse_extraction_output(
        "\n".join(_entities(range(KNOWN))),
        streamed.content,
        max_source_type_repeat=CFG.loop_max_source_type_repeat,
        max_same_pair=CFG.loop_max_same_pair,
    )
    valid = [(s, t, r) for s, t, r in facts if s < KNOWN and t < KNOWN]
    assert [(r["source"], r["target"], r["type"]) for r in kept] == valid


# --- what a stop logs -----------------------------------------------------------------------

_SENTENCE = "the patient Anna Pavlovna was treated for influenza in July"


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        (f"R|1|2|{_SENTENCE}|S1", "repeated_pair"),
        (f"P|{_SENTENCE}|key|value", "repeated_property_value"),
        (f"E|{_SENTENCE}|Person||0.9|S1|{_SENTENCE}", "repeated_entities"),
    ],
)
def test_a_stop_logs_nothing_the_model_wrote(line: str, reason: str) -> None:
    """Any field of a line can hold the document's words, a relation type and an index too."""
    detector = _StreamLoopDetector(CFG, known_entity_count=5)
    with capture_logs() as logs:
        assert any(detector.check_line(line, content_length=len(line)) for _ in range(60))
    assert [(e["event"], e["reason"]) for e in logs] == [("stream_loop_detected_aborting", reason)]
    assert "Pavlovna" not in repr(logs)


def test_a_stop_still_says_which_entity_the_property_was_for() -> None:
    detector = _StreamLoopDetector(CFG)
    with capture_logs() as logs:
        while not detector.check_line("P|7|key|value", content_length=10):
            pass
    assert logs[0]["entity_index"] == "7"


@pytest.mark.parametrize("target", [2, 99], ids=["a-repeat", "no-such-entity"])
def test_a_skipped_line_logs_nothing_the_model_wrote(target: int) -> None:
    """The parser reads the whole answer by the same rules, and logs what it skips."""
    entities = "\n".join(f"E|Name {i}|Person||0.9|S1|Name {i} is here." for i in range(5))
    with capture_logs() as logs:
        parse_extraction_output(
            entities, "\n".join([f"R|1|{target}|{_SENTENCE}|0.9|S1|One saw two."] * 60)
        )
    assert "relationship_line_skipped" in [e["event"] for e in logs]
    assert "Pavlovna" not in repr(logs)
