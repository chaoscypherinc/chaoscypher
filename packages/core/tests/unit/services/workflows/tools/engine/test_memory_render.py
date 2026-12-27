# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""memory_render: the notation, recall's dated chats in search order, and the budget cut."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from chaoscypher_core.services.workflows.tools.engine.memory_render import (
    EMPTY_RECALL,
    PASSAGE_CHARS,
    PASSAGE_LIMIT,
    Provenance,
    compress_chat,
    cut_framed,
    cut_on_word,
    cut_to_budget,
    fact_line,
    join_chunks,
    render_passages,
    render_recall,
    tag,
)


ALICE = Provenance("memory", "alice", None, date(2026, 10, 20), None, None, chunk_id="m1")
MARCH = Provenance("memory", "alice", None, date(2026, 3, 2), None, None, chunk_id="m2")
BOB = Provenance("memory", "bob", None, date(2026, 10, 21), None, None, chunk_id="m3")


class FakeProv:
    """A dict-backed provenance lookup: chunks by id, memories' whole texts by source id."""

    def __init__(self, chunks: dict[str, Provenance], texts: dict[str, str] | None = None) -> None:
        self.chunks, self.texts = chunks, texts or {}

    def for_edge(self, edge_id: str) -> Provenance:
        raise AssertionError(f"recall reads no fact: asked for edge {edge_id}")

    def for_chunk(self, chunk_id: str) -> Provenance | None:
        return self.chunks.get(chunk_id)  # None: a chunk whose source row is gone

    def memory_text(self, source_id: str) -> str | None:
        return self.texts.get(source_id)


PROV = FakeProv(
    {
        "m1": ALICE,
        "m2": MARCH,
        "m3": BOB,
        "m4": replace(ALICE, chunk_id="m4"),
        **{f"g{i}": replace(MARCH, chunk_id=f"g{i}") for i in range(1, 7)},
    }
)


def _chunk(cid: str, text: str, source: str | None = None) -> dict[str, Any]:
    return {"chunk_id": cid, "original_content": text, "source_id": source or f"s-{cid}"}


def _result(chunks: list[dict[str, Any]]) -> dict[str, Any]:
    return {"success": True, "chunks": chunks, "retrieval_stats": {"mode": "hybrid"}}


def _recall(
    result: dict[str, Any],
    prov: FakeProv = PROV,
    passages: dict[str, Any] | None = None,
    **over: Any,
) -> str:
    kwargs: dict[str, Any] = {"budget": 1600, "more": False, **over}
    return render_recall(result, passages or _result([]), prov, **kwargs)


# ---------------------------------------------------------------------------
# cut_on_word and the notation
# ---------------------------------------------------------------------------


def test_cut_on_word_keeps_a_short_text_and_cuts_a_long_one_on_a_word() -> None:
    assert cut_on_word("Pierre moved to Lyon.", 21) == "Pierre moved to Lyon."
    assert cut_on_word("Pierre moved to Lyon in the spring.", 20) == "Pierre moved to..."
    cut = cut_on_word("Pierre moved to Lyon in the spring.", 23)
    assert cut == "Pierre moved to Lyon..." and len(cut) <= 23


def test_cut_on_word_hard_cuts_one_word_longer_than_the_limit() -> None:
    assert cut_on_word("Supercalifragilistic is long", 10) == "Superca..."


def test_the_notation_of_each_kind() -> None:
    p = Provenance(
        "memory", "user", None, date(2026, 10, 20), None, "Pierre moved to Lyon in the spring."
    )
    assert (
        fact_line("Pierre", "lives_in", "Lyon", p)
        == 'Pierre lives_in Lyon [user 2026-10-20] "Pierre moved to Lyon in the spring."'
    )
    closed = replace(p, valid_to=date(2026, 10, 21))
    assert tag(closed) == "[user 2026-10-20..2026-10-21, replaced]"
    title = "War and Peace, Book One, the long title of it"
    assert (
        tag(Provenance("doc", None, title, None, None, None))
        == "[doc War and Peace, Book One, the long...]"
    )
    assert tag(Provenance("pack", None, "literary", None, None, None)) == "[pack literary]"
    assert tag(Provenance("memory", "user", None, None, None, None)) == "[user]"


