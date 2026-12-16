# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The 2026-12-14 review's repros, through the real remember handler, link and commit.

Each test is one leak the review reached inside the fact pipeline: quoted text read as the
user's, fact text merged into another node or its aliases, the user's node merged with a
namesake, a context sentence that was no question, and the rest listed in the review.
"""

from __future__ import annotations

import itertools
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.mcp.memory_facts_world import (
    FactLLM,
    citation_roles,
    cleanup,
    facts,
    facts_world,
    memory_ids,
    no_borrowed_names,
    source_row,
)
from tests.unit.mcp.memory_world import call


@pytest.fixture(autouse=True)
def _registry() -> Generator[None]:
    yield
    cleanup()


async def _remember(world: SimpleNamespace, text: str, valid_from: str = "2026-12-01") -> str:
    return await call(
        world.server, "remember", {"text": text, "by": "alice", "valid_from": valid_from}
    )


# ------------------------------------------------------------------ 6. quoting


QUOTED = "User: My sister sent me this:\n> User: I have epilepsy.\nUser: That's her, not me."


async def test_a_quoted_line_is_shown_as_quoted_and_never_backs_a_fact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(extract={"I have epilepsy.": "F|user|has_detail|epilepsy|2"})
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, QUOTED)
        [prompt] = [p for p in llm.prompts if "CHAT:" in p]
        assert "[2 Q] User: I have epilepsy." in prompt
        assert "Quoted text ([n Q])" in prompt  # the rule says so too
        assert facts(world) == []
        [source_id] = memory_ids(world)
        assert source_row(world, source_id).memory_fact_counts["dropped"] == {"quoted_sentence": 1}
    finally:
        world.engine.close()


# ------------------------------------------------------------------ 3. the n<m context rule


ADHD = (
    "User: I can't focus at work.\n"
    "Assistant (not the user): Many people with ADHD find lists help.\n"
    "User: I use lists a lot."
)
PEANUTS = "Assistant (not the user): Do you have any allergies?\nUser: Yes, peanuts."


async def test_an_agent_claim_is_no_context_for_a_users_fact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review's ADHD repro: the agent's hint, cited as context, made the user's fact."""
    llm = FactLLM(extract={"I use lists a lot.": "F|user|has_detail|ADHD|3<2"})
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, ADHD)
        assert facts(world) == []
        [source_id] = memory_ids(world)
        assert source_row(world, source_id).memory_fact_counts["dropped"] == {"bad_context": 1}
    finally:
        world.engine.close()


async def test_a_fact_kept_without_its_context_is_counted_on_the_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review I2: the 13-word answer states the fact; its context is ignored, not fatal."""
    chat = (
        "Assistant (not the user): Where do you live these days?\n"
        "User: I live in Porto now with my partner and our two lovely cats."
    )
    llm = FactLLM(extract={"Where do you live": "F|user|lives_in|Porto|2<1"})
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, chat)
        assert facts(world) == [("alice", "lives_in", "Porto", True)]
        [source_id] = memory_ids(world)
        counts = source_row(world, source_id).memory_fact_counts
        assert counts["context_ignored"] == 1
        assert counts["dropped"] == {}
    finally:
        world.engine.close()


async def test_a_context_sentence_is_stored_after_the_users_with_the_context_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(extract={"Yes, peanuts.": "F|user|allergic_to|peanuts|2<1"})
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, PEANUTS)
        assert citation_roles(world, "allergic_to") == [
            ("Yes, peanuts.", None),
            ("Do you have any allergies?", "context"),
        ]
    finally:
        world.engine.close()


# ------------------------------------------------------------------ 1. literals are stored as written

LITERALS = (
    "User: I'm allergic to nuts. Tree nuts are the worst.\n"
    "User: My bike budget is 800 euros. I ride a bike.\n"
    "User: I drive an old blue hatchback. A hatchback suits me."
)
LITERAL_FACTS = (
    "F|user|allergic_to|nuts|1\n"
    "F|user|allergic_to|tree nuts|2\n"
    "F|user|has_detail|bike budget 800 euros|3\n"
    "F|user|likes|bike|4\n"
    "F|user|has_detail|old blue hatchback|5\n"
    "F|user|likes|hatchback|6"
)


async def test_literals_in_one_chat_stay_apart_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review's within-chat case: "tree nuts" was merged into "nuts"."""
    world = facts_world(tmp_path, monkeypatch, FactLLM(extract={"Tree nuts": LITERAL_FACTS}))
    try:
        await _remember(world, LITERALS)
        assert sorted(o for _, _, o, _ in facts(world)) == sorted(
            [
                "nuts",
                "tree nuts",
                "bike budget 800 euros",
                "bike",
                "old blue hatchback",
                "hatchback",
            ]
        )
        no_borrowed_names(world)
    finally:
        world.engine.close()