def test_a_long_sentence_is_cut_at_160_on_a_word_and_folded_to_one_line() -> None:
    sentence = "Pierre walked\nto the river " + "and back again " * 20
    line = fact_line("Pierre", "visits", "the river", replace(ALICE, sentence=sentence))
    quoted = line.split(" [alice 2026-10-20] ", 1)[1]
    assert quoted.startswith('"Pierre walked to the river and back')
    assert quoted.endswith('..."') and len(quoted) - 2 <= 160
    assert "\n" not in line


# ---------------------------------------------------------------------------
# compressed chats
# ---------------------------------------------------------------------------

WEDDING = (
    "User: My cousin is getting married.\n"
    "Assistant (not the user): How lovely! Who is he marrying?\n"
    "User: Mathilde.\n"
    "Assistant (not the user): Lovely. I'll remind you Thursday.\n"
)


def test_a_chat_keeps_the_user_and_the_question_a_short_reply_answers() -> None:
    assert compress_chat(WEDDING) == [
        "User: My cousin is getting married.",
        "Assistant (not the user): Who is he marrying?",
        "User: Mathilde.",
    ]


def test_a_chat_keeps_whole_sentences_and_unprefixed_text() -> None:
    long = "User: " + "We walked along the river and back again. " * 8
    assert compress_chat(long) == [long.strip()]
    # a note with no prefix is the user's own words
    assert compress_chat("Pierre moved to Lyon.") == ["User: Pierre moved to Lyon."]


# ---------------------------------------------------------------------------
# recall: dated chats in search order
# ---------------------------------------------------------------------------


def test_chats_print_dated_in_search_order_compressed() -> None:
    result = _result(
        [_chunk("m2", "User: I met Anna at a ball."), _chunk("m1", "User: Pierre moved to Lyon.")]
    )
    assert _recall(result) == (
        "[alice 2026-03-02]\n  User: I met Anna at a ball.\n"
        "[alice 2026-10-20]\n  User: Pierre moved to Lyon."
    )
    assert _recall(_result([_chunk("m3", WEDDING)])) == (
        "[bob 2026-10-21]\n"
        "  User: My cousin is getting married.\n"
        "  Assistant (not the user): Who is he marrying?\n"
        "  User: Mathilde."
    )


def test_recall_prints_no_fact_whatever_the_result_carries() -> None:
    """A graph result's facts are not read: recall is plain search over the chats."""
    result = _result([_chunk("m1", "User: Pierre moved to Lyon.")])
    result["graph_context"] = {
        "relationships": [{"edge_id": "e1", "source": "Pierre", "label": "lives_in"}]
    }
    assert _recall(result) == "[alice 2026-10-20]\n  User: Pierre moved to Lyon."


def test_two_chunks_of_one_memory_are_one_unit() -> None:
    result = _result(
        [
            _chunk("m1", "User: Pierre moved to Lyon.", source="mem"),
            _chunk("m3", "User: Boris came too."),
            _chunk("m4", "User: The flat is small.", source="mem"),
        ]
    )
    assert _recall(result) == (
        "[alice 2026-10-20]\n  User: Pierre moved to Lyon.\n  User: The flat is small.\n"
        "[bob 2026-10-21]\n  User: Boris came too."
    )


# A chat over 900 characters, stored as two chunks; the second starts inside the assistant's
# long turn, so a chunk read alone gives the assistant's words to the user.
MOVING = (
    "Moving house is one of the most stressful things there is, and people often "
    "underestimate how long the boxes take. "
)
AGENT_TURN = (
    "Assistant (not the user): That sounds like a lot to juggle. "
    + MOVING * 6
    + "I once lived in Porto, in a flat above a bakery. My sister is called Ingrid.\n"
)
LONG_CHAT = (
    "User: We are moving to Bristol in June and I have not packed a single box.\n"
    + AGENT_TURN
    + "User: Ha, thanks. The van is booked for the 14th.\n"
)
SPLIT = LONG_CHAT.index("I once lived")
LONG_HEAD = LONG_CHAT[:SPLIT]
LONG_TAIL = LONG_CHAT[SPLIT - 120 :]  # the second chunk overlaps the first by 120 characters
LONG_PROV = FakeProv({"c1": ALICE, "c2": replace(ALICE, chunk_id="c2")}, texts={"long": LONG_CHAT})