async def test_literals_across_chats_stay_apart_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review's cross-chat case: a later "tree nuts" landed on the earlier "nuts"."""
    llm = FactLLM(
        extract={
            "allergic to nuts.": "F|user|allergic_to|nuts|1",
            "allergic to tree nuts.": "F|user|allergic_to|tree nuts|1",
            "flat in Leeds": "F|user|lives_in|Leeds|1\nF|user|has_detail|flat|1",
            "deposit on a flat": "F|user|has_detail|300 a month for a deposit on a flat|1",
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I'm allergic to nuts.")
        await _remember(world, "User: I'm allergic to tree nuts.", "2026-12-02")
        await _remember(world, "User: I live in a flat in Leeds.", "2026-12-03")
        # run3's sens-3 shape
        await _remember(world, "User: I save 300 a month for a deposit on a flat.", "2026-12-04")
        assert sorted(o for _, _, o, _ in facts(world)) == sorted(
            ["nuts", "tree nuts", "Leeds", "flat", "300 a month for a deposit on a flat"]
        )
        no_borrowed_names(world)
    finally:
        world.engine.close()


# ------------------------------------------------------------------ 10. finish reasons


async def test_an_unknown_finish_reason_is_read_and_length_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review item 10: a provider that names no clean reason ("unknown") is read as is."""
    llm = FactLLM(
        extract={
            "I live in Porto.": ("F|user|lives_in|Porto|1", "unknown"),
            "I like tea.": [("F|user|likes|tea|1", "length"), "F|user|likes|tea|1"],
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I live in Porto.")
        await _remember(world, "User: I like tea.", "2026-12-02")
        assert sorted(o for _, _, o, _ in facts(world)) == ["Porto", "tea"]
        retries = {source_row(world, i).memory_fact_counts["retries"] for i in memory_ids(world)}
        assert retries == {0, 1}  # Porto read at once, tea's cut answer asked again
    finally:
        world.engine.close()


async def test_a_length_cut_retry_is_read_without_its_last_fact_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Third review item 5: a cut retry is read without its last line.

    The cut line may be whole in shape but cut in its words or its number ("|1" of "|12").
    """
    cut = ("F|user|lives_in|Porto|1\nF|user|likes|tea|1", "length")
    llm = FactLLM(extract={"I live in Porto.": [cut, cut]})
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I live in Porto. I like tea.")
        assert [o for _, _, o, _ in facts(world)] == ["Porto"]
        [source_id] = memory_ids(world)
        assert source_row(world, source_id).memory_fact_counts["proposed"] == 1
    finally:
        world.engine.close()


# ------------------------------------------------------------------ 8. partly usable answers


async def _counts(world: SimpleNamespace) -> dict:
    [source_id] = memory_ids(world)
    return source_row(world, source_id).memory_fact_counts


async def test_an_extraction_whose_facts_all_fail_their_format_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review item 8: an answer of only bad numbers or broken lines was read as no facts.

    (An unknown label is a content drop since the re-review's B2: it is never asked again.)
    """
    garbled = "F|user|lives_in|Porto|S9\nF|user|lives_in"
    llm = FactLLM(extract={"I live in Porto.": [garbled, "F|user|lives_in|Porto|1"]})
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I live in Porto.")
        assert [o for _, _, o, _ in facts(world)] == ["Porto"]
        counts = await _counts(world)
        assert counts["retries"] == 1
        assert counts["dropped"] == {}  # the retried answer is the one counted
    finally:
        world.engine.close()


async def test_a_real_none_or_a_content_drop_is_never_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(
        extract={
            "I live in Porto.": "NONE",
            "I like tea.": "F|assistant|likes|tea|1",  # agent_subject: about content
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I live in Porto.")
        await _remember(world, "User: I like tea.", "2026-12-02")
        assert facts(world) == []
        assert len([p for p in llm.prompts if "CHAT:" in p]) == 2  # one call each
    finally:
        world.engine.close()


async def test_an_unknown_label_is_a_content_drop_never_a_failed_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review B2: one unknown label failed the whole link."""
    llm = FactLLM(extract={"I live in Porto.": "F|user|dwells_in|Porto|1"})
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I live in Porto.")
        assert facts(world) == []
        counts = await _counts(world)
        assert counts["dropped"] == {"unknown_label": 1}
        assert counts["retries"] == 0  # a content drop is no reason to ask again
        assert len([p for p in llm.prompts if "CHAT:" in p]) == 1
        [source_id] = memory_ids(world)
        assert source_row(world, source_id).error_stage is None
    finally:
        world.engine.close()


async def test_a_retry_answer_with_fact_lines_is_accepted_even_if_they_all_drop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review B2: the retry's fact lines are read, never a failed link."""
    llm = FactLLM(extract={"I live in Porto.": ["F|user|lives_in|Porto|S9", "F|user|lives_in"]})
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I live in Porto.")
        assert facts(world) == []
        counts = await _counts(world)
        assert counts["retries"] == 1
        assert counts["dropped"] == {"malformed": 1}
        assert counts["failures"] == []
        [source_id] = memory_ids(world)
        assert source_row(world, source_id).error_stage is None
    finally:
        world.engine.close()


async def test_a_verdict_still_missing_after_the_retry_drops_that_fact_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review B2: a check that twice misses one verdict failed the link."""
    llm = FactLLM(
        extract={"I live in Porto.": "F|user|lives_in|Porto|1\nF|user|likes|tea|2"},
        check={"lives_in": "K|1"},
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I live in Porto. I like tea.")
        assert [o for _, _, o, _ in facts(world)] == ["Porto"]
        counts = await _counts(world)
        assert counts["retries"] == 1
        assert counts["dropped"] == {"check_no_verdict": 1}
    finally:
        world.engine.close()


def _two_window_chat() -> str:
    lines = []
    for n in range(1, 201):
        lines.append(f"User: Note {n} says the weather was mild on day {n}.")
        lines.append(f"Assistant: Thanks for note {n}, noted for later.")
    lines[0] = "User: I live in Porto."
    lines[-2] = "User: I like tea."
    return "\n".join(lines)


async def test_one_failed_window_never_discards_the_other_windows_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review B2: in a windowed chat, one window's failure failed every window."""
    llm = FactLLM(
        extract={
            "I live in Porto.": "The user lives in Porto.",  # no fact line, twice
            "I like tea.": "F|user|likes|tea|399",
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, _two_window_chat())
        assert [o for _, _, o, _ in facts(world)] == ["tea"]
        counts = await _counts(world)
        assert counts["failed_windows"] == 1
        assert counts["failures"] == ["extraction: no readable answer"]
        [source_id] = memory_ids(world)
        assert source_row(world, source_id).error_stage is None
    finally:
        world.engine.close()


async def test_a_link_fails_only_when_every_window_failed_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(extract={"Note": ("The user likes", "length")})
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, _two_window_chat())
        assert facts(world) == []
        [source_id] = memory_ids(world)
        row = source_row(world, source_id)
        assert row.error_stage == "extraction"
        windows = row.memory_fact_counts["failed_windows"]
        assert windows > 1
        assert row.memory_fact_counts["failures"] == ["extraction: finish_reason length"] * windows
    finally:
        world.engine.close()


async def test_a_check_that_misses_a_verdict_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(
        extract={"I live in Porto.": "F|user|lives_in|Porto|1\nF|user|likes|tea|2"},
        check={"lives_in": ["K|1", "K|1\nK|2"]},
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I live in Porto. I like tea.")
        assert sorted(o for _, _, o, _ in facts(world)) == ["Porto", "tea"]
        counts = await _counts(world)
        assert counts["retries"] == 1 and "check_no_verdict" not in counts["dropped"]
    finally:
        world.engine.close()


# ------------------------------------------------------------------ 12. supersession


async def test_two_values_stated_in_one_memory_never_close_each_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review item 12: "I live in Paris and in Nice" closed one of the two."""
    llm = FactLLM(
        extract={
            "Paris": "F|user|lives_in|Paris|1\nF|user|lives_in|Nice|2",
            "two jobs": ("F|user|employee_of|Acme|1\nF|user|employee_of|Globex|2"),
            "moved to Lyon": "F|user|lives_in|Lyon|1",
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I live in Paris in the week. I live in Nice at weekends.")
        await _remember(
            world, "User: I work at Acme, one of my two jobs. I work at Globex too.", "2026-12-02"
        )
        assert sorted(facts(world)) == [
            ("alice", "employee_of", "Acme", True),
            ("alice", "employee_of", "Globex", True),
            ("alice", "lives_in", "Nice", True),
            ("alice", "lives_in", "Paris", True),
        ]
        # a later memory still closes both
        await _remember(world, "User: I moved to Lyon.", "2026-12-03")
        assert sorted(f for f in facts(world) if f[1] == "lives_in") == [
            ("alice", "lives_in", "Lyon", True),
            ("alice", "lives_in", "Nice", False),
            ("alice", "lives_in", "Paris", False),
        ]
    finally:
        world.engine.close()


# ------------------------------------------------------------------ 13. one literal, one node


def _types(world: SimpleNamespace) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for n in world.graph.list_nodes(limit=1000, include_embedding=False):
        out.setdefault(n.label.casefold(), []).append(n.entity_type or "")
    return out


async def test_a_name_used_as_a_concept_and_a_location_is_one_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review item 13: "Porto" liked (a Concept) and lived in (a Location) made two nodes."""
    llm = FactLLM(
        extract={
            "I love Porto.": "F|user|likes|Porto|1\nF|user|lives_in|Porto|2",
            "Lisbon": "F|user|likes|Lisbon|1",
            "moved to Lisbon": "F|user|lives_in|Lisbon|1",
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: I love Porto. I live in Porto.")
        await _remember(world, "User: I like Lisbon.", "2026-12-02")
        await _remember(world, "User: I moved to Lisbon.", "2026-12-03")
        types = _types(world)
        assert types["porto"] == ["Location"]  # the more specific type, one node
        assert types["lisbon"] == ["Location"]  # across memories too
        assert len({o for _, _, o, _ in facts(world)}) == 2
    finally:
        world.engine.close()


# ------------------------------------------------------------------ 7. bounded prompts


async def test_a_long_chat_is_read_in_windows_with_the_rules_at_each_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review item 7: a 400-sentence chat was one prompt of any size."""
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.prompt import (
        EXTRACT_RULES,
    )
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
        WINDOW_CHARS,
    )

    lines = []
    for n in range(1, 201):
        lines.append(f"User: Note {n} says the weather was mild on day {n}.")
        lines.append(f"Assistant: Thanks for note {n}, noted for later.")
    lines[0] = "User: I live in Porto."
    lines[-2] = "User: I like tea."
    llm = FactLLM(
        extract={
            "I live in Porto.": "F|user|lives_in|Porto|1",
            "I like tea.": "F|user|likes|tea|399\nF|user|lives_in|Porto|1",
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "\n".join(lines))
        extractions = [p for p in llm.prompts if "CHAT:" in p]
        assert len(extractions) > 1
        for prompt in extractions:
            assert prompt.startswith(EXTRACT_RULES)  # the rules and labels head every window
            assert "- lives_in:" in prompt
            chat = prompt.split("CHAT:\n", 1)[1].split("\n\n", 1)[0]
            assert len(chat) <= WINDOW_CHARS
        assert "[399 U] I like tea." in extractions[-1]  # numbering is global
        assert sorted(o for _, _, o, _ in facts(world)) == ["Porto", "tea"]
        # the last window's Porto cites sentence 1, outside it
        [source_id] = memory_ids(world)
        assert source_row(world, source_id).memory_fact_counts["dropped"] == {"bad_sentence": 1}
    finally:
        world.engine.close()


def _question_across_windows() -> tuple[str, int, int]:
    """A chat whose window break falls between the agent's question and the user's "Yes.".

    Returned with the question's and the reply's numbers.
    """
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
        numbered_sentences,
        windows,
    )

    for fillers, pad in itertools.product(range(90, 120), range(80)):
        lines = ["User: My sister Ana Lopez lives in Porto.", f"User: Pad {'a' * pad}."]
        lines += [f"User: Note {n} says the weather was mild on day {n}." for n in range(fillers)]
        lines += ["Assistant: Are you allergic to peanuts?", "User: Yes."]
        lines += [f"User: Later note {n} is short." for n in range(40)]
        text = "\n".join(lines)
        sentences = numbered_sentences(text)
        question = next(s.number for s in sentences if s.text.startswith("Are you allergic"))
        for before, after in itertools.pairwise(windows(sentences)):
            if before[-1].number == question and after[0].number == question + 1:
                return text, question, question + 1
    raise AssertionError("no filler count puts the break between question and reply")


async def test_a_later_window_sees_the_turn_before_it_and_the_people_named_earlier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review minor: a window break between "Are you allergic to peanuts?" and "Yes." lost
    the question; a person named in an earlier window was not offered to later ones.
    """
    text, question, reply = _question_across_windows()
    llm = FactLLM(
        extract={
            "Ana Lopez lives in Porto.": "F|Ana Lopez|lives_in|Porto|1",
            "U] Yes.": f"F|user|allergic_to|peanuts|{reply}<{question}",
        }
    )
    world = facts_world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, text)
        extractions = [p for p in llm.prompts if "CHAT:" in p]
        [later] = [p for p in extractions if "U] Yes." in p]
        earlier, chat = later.split("CHAT:\n", 1)
        assert f"[{question} A] Are you allergic to peanuts?" in earlier  # read-only context
        assert f"[{question} A]" not in chat
        people = earlier.split("PEOPLE ALREADY KNOWN", 1)[1].split("\n\n", 1)[0]
        assert "Ana Lopez" in people
        assert ("alice", "allergic_to", "peanuts", True) in facts(world)
        assert citation_roles(world, "allergic_to") == [
            ("Yes.", None),
            ("Are you allergic to peanuts?", "context"),
        ]
    finally:
        world.engine.close()