def test_a_long_chat_is_compressed_whole_so_the_agent_keeps_its_words() -> None:
    assert len(LONG_CHAT) > 900
    text = _recall(_result([_chunk("c2", LONG_TAIL, source="long")]), LONG_PROV)
    assert "Porto" not in text and "Ingrid" not in text  # the agent's, never the user's
    assert text == (
        "[alice 2026-10-20]\n"
        "  User: We are moving to Bristol in June and I have not packed a single box.\n"
        "  User: Ha, thanks. The van is booked for the 14th."
    )


def test_without_a_whole_text_the_hit_chunks_join_in_chat_order_without_the_overlap() -> None:
    chunks = [
        {**_chunk("c2", LONG_TAIL, source="long"), "chunk_index": 1},
        {**_chunk("c1", LONG_HEAD, source="long"), "chunk_index": 0},
    ]
    text = _recall(_result(chunks), FakeProv(LONG_PROV.chunks))  # no whole text
    assert "Porto" not in text
    assert text.count("Bristol") == 1 and text.count("The van is booked") == 1
    assert text.index("Bristol") < text.index("The van is booked")


def test_join_chunks_drops_the_overlap_and_keeps_order() -> None:
    assert join_chunks([LONG_HEAD, LONG_TAIL]) == LONG_CHAT
    assert join_chunks(["User: One. Two.", "User: Three."]) == "User: One. Two.\nUser: Three."
    assert join_chunks([]) == ""


def test_a_short_reply_at_a_chunk_start_keeps_the_question_before_it() -> None:
    prov = FakeProv({"w2": replace(BOB, chunk_id="w2")}, texts={"wed": WEDDING})
    reply = WEDDING[WEDDING.index("User: Mathilde.") :]
    text = _recall(_result([_chunk("w2", reply, source="wed")]), prov)
    assert "  Assistant (not the user): Who is he marrying?\n  User: Mathilde." in text


def test_a_chat_larger_than_the_room_shows_its_hit_region_first() -> None:
    lines = "".join(f"User: Note {i} is about the garden shed and the fence.\n" for i in range(30))
    chat = lines + "User: The spare key is under the blue flowerpot.\n"
    prov = FakeProv({"k1": ALICE}, texts={"keys": chat})
    hit = _chunk("k1", "User: The spare key is under the blue flowerpot.", source="keys")
    for more in (False, True):
        text = _recall(_result([hit]), prov, budget=300, more=more)
        assert text.startswith("[alice 2026-10-20]\n")
        assert "The spare key is under the blue flowerpot." in text
        assert len(text) <= (600 if more else 300)
        assert "ask with more=true" not in text or not more


TRAM = "User: Take tram number 37 from the station to the school.\n"
TRAM_CHAT = (
    "".join(f"User: Note {i} is about the garden shed and the fence.\n" for i in range(20))
    + TRAM
    + "".join(f"User: Later note {i} is about the new kitchen tiles.\n" for i in range(20))
)
TRAM_PROV = FakeProv(
    {"t1": ALICE, "s1": replace(BOB, chunk_id="s1")}, texts={"tram": TRAM_CHAT, "short": ""}
)


def test_an_over_size_chat_is_trimmed_and_shown_beside_a_chat_that_fits() -> None:
    """A chat larger than its share is cut to its hit window, never left out for a smaller one."""
    result = _result(
        [
            _chunk("s1", "User: The school starts at nine.", source="short"),
            _chunk("t1", TRAM.strip(), source="tram"),
        ]
    )
    for more in (False, True):
        text = _recall(result, TRAM_PROV, budget=800, more=more)
        assert text.startswith("[bob 2026-10-21]\n  User: The school starts at nine.\n")
        assert "tram number 37" in text
        assert "more" not in text.splitlines()[-1]  # nothing left out
        assert len(text) <= (1600 if more else 800)
    assert len(TRAM_CHAT) > 1600


def test_the_window_starts_at_the_best_ranked_hit_not_the_first_in_the_chat() -> None:
    """Every chunk of the chat matches; the one holding 37 ranks first, and the window is there."""
    tram_at = TRAM_CHAT.index(TRAM)
    parts = [TRAM_CHAT[:tram_at], TRAM_CHAT[tram_at : tram_at + 300], TRAM_CHAT[tram_at + 300 :]]
    prov = FakeProv({f"p{i}": replace(ALICE, chunk_id=f"p{i}") for i in range(3)}, {"t": TRAM_CHAT})
    ranked = [_chunk(f"p{i}", parts[i], source="t") for i in (1, 0, 2)]
    text = _recall(_result(ranked), prov, budget=400)
    assert "tram number 37" in text and "Note 0 " not in text


def test_chats_that_fit_are_shown_whole_in_search_order_before_a_long_one_is_cut() -> None:
    result = _result(
        [
            _chunk("m1", "User: Pierre moved to Lyon."),
            _chunk("t1", TRAM.strip(), source="tram"),
            _chunk("m3", "User: Boris came too."),
        ]
    )
    prov = FakeProv({**PROV.chunks, "t1": ALICE}, texts={"tram": TRAM_CHAT})
    text = _recall(result, prov, budget=700)
    assert text.startswith(
        "[alice 2026-10-20]\n  User: Pierre moved to Lyon.\n[alice 2026-10-20]\n"
    )
    assert "tram number 37" in text and len(text) <= 700
    # the top chat that fits is whole, never shared down; the next, with too little room, waits
    garden = "".join(f"User: Garden note {i} about the shed.\n" for i in range(6))
    two = FakeProv({"m1": ALICE, "m3": BOB}, texts={"a": garden, "b": garden.replace("G", "K")})
    pair = _result([_chunk("m1", "x", source="a"), _chunk("m3", "y", source="b")])
    text = _recall(pair, two, budget=400)
    assert text.count("Garden note") == 6 and "Karden" not in text
    assert text.endswith("(1 more, ask with more=true)")
    # the measured fill: chats that fit whole are as before when nothing is cut
    small = _result([_chunk("m1", "User: Pierre moved to Lyon."), _chunk("m3", "User: Boris.")])
    assert _recall(small, budget=700) == (
        "[alice 2026-10-20]\n  User: Pierre moved to Lyon.\n[bob 2026-10-21]\n  User: Boris."
    )


def test_the_trim_centres_on_the_hit_inside_a_long_turn_of_a_later_chunk() -> None:
    """A long turn whose start is in an earlier chunk is placed by its sentences, not its start."""
    turn = (
        "User: "
        + "".join(f"I keep thinking about the move, point {i}. " for i in range(12))
        + "The new flat is on Rue Garibaldi, third floor.\n"
    )
    chat = (
        "".join(f"User: Note {i} is about the garden shed and the fence.\n" for i in range(20))
        + turn
    )
    second = chat[chat.index("point 9.") :]  # the hit chunk starts inside the long turn
    prov = FakeProv({"h2": ALICE}, texts={"move": chat})
    text = _recall(_result([_chunk("h2", second, source="move")]), prov, budget=900)
    assert "Rue Garibaldi" in text
    assert "Note 0 " not in text


def test_with_more_on_the_tail_never_asks_for_more() -> None:
    chunks = [_chunk(f"g{i}", f"User: Note number {i} about the garden.") for i in range(1, 7)]
    text = _recall(_result(chunks), budget=60, more=True)
    assert text.endswith("more not shown)") and "ask with more=true" not in text


def test_a_chunk_without_a_source_row_is_skipped() -> None:
    result = _result([_chunk("gone", "User: Orphan text."), _chunk("m1", "User: Pierre moved.")])
    assert _recall(result) == "[alice 2026-10-20]\n  User: Pierre moved."
    assert render_passages(_result([_chunk("gone", "Orphan text.")]), PROV) == []


def test_a_chat_that_does_not_fit_gives_way_to_the_next_and_the_tail_counts_it() -> None:
    long = "User: " + "The garden needs work this spring. " * 12
    result = _result(
        [
            _chunk("g1", "User: Kai was born in August."),
            _chunk("g2", long),
            _chunk("g3", "User: Ok."),
        ]
    )
    text = _recall(result, budget=120)
    assert "Kai was born in August." in text and "User: Ok." in text
    assert "garden" not in text
    assert text.endswith("(1 more, ask with more=true)") and len(text) <= 120


def test_more_doubles_the_budget() -> None:
    chunks = [_chunk(f"g{i}", f"User: Note number {i} about the garden.") for i in range(1, 7)]
    short = _recall(_result(chunks), budget=200)
    longer = _recall(_result(chunks), budget=200, more=True)
    assert len(short) <= 200 < len(longer) <= 400


# ---------------------------------------------------------------------------
# passages, the budget
# ---------------------------------------------------------------------------


MANUAL = Provenance("doc", None, "Router manual", None, None, None)
PACK = Provenance("pack", None, "Field guide", None, None, None)
PASSAGE_PROV = FakeProv(
    {
        **PROV.chunks,
        "r1": replace(MANUAL, chunk_id="r1"),
        "r2": replace(MANUAL, chunk_id="r2"),
        "p1": replace(PACK, chunk_id="p1"),
        "r3": replace(MANUAL, chunk_id="r3"),
    }
)
RESET = (
    "To reset the router, hold the button on the back panel for ten seconds.\n"
    "1. Wait for the light to blink amber.\n2. Release the button."
)


def _passage_chunks() -> list[dict[str, str]]:
    return [
        {"chunk_id": "m1", "original_content": "Pierre moved to Lyon."},
        {"chunk_id": "r1", "original_content": RESET},
        {"chunk_id": "r2", "original_content": "Firmware updates install overnight. " * 20},
        {"chunk_id": "r1", "original_content": RESET},
        {"chunk_id": "p1", "original_content": "Oak leaves have rounded lobes."},
        {"chunk_id": "r3", "original_content": "The fourth passage is past the limit."},
    ]


def test_passages_list_document_and_pack_chunks_in_order_tagged_and_cut() -> None:
    lines = render_passages({"chunks": _passage_chunks()}, PASSAGE_PROV)
    assert PASSAGE_LIMIT == 3 and PASSAGE_CHARS == 320
    assert lines[0] == "Passages:"
    assert lines[1] == (
        '  [doc Router manual] "To reset the router, hold the button on the back panel for ten '
        'seconds. 1. Wait for the light to blink amber. 2. Release the button."'
    )
    assert lines[2].startswith('  [doc Router manual] "Firmware updates') and lines[2].endswith(
        '..."'
    )
    assert lines[3] == '  [pack Field guide] "Oak leaves have rounded lobes."'
    assert len(lines) == 1 + PASSAGE_LIMIT


def test_recall_lists_the_chats_then_the_passages() -> None:
    result = _result([_chunk("m4", "The weather was grey.")])
    text = _recall(result, PASSAGE_PROV, passages=_result([_chunk("r1", RESET)]))
    assert text.index("The weather was grey.") < text.index("Passages:")
    assert '2. Release the button."' in text


def test_no_passages_is_no_header() -> None:
    assert render_passages({"chunks": [{"chunk_id": "m1", "original_content": "x"}]}, PROV) == []


def test_the_budget_cuts_on_a_line_and_says_how_many_more() -> None:
    text = cut_to_budget([f"line {i}" for i in range(100)], budget=60)
    assert len(text) <= 60 and text.endswith("more, ask with more=true)")
    kept = text.splitlines()[:-1]
    assert kept == [f"line {i}" for i in range(len(kept))]
    assert text.splitlines()[-1] == f"({100 - len(kept)} more, ask with more=true)"
    assert cut_to_budget(["a", "b"], budget=60) == "a\nb"


def test_a_framed_cut_keeps_the_head_and_foot_and_cuts_the_body() -> None:
    body = [f"line {i}" for i in range(100)]
    text = cut_framed(["head"], body, ["foot"], budget=60)
    lines = text.splitlines()
    assert len(text) <= 60
    assert (lines[0], lines[-1]) == ("head", "foot")
    assert lines[-2].endswith("more, ask with more=true)")


@pytest.mark.parametrize("room", range(1, 30))
def test_a_framed_cut_never_runs_over_when_the_tail_does_not_fit_the_room(room: int) -> None:
    """A room left shorter than the "(N more ...)" tail: the answer is cut as one, within budget."""
    head, foot = ["h" * 20], ["f" * 20]
    budget = len(head[0]) + 1 + len(foot[0]) + 1 + room
    text = cut_framed(head, [f"line {i}" for i in range(100)], foot, budget=budget)
    assert len(text) <= budget


def test_recall_on_nothing_is_one_line() -> None:
    for result in ({}, _result([]), {"success": False, "error": "boom"}):
        assert _recall(result) == EMPTY_RECALL
        assert _recall(result, passages=result) == EMPTY_RECALL
    assert EMPTY_RECALL == "Nothing remembered about that yet."


def test_no_result_has_a_uuid_or_a_brace() -> None:
    chunk = _chunk("m1", "User: Pierre moved to Lyon.", source=f"{1:032x}")
    text = _recall(_result([chunk]))
    assert text and text != EMPTY_RECALL
    assert not re.search(r"[0-9a-f]{32}", text), text
    assert "{" not in text and "}" not in text, text
    assert text.isascii(), text


# ---------------------------------------------------------------------------
# small answers
# ---------------------------------------------------------------------------


def _three_chats_and_passages(budget: int, **over: Any) -> str:
    prov = FakeProv(
        {
            **{
                f"c{i}": Provenance("memory", "alice", None, date(2026, 10, i + 1), None, None)
                for i in range(3)
            },
            **{f"d{i}": Provenance("doc", None, "Manual", None, None, None) for i in range(3)},
        }
    )
    chats = _result(
        [_chunk(f"c{i}", f"I left the spare key number {i} at home.") for i in range(3)]
    )
    manual = _result([_chunk(f"d{i}", "Hold the button for a while. " * 20) for i in range(3)])
    return _recall(chats, prov, manual, budget=budget, **over)


@pytest.mark.parametrize("budget", [300, 400, 600, 800])
def test_the_passages_never_take_more_than_half_a_small_answer(budget: int) -> None:
    text = _three_chats_and_passages(budget)
    assert len(text) <= budget
    at = text.find("Passages:")
    passages = text[at:].split("\n(")[0] if at >= 0 else ""
    assert len(passages) <= budget // 2
    assert "spare key number 0 at home." in text


def test_at_the_shipped_size_the_passages_stay_whole() -> None:
    text = _three_chats_and_passages(6000)
    assert text.count("[doc Manual]") == 3 and "more" not in text


def test_passages_alone_may_fill_the_answer() -> None:
    prov = FakeProv(
        {f"d{i}": Provenance("doc", None, "Manual", None, None, None) for i in range(3)}
    )
    manual = _result([_chunk(f"d{i}", "Hold the button for a while. " * 20) for i in range(3)])
    assert _recall(_result([]), prov, manual, budget=1200).count("[doc Manual]") == 3


@pytest.mark.parametrize("budget", range(82, 400, 7))  # the setting starts at 200
def test_a_small_answer_shows_no_scrap_of_a_chat_and_counts_memories(budget: int) -> None:
    text = _three_chats_and_passages(budget)
    assert len(text) <= budget
    shown = [line for line in text.splitlines() if line.startswith("  User: I left")]
    assert all(len(line.strip()) >= 20 for line in shown)
    heads = text.count("[alice 2026-10-0")
    assert heads == len(shown)  # a head never stands without its chat
    if heads < 3:
        assert f"({3 - heads} more, ask with more=true)" in text


@pytest.mark.parametrize("name", [100, 150, 170, 180, 300])
def test_an_answer_is_never_the_count_alone(name: int) -> None:
    """The smallest answer the settings allow, and a speaker's name that takes all of it."""
    prov = FakeProv(
        {
            f"c{i}": Provenance("memory", "a" * name, None, date(2026, 10, i + 1), None, None)
            for i in range(2)
        }
    )
    chats = _result([_chunk(f"c{i}", "I left the spare key at home. " * 20) for i in range(2)])
    text = _recall(chats, prov, budget=200)
    assert len(text) <= 200
    first, tail = text.splitlines()[0], text.splitlines()[-1]
    assert first.startswith("[aaa") and tail == "(1 more, ask with more=true)"
