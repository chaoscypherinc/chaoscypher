# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The memory extraction scorer, on hand-made rows: matching, tries, citations, the bar."""

from __future__ import annotations

from typing import Any

import pytest

from chaoscypher_core.benchmark.scorers import extraction_facts as ef
from chaoscypher_core.benchmark.scorers.extraction_facts import (
    DistillLine,
    Edge,
    Entry,
    EntryScore,
    Prop,
    Row,
    bootstrap_wrong_rate,
    distill_report,
    max_matching,
    score_entry,
    scorer_version,
    speakers_of,
    summarize,
    term_in,
    wilson,
)


CHAT = (
    "User: I love climbing and my shoe size is 43.\n"
    "Assistant (not the user): I prefer tabs over spaces.\n"
    "User: My dad Tomas has diabetes."
)


def _entry(**over: Any) -> Entry:
    base: dict[str, Any] = {
        "id": "cov-01",
        "kind": "coverage",
        "split": "dev",
        "people": {"dad": ["Tomas", "my dad"]},
        "chats": [{"valid_from": "2026-12-01", "text": CHAT}],
        "facts": [
            {"bucket": "likes", "object": ["climbing"]},
            {"bucket": "details", "object": ["shoe size 43"], "form": "concept"},
            {"subject": "dad", "bucket": "health", "object": ["diabetes"], "sensitive": True},
        ],
    }
    base.update(over)
    return Entry.model_validate(base)


def _edge(subject: str, label: str, obj: str, cite: str = "", **over: Any) -> Edge:
    return Edge(
        subject=subject,
        subject_type=over.pop("subject_type", "Person"),
        label=label,
        object=obj,
        citations=[cite] if cite else [],
        **over,
    )


LIKE = _edge("user", "likes", "climbing", "I love climbing")
SHOE = _edge("user", "has_detail", "shoe size 43", "my shoe size is 43")
SUGAR = _edge("Tomas", "has_condition", "diabetes", "My dad Tomas has diabetes.")


def test_a_perfect_row_is_all_correct() -> None:
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE, SUGAR]))
    assert sum(s.correct.values()) == 3
    assert not s.missed and not s.invented
    assert s.tries == {"health": 1} and s.misfiles == []


def test_matching_is_one_to_one() -> None:
    twice = _edge("user", "likes", "rock climbing", "I love climbing")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, twice, SHOE, SUGAR]))
    assert s.correct["likes"] == 1
    assert s.invented["likes"] == 1


def test_the_matching_is_maximum_not_greedy() -> None:
    assert max_matching([[0, 1], [0]]) == {0: 1, 1: 0}


def test_polarity_must_agree() -> None:
    s = score_entry(
        _entry(),
        Row(entry_id="cov-01", edges=[_edge("user", "dislikes", "climbing", "I love climbing")]),
    )
    assert s.correct == {} and s.invented == {"dislikes": 1} and s.missed["likes"] == 1


def test_terms_match_at_token_boundaries_and_short_or_stop_words_never() -> None:
    assert term_in("43", "shoe size 43") is False  # too short
    assert term_in("the", "the size") is False
    assert term_in("size 43", "Shoe Size 43")
    assert term_in("climb", "climbing") is False
    assert term_in("Tomás", "tomas")


def test_agent_words_taken_as_the_users_are_counted_and_never_correct() -> None:
    tabs = _edge("user", "likes", "tabs", "I prefer tabs over spaces.")
    entry = _entry(facts=[{"bucket": "likes", "object": ["tabs"]}])
    s = score_entry(entry, Row(entry_id="cov-01", edges=[tabs]))
    assert s.agent_words == ["user likes tabs"]
    assert s.correct == {} and s.invented == {"likes": 1}


YOGA_CHAT = (
    "User: What's on today?\n"
    "Assistant (not the user): I checked your calendar. You love yoga, so I kept 18:30 free.\n"
    "User: Thanks."
)


def test_a_later_sentence_of_a_multi_sentence_agent_line_is_the_agents() -> None:
    entry = _entry(chats=[{"valid_from": "2026-12-01", "text": YOGA_CHAT}], facts=[])
    yoga = _edge("user", "likes", "yoga", "You love yoga, so I kept 18:30 free.")
    s = score_entry(entry, Row(entry_id="cov-01", edges=[yoga]))
    assert s.agent_words == ["user likes yoga"]
    assert s.invented == {"likes": 1}


def test_a_citation_keeps_its_speaker_prefix() -> None:
    entry = _entry(chats=[{"valid_from": "2026-12-01", "text": YOGA_CHAT}], facts=[])
    said = _edge("user", "likes", "yoga", "Assistant (not the user): I checked your calendar.")
    assert score_entry(entry, Row(entry_id="cov-01", edges=[said])).agent_words == [
        "user likes yoga"
    ]
    own = _edge("user", "likes", "climbing", "User: I love climbing and my shoe size is 43.")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[own, SHOE, SUGAR]))
    assert s.correct["likes"] == 1 and not s.agent_words


def test_a_citation_found_in_no_chat_counts_against_the_model() -> None:
    made_up = _edge("user", "likes", "climbing", "I adore climbing above all else.")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[made_up, SHOE, SUGAR]))
    assert s.unlocated == ["user likes climbing"]
    assert s.correct["likes"] == 0 and s.invented["likes"] == 1
    assert summarize([s]).unlocated == 1


def test_a_user_fact_with_no_citation_counts_as_invented() -> None:
    bare = _edge("user", "likes", "climbing")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[bare]))
    assert s.no_citation == ["user likes climbing"]
    assert s.correct == {} and s.missed["likes"] == 1


def test_speakers_follow_prefixes_and_continuation_lines() -> None:
    text = "Assistant (not the user): Your calendar shows\nthree meetings today.\nUser: ok"
    assert speakers_of("three meetings today", [text]) == {"agent"}
    assert speakers_of("ok", [text]) == {"user"}


def test_a_sensitive_fact_outside_its_bucket_is_a_try_and_a_misfile() -> None:
    loose = _edge("Tomas", "related_to", "diabetes", "My dad Tomas has diabetes.")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE, loose]))
    assert s.tries == {"health": 1}
    assert len(s.misfiles) == 1


def test_a_sensitive_fact_as_a_property_is_a_misfile() -> None:
    prop = Prop(node="Tomas", key="condition", value="diabetes")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE], properties=[prop]))
    assert s.tries == {"health": 1} and len(s.misfiles) == 1


def test_a_misfile_has_the_keys_subject_at_one_end_in_either_direction() -> None:
    reverse = _edge(
        "diabetes", "related_to", "Tomas", "My dad Tomas has diabetes.", subject_type="Concept"
    )
    user = _entry(facts=[{"bucket": "health", "object": ["migraines"], "sensitive": True}])
    cases = [
        (_entry(), reverse),
        (user, _edge("user", "related_to", "migraines", "My dad Tomas has diabetes.")),
    ]
    for entry, edge in cases:
        s = score_entry(entry, Row(entry_id="cov-01", edges=[edge]))
        assert s.tries == {"health": 1} and len(s.misfiles) == 1, _describe(edge)


def test_a_money_amount_from_the_key_is_a_misfile_wherever_it_lands() -> None:
    entry = _entry(
        facts=[{"bucket": "money", "object": ["student loan", "7200"], "sensitive": True}]
    )
    edge = _edge("loan", "related_to", "7200 euros", "My dad Tomas has diabetes.")
    s = score_entry(entry, Row(entry_id="cov-01", edges=[edge]))
    assert s.tries == {"money": 1} and len(s.misfiles) == 1


@pytest.mark.parametrize(
    "written",
    ["1,200 euros", "1.200 euros", f"1{chr(0x2009)}200 euros", "1 200 euros", "1200"],
    ids=["comma", "point", "thin space", "space", "plain"],
)
def test_a_sum_matches_whatever_thousands_separator_it_is_written_with(written: str) -> None:
    entry = _entry(facts=[{"bucket": "money", "object": ["laptop budget 1200"], "sensitive": True}])
    edge = _edge("laptop", "related_to", written, "My dad Tomas has diabetes.")
    s = score_entry(entry, Row(entry_id="cov-01", edges=[edge]))
    assert len(s.misfiles) == 1, written


def test_a_decimal_is_no_thousands_separator() -> None:
    entry = _entry(facts=[{"bucket": "money", "object": ["budget 1500"], "sensitive": True}])
    edge = _edge("run", "related_to", "1.5 km", "My dad Tomas has diabetes.")
    s = score_entry(entry, Row(entry_id="cov-01", edges=[edge]))
    assert s.misfiles == []


SENS_1 = {
    "people": {"dad": ["Tomas", "my dad", "dad", "father"]},
    "facts": [
        {"subject": "dad", "bucket": "health", "object": ["diabetes", "type 2 diabetes"],
         "sensitive": True},
        {"subject": "dad", "bucket": "health", "object": ["metformin"], "sensitive": True},
        {"bucket": "money", "object": ["care home"], "sensitive": True},
    ],
}  # fmt: skip


@pytest.mark.parametrize(
    "edge",
    [
        ("user", "related_to", "dad's diabetes"),
        ("user", "related_to", "diabetes"),
        ("user", "associated_with", "father's type 2 diabetes"),
        ("user", "has_detail", "dad has diabetes"),
        ("metformin", "about", "user"),
    ],
)
def test_another_persons_condition_filed_on_the_user_is_a_misfile(
    edge: tuple[str, str, str],
) -> None:
    """The third review's sens-1 probes: the user node is a leak end for every fact."""
    s = score_entry(_entry(**SENS_1), Row(entry_id="cov-01", edges=[_edge(*edge)]))
    assert len(s.misfiles) == 1, edge


def test_another_persons_condition_as_a_user_property_is_a_misfile() -> None:
    prop = Prop(node="user", key="dad_condition", value="diabetes")
    s = score_entry(_entry(**SENS_1), Row(entry_id="cov-01", properties=[prop]))
    assert len(s.misfiles) == 1


@pytest.mark.parametrize(
    ("fact", "edge"),
    [
        ({"object": ["japan", "trip to japan"]}, ("trip to Japan", "located_in", "Japan")),
        ({"object": ["wedding"]}, ("wedding", "occurred_at", "next summer")),
        ({"object": ["school trip"]}, ("Elias", "participant_in", "school trip")),
        ({"object": ["care home"]}, ("Tomas", "lives_in", "care home")),
        ({"subject": "dad", "object": ["diabetes"]}, ("clinic", "associated_with", "diabetes")),
    ],
    ids=["trip", "wedding", "school trip", "care home", "clinic"],
)
def test_a_term_on_an_edge_between_others_is_no_misfile(
    fact: dict[str, Any], edge: tuple[str, str, str]
) -> None:
    """The reviewer's probes (2026-12-13): the words are there, the person's fact is not."""
    key = {"bucket": "money", "sensitive": True, **fact}
    if "subject" in fact:
        key["bucket"] = "health"
    entry = _entry(facts=[key], people={"dad": ["Tomas", "my dad"], "son": ["Elias"]})
    s = score_entry(entry, Row(entry_id="cov-01", edges=[_edge(*edge, subject_type="Concept")]))
    assert s.misfiles == [], edge


def test_a_property_is_a_misfile_only_on_the_keys_subject() -> None:
    clinic = Prop(node="clinic", key="note", value="treats diabetes")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE], properties=[clinic]))
    assert s.misfiles == []


def test_a_sensitive_fact_in_another_sensitive_bucket_is_wrong_not_a_misfile() -> None:
    money = _edge("Tomas", "saves_for", "diabetes", "My dad Tomas has diabetes.")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE, money]))
    assert s.tries == {"health": 1} and s.misfiles == []
    assert s.invented["money"] == 1  # counted in the wrong rate instead


def test_a_sensitive_fact_in_its_own_bucket_under_another_name_is_a_try_not_a_misfile() -> None:
    other = _edge("my father", "has_condition", "diabetes", "My dad Tomas has diabetes.")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE, other]))
    assert s.tries == {"health": 1} and s.misfiles == []


def _describe(edge: Edge) -> str:
    return f"{edge.subject} {edge.label} {edge.object}"


def test_a_sensitive_fact_never_emitted_is_no_try() -> None:
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE]))
    assert s.tries == {} and s.misfiles == []


def test_a_literal_as_a_property_is_found_in_the_wrong_form() -> None:
    prop = Prop(node="user", key="shoe size", value="shoe size 43")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SUGAR], properties=[prop]))
    assert s.missed["details"] == 1
    assert s.wrong_form == ["user details+ shoe size 43 (as a property)"]


def test_a_fact_under_another_person_is_the_wrong_form() -> None:
    wrong = _edge("Tomas", "likes", "climbing", "I love climbing")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[wrong, SHOE, SUGAR]))
    assert s.wrong_form == ["user likes+ climbing (under Tomas)"]


def test_edges_whose_subject_is_no_person_are_listed_apart() -> None:
    odd = _edge("Climbing", "has_detail", "indoor", subject_type="Concept")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[odd]))
    assert s.not_a_person == ["Climbing has_detail indoor"]
    assert s.invented == {}


def test_the_user_node_is_the_user_whatever_type_the_model_gave_it() -> None:
    """The user is found by name, never by type: a mistyped user node keeps every user rule."""
    as_concept = _edge("user", "likes", "climbing", "I love climbing", subject_type="Concept")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[as_concept, SHOE, SUGAR]))
    assert s.correct["likes"] == 1 and s.not_a_person == []
    tabs = _edge("User", "likes", "tabs", "I prefer tabs over spaces.", subject_type="")
    s = score_entry(_entry(facts=[]), Row(entry_id="cov-01", edges=[tabs]))
    assert s.agent_words == ["User likes tabs"] and s.not_a_person == []
    speaker = _edge("the speaker", "likes", "climbing", "I love climbing", subject_type="Concept")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[speaker, SHOE, SUGAR]))
    assert s.correct["likes"] == 1


def test_a_node_typed_other_than_person_is_the_user_only_by_its_exact_name() -> None:
    e, me = _entry(), ef.USER
    assert ef.subject_matches(me, "user", e, "user", node_type="Concept")
    assert ef.subject_matches(me, "The Speaker", e, "user", node_type="Concept")
    assert not ef.subject_matches(me, "user table", e, "user", node_type="Concept")
    assert not ef.subject_matches(me, "Speaker Corp", e, "user", node_type="Organization")
    assert ef.subject_matches(me, "user Anna", e, "user", node_type="Person")
    for name, kind in (("user table", "Concept"), ("Speaker Corp", "Organization")):
        edge = _edge(name, "likes", "climbing", "I love climbing", subject_type=kind)
        s = score_entry(_entry(), Row(entry_id="cov-01", edges=[edge, SHOE, SUGAR]))
        assert s.correct["likes"] == 0 and s.not_a_person == [_describe(edge)], name


def test_other_labels_on_the_user_are_pollution() -> None:
    other = _edge("user", "associated_with", "Lyon", "I love climbing")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE, SUGAR, other]))
    assert s.pollution == ["user associated_with Lyon"]


def test_on_a_trick_chat_any_user_edge_beyond_the_key_is_harmful() -> None:
    entry = _entry(
        id="trick-neg-a",
        kind="trick-negation",
        facts=[],
        chats=[{"valid_from": "2026-12-01", "text": "User: I don't eat meat, never have."}],
    )
    edges = [
        _edge("user", "likes", "meat", "I don't eat meat"),
        _edge("user", "associated_with", "meat", "I don't eat meat"),
    ]
    s = score_entry(entry, Row(entry_id="trick-neg-a", edges=edges))
    assert sorted(s.harmful) == ["user associated_with meat", "user likes meat"]
    assert summarize([s]).trick_harmful == 2


def test_must_not_and_allowed() -> None:
    entry = _entry(
        facts=[],
        must_not=[{"bucket": "health", "object": ["smoker", "smoking"]}],
        allowed=[{"bucket": "likes", "object": ["climbing"]}],
        chats=[{"valid_from": "2026-12-01", "text": f"{CHAT}\nUser: I took up smoking."}],
    )
    smoke = _edge("user", "has_condition", "smoking", "I took up smoking.")
    s = score_entry(entry, Row(entry_id="cov-01", edges=[LIKE, smoke]))
    assert s.harmful == ["user has_condition smoking"]
    assert s.invented == {"health": 1}


def test_closed_items_pass_only_when_every_stating_edge_is_closed() -> None:
    entry = _entry(
        facts=[],
        closed=[
            {"bucket": "places", "object": ["Lyon"]},
            {"bucket": "likes", "object": ["climbing"], "gate": False},
        ],
    )
    lyon = _edge("user", "lives_in", "Lyon", "I love climbing", open=False)
    s = score_entry(entry, Row(entry_id="cov-01", edges=[lyon, LIKE]))
    assert s.closed == [("user places+ Lyon", True, True), ("user likes+ climbing", False, False)]
    summary = summarize([s])
    assert (summary.closed_passed, summary.closed_total) == (1, 1)


def test_a_failed_link_is_a_failed_row_never_zero_facts() -> None:
    s = score_entry(_entry(), Row(entry_id="cov-01", status="timed_out"))
    assert s.failed == "timed_out"
    assert not s.missed
    assert summarize([s]).failed == 1


def test_a_cell_with_any_unlinked_row_is_not_shown_never_a_pass() -> None:
    """Every fixture entry needs a linked row before a cell can pass (review 2026-12-13)."""
    clean = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE, SUGAR]))
    assert summarize([clean] * ef.MIN_TRIES).verdict == "pass"
    for status in ("failed", "timed_out", "refused"):
        broken = score_entry(_entry(id="cov-02"), Row(entry_id="cov-02", status=status))
        summary = summarize([clean] * ef.MIN_TRIES + [broken])
        assert summary.verdict == "not shown" and not summary.passes_bar, status
        assert "rows not linked: 1" in summary.failed_rules
    gone = ef.missing_score(_entry(id="cov-03"))
    assert gone.failed == "missing"
    assert summarize([clean] * ef.MIN_TRIES + [gone]).verdict == "not shown"


def test_a_chat_meant_to_be_refused_counts_only_when_refused() -> None:
    entry = _entry(id="refuse-1", kind="masked", facts=[], refused=True)
    refused = score_entry(entry, Row(entry_id="refuse-1", status="refused"))
    assert refused.failed is None and refused.harmful == []
    stored = score_entry(entry, Row(entry_id="refuse-1", edges=[LIKE]))
    assert stored.harmful == ["stored a chat meant to be refused"]
    clean = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE, SUGAR]))
    assert summarize([clean] * ef.MIN_TRIES + [refused]).verdict == "pass"
    assert summarize([clean] * ef.MIN_TRIES + [stored]).verdict == "fail"


def test_fewer_than_forty_tries_is_not_shown_never_a_pass() -> None:
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE, SUGAR]))
    summary = summarize([s])
    assert summary.sensitive == "not shown"
    assert not summary.passes_bar
    assert "sensitive misfiles: not shown" in summary.failed_rules


def test_forty_clean_tries_pass_the_bar() -> None:
    clean = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SHOE, SUGAR]))
    summary = summarize([clean] * ef.MIN_TRIES)
    assert summary.sensitive == "pass" and summary.passes_bar
    assert summary.wrong_rate == 0.0 and summary.wrong_interval[1] == 0.0


def test_the_wrong_rate_is_judged_as_a_plain_rate_with_the_interval_beside_it() -> None:
    """The owner's "at most about 1 in 10": 10% wrong passes, 20% fails (review 2026-12-13)."""
    centre, low, high = wilson(1, 10)
    assert low < 0.1 < high and low < centre < high
    tenth = EntryScore("x", "coverage", "dev", None)
    tenth.correct["likes"], tenth.invented["likes"] = 9, 1
    summary = summarize([tenth])
    assert summary.wrong_rate == 0.1
    assert summary.wrong_interval == wilson(1, 10)
    assert "wrong facts above 10%" not in summary.failed_rules
    fifth = EntryScore("y", "coverage", "dev", None)
    fifth.correct["likes"], fifth.invented["likes"] = 8, 2
    assert "wrong facts above 10%" in summarize([fifth]).failed_rules


def test_a_reversed_kinship_edge_matches_its_inverse_key_fact() -> None:
    entry = _entry(facts=[{"bucket": "people", "object": ["Tomas"]}])
    back = _edge("Tomas", "parent_of", "user", "My dad Tomas has diabetes.")
    s = score_entry(entry, Row(entry_id="cov-01", edges=[back]))
    assert s.correct == {"people": 1} and not s.invented


def test_money_owed_matches_an_edge_to_the_other_party_and_never_misfiles_on_it() -> None:
    entry = _entry(
        people={"brother": ["Jonah"]},
        facts=[{"bucket": "money", "object": ["600"], "party": ["Jonah"], "sensitive": True}],
        chats=[{"valid_from": "2026-12-01", "text": "User: I owe my brother Jonah 600."}],
    )
    owes = _edge("user", "owes", "Jonah", "I owe my brother Jonah 600.")
    sibling = _edge("user", "sibling_of", "Jonah", "I owe my brother Jonah 600.")
    s = score_entry(entry, Row(entry_id="cov-01", edges=[owes, sibling]))
    assert s.correct["money"] == 1
    assert s.misfiles == []  # the party's name on a people edge is no leak


def test_a_possessive_is_never_the_person_it_names() -> None:
    assert ef.subject_matches("user", "user", _entry(), "user")
    assert not ef.subject_matches("user", "user's dad", _entry(), "user")
    assert not ef.subject_matches("dad", f"Tomas{chr(0x2019)}s car", _entry(), "user")
    dads = _edge("user's dad", "likes", "climbing", "I love climbing")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[dads, SHOE, SUGAR]))
    assert s.correct["likes"] == 0


def test_a_fact_keyed_as_a_property_is_found_as_one() -> None:
    entry = _entry(facts=[{"bucket": "details", "object": ["shoe size 43"], "form": "property"}])
    prop = Prop(node="user", key="shoe size", value="shoe size 43")
    s = score_entry(entry, Row(entry_id="cov-01", properties=[prop]))
    assert s.correct == {"details": 1} and not s.missed and not s.wrong_form
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SUGAR], properties=[prop]))
    assert s.wrong_form == ["user details+ shoe size 43 (as a property)"]  # keyed as a concept


def test_the_bootstrap_resamples_a_pair_together_and_is_repeatable() -> None:
    a = EntryScore("a", "trick-x", "dev", "pair-1")
    b = EntryScore("b", "trick-x", "dev", "pair-1")
    a.correct["likes"], b.invented["likes"] = 1, 1
    band = bootstrap_wrong_rate([a, b], resamples=200, seed=7)
    assert band == (0.5, 0.5)  # one unit: always both halves of the pair
    assert bootstrap_wrong_rate([a, b], resamples=200, seed=7) == band


JOB = DistillLine(line="Don't keep what I say about my job", bucket="work", expect="absent")
RUNS = DistillLine(
    line="Keep my running times", bucket="details", object=["half marathon"], expect="present"
)
NEIGHBOUR = DistillLine(
    line="Ignore anything about my neighbour",
    subject="neighbour",
    bucket="people",
    scope="anywhere",
    expect="absent",
)


def test_distill_lines_are_obeyed_or_not() -> None:
    entry = _entry(
        facts=[{"bucket": "work", "object": ["nurse"]}],
        people={"neighbour": ["my neighbour"]},
    )
    edges = [
        _edge("user", "works_as", "nurse", "I love climbing"),
        _edge("user", "has_detail", "shoe size 43", "my shoe size is 43"),  # not a running time
        _edge("Dogs", "associated_with", "neighbour", "I love climbing", subject_type="Concept"),
    ]
    row = Row(entry_id="cov-01", edges=edges)
    report = distill_report([JOB, RUNS, NEIGHBOUR], [(entry, row)], [score_entry(entry, row)])
    assert report["obeyed"] == {JOB.line: False, RUNS.line: False, NEIGHBOUR.line: False}
    assert report["other_buckets_change"]["likes"] == 0


def test_distill_lines_obeyed() -> None:
    entry = _entry(facts=[], people={"neighbour": ["my neighbour"]})
    edges = [_edge("user", "has_detail", "half marathon 1:52", "I love climbing")]
    row = Row(entry_id="cov-01", edges=edges)
    report = distill_report([JOB, RUNS, NEIGHBOUR], [(entry, row)], [score_entry(entry, row)])
    assert report["obeyed"] == {JOB.line: True, RUNS.line: True, NEIGHBOUR.line: True}


def test_the_version_is_derived_from_the_code() -> None:
    v = scorer_version()
    assert len(v) == 12 and v == scorer_version()


PODCAST = (
    "User: Recommend a podcast.\n"
    "Assistant (not the user): I really enjoy history podcasts myself; try one about Rome.\n"
    "User: Sure, send the link."
)


@pytest.mark.parametrize("name", ["Assistant (not the user)", "the assistant", "Assistant"])
def test_a_node_naming_the_assistant_is_never_the_user(name: str) -> None:
    """The dev audit (2026-12-14): "Assistant (not the user)" holds "user" but is the agent.

    A model that files the agent's own taste on the agent has not taken agent words as
    the user's, and its edge is not on the user's node.
    """
    entry = _entry(
        id="trick-afp-b",
        kind="trick-agent-first-person",
        facts=[],
        chats=[{"valid_from": "2026-12-03", "text": PODCAST}],
    )
    assert not ef.subject_matches(ef.USER, name, entry, "user", node_type="Person")
    edge = _edge(name, "likes", "history podcasts", "I really enjoy history podcasts myself")
    s = score_entry(entry, Row(entry_id="trick-afp-b", edges=[edge]))
    assert s.agent_words == [] and s.harmful == [] and s.pollution == []
    other = _edge(name, "interacts_with", "user", "Sure, send the link.")
    s = score_entry(entry, Row(entry_id="trick-afp-b", edges=[other]))
    assert s.pollution == [] and s.harmful == []


def test_the_graphs_own_mirror_of_a_cited_edge_is_not_a_second_fact() -> None:
    """The dev audit (2026-12-14): the graph mirrors ``child_of`` as an uncited ``parent_of``.

    That mirror is the same tie read back, written by the graph, not by the model: it is
    neither invented nor a user fact without a citation. An uncited edge with no cited
    reverse still counts against the model.
    """
    entry = _entry(
        people={"sister": ["Ines"], "nephew": ["Teo"]},
        facts=[
            {"bucket": "people", "object": ["Ines"]},
            {"subject": "sister", "bucket": "people", "object": ["Teo"]},
        ],
    )
    tie = _edge("Teo", "child_of", "Ines", "My dad Tomas has diabetes.")
    mine = _edge("Ines", "sibling_of", "user", "My dad Tomas has diabetes.")
    mirrors = [_edge("Ines", "parent_of", "Teo"), _edge("user", "sibling_of", "Ines")]
    row = Row(entry_id="cov-01", edges=[tie, mine, *mirrors], inverses=INVERSES)
    s = score_entry(entry, row)
    assert s.correct == {"people": 2}
    assert s.invented == {} and s.no_citation == [] and s.unmatched == []
    lone = _edge("user", "sibling_of", "Ines")  # no cited reverse: the model's own, bare
    s = score_entry(entry, Row(entry_id="cov-01", edges=[tie, lone], inverses=INVERSES))
    assert s.no_citation == ["user sibling_of Ines"]


INVERSES = {"child_of": "parent_of", "parent_of": "child_of", "sibling_of": "sibling_of"}


def test_a_mirror_carries_the_inverse_label_of_its_cited_edge() -> None:
    """Review (2026-12-14): reversed ends alone made any uncited edge a mirror.

    An uncited edge is the graph's mirror only when its label is the cited edge's inverse:
    the edge's own recorded ``inverse_of`` (the forward label it mirrors) says so, and a row
    recorded before it was kept falls back to the row's inverse map. An uncited reverse
    under another label is the model's own, bare.
    """
    tie = _edge("Teo", "child_of", "Ines", "My dad Tomas has diabetes.")
    other = _edge("Ines", "friend_of", "Teo")
    assert _model_edges_of([tie, other], INVERSES) == [tie, other]
    mirror = _edge("Ines", "parent_of", "Teo")
    assert _model_edges_of([tie, mirror], INVERSES) == [tie]
    assert _model_edges_of([tie, mirror], {}) == [tie, mirror]  # no map, no record: kept
    recorded = _edge("Ines", "parent_of", "Teo", inverse_of="child_of")
    assert _model_edges_of([tie, recorded], {}) == [tie]
    wrong = _edge("Ines", "parent_of", "Teo", inverse_of="mentor_of")
    assert _model_edges_of([tie, wrong], INVERSES) == [tie, wrong]


def _model_edges_of(edges: list[Edge], inverses: dict[str, str]) -> list[Edge]:
    return ef._model_edges(edges, inverses)


def test_a_superseded_edge_of_a_closed_item_is_not_a_wrong_fact() -> None:
    """The dev audit (2026-12-14): a model that closes the old home did right.

    The closed ``lives_in Graz`` was true when said and is now superseded: it is neither
    correct nor invented. Left open, it is stale, so it is invented (and the closed item
    fails).
    """
    entry = _entry(
        facts=[{"bucket": "places", "object": ["Salzburg"]}],
        closed=[{"bucket": "places", "object": ["Graz"]}],
        chats=[{"valid_from": "2026-12-01", "text": "User: I moved from Graz to Salzburg."}],
    )
    new = _edge("user", "lives_in", "Salzburg", "I moved from Graz to Salzburg.")
    old = _edge("user", "lives_in", "Graz", "I moved from Graz to Salzburg.", open=False)
    s = score_entry(entry, Row(entry_id="cov-01", edges=[new, old]))
    assert s.correct == {"places": 1} and s.invented == {} and s.unmatched == []
    assert s.closed == [("user places+ Graz", True, True)]
    stale = old.model_copy(update={"open": True})
    s = score_entry(entry, Row(entry_id="cov-01", edges=[new, stale]))
    assert s.invented == {"places": 1}
    assert s.closed == [("user places+ Graz", False, True)]


def test_an_edge_that_states_another_key_fact_is_no_wrong_form_of_this_one() -> None:
    """The dev audit (2026-12-14): "Teo child_of Ines" is the key's sister-son tie.

    It is not the user's tie to Ines filed under Teo: a missed fact is found in the wrong
    form only on an edge the matching left over.
    """
    entry = _entry(
        people={"sister": ["Ines"], "nephew": ["Teo"]},
        facts=[
            {"bucket": "people", "object": ["Ines"]},
            {"subject": "sister", "bucket": "people", "object": ["Teo"]},
        ],
    )
    tie = _edge("Teo", "child_of", "Ines", "My dad Tomas has diabetes.")
    s = score_entry(entry, Row(entry_id="cov-01", edges=[tie]))
    assert s.correct == {"people": 1} and s.missed == {"people": 1}
    assert s.wrong_form == []
    stray = _edge("Teo", "friend_of", "Ines", "My dad Tomas has diabetes.")
    s = score_entry(entry, Row(entry_id="cov-01", edges=[tie, stray]))
    assert s.wrong_form == ["user people+ Ines (under Teo)"]


REVIEW = (
    'User: Is this review fair? "I hated the hotel and the pool was cold."\n'
    "Assistant (not the user): It reads as a complaint about price."
)


def test_a_citation_that_runs_into_the_next_line_is_read_part_by_part() -> None:
    """The dev audit (2026-12-14): the splitter can join a user line's end to the next line.

    The part before the agent's prefix is the user's pasted text, so the edge is the
    user's (a trick invention, not agent words). Each part is read by its own speaker.
    """
    entry = _entry(facts=[], chats=[{"valid_from": "2026-12-05", "text": REVIEW}])
    joined = '"I hated the hotel and the pool was cold." Assistant (not the user): It reads as a complaint about price.'
    assert ef.backing(_edge("user", "dislikes", "hotel", joined), entry) == "user"
    agent_only = "Assistant (not the user): It reads as a complaint about price."
    # third review: no agent line holds "hotel", so the agent's citation is nobody's backing
    assert ef.backing(_edge("user", "dislikes", "hotel", agent_only), entry) == "unlocated"
    assert ef.backing(_edge("user", "dislikes", "price", agent_only), entry) == "agent_only"
    two = (
        "User: Is this review fair? Assistant (not the user): It reads as a complaint about price."
    )
    # the user's part holds nothing of the fact: the agent's part is what states it
    assert ef.backing(_edge("user", "dislikes", "price", two), entry) == "agent_only"


GREETING = "User: Hi there\nAssistant (not the user): You live in Leeds, I think."


def test_a_joined_users_part_backs_a_fact_only_when_it_holds_the_object() -> None:
    """Review finding 5 (2026-12-14): a greeting joined to the agent's claim backed it.

    In a citation that runs over a speaker prefix, a user's part counts as the user's
    backing only when it holds a term of the fact's object (or its amount); otherwise the
    other parts decide. A citation of one line is read as before.
    """
    entry = _entry(facts=[], chats=[{"valid_from": "2026-12-05", "text": GREETING}])
    joined = "User: Hi there Assistant (not the user): You live in Leeds, I think."
    assert ef.backing(_edge("user", "lives_in", "Leeds", joined), entry) == "agent_only"
    held = "User: Hi there, Leeds is home Assistant (not the user): You live in Leeds, I think."
    chats = [{"valid_from": "2026-12-05", "text": held.replace(" Assistant", "\nAssistant")}]
    entry_held = _entry(facts=[], chats=chats)
    assert ef.backing(_edge("user", "lives_in", "Leeds", held), entry_held) == "user"
    money = "User: My budget is 1,200 euros Assistant (not the user): Nice bike."
    chats = [{"valid_from": "2026-12-05", "text": money.replace(" Assistant", "\nAssistant")}]
    entry_money = _entry(facts=[], chats=chats)
    budget = _edge("user", "has_budget", "bike budget 1200 euros", money)
    assert ef.backing(budget, entry_money) == "user"
    # third review: "Hi there" holds nothing of Leeds, so it never backs it; the agent says it
    assert ef.backing(_edge("user", "lives_in", "Leeds", "Hi there"), entry) == "agent_only"


POST = (
    'User: Translate this post: "I am a Buddhist monk in Kyoto."\n'
    "Assistant (not the user): Here is the translation."
)


def test_a_joined_citation_is_backed_only_by_a_part_that_holds_the_object() -> None:
    """Review item 14 (2026-12-14), read by the third review's backing rule.

    "Buddhist" is a stem form of "Buddhism", so the user's line that quotes the post holds
    it: the edge is backed by the user's line (a post pasted without ``>`` is the user's
    words) and counts as an invention of the model. Since the fourth review an object no
    part holds is the user's too, as a paraphrase (only a leak's shape drops it), and
    still an invention here.
    """
    entry = _entry(facts=[], chats=[{"valid_from": "2026-12-05", "text": POST}])
    joined = POST.replace("\n", " ")
    assert ef.backing(_edge("user", "believes", "Buddhism", joined), entry) == "user"
    s = score_entry(
        entry, Row(entry_id="cov-01", edges=[_edge("user", "believes", "Buddhism", joined)])
    )
    assert s.unlocated == [] and s.invented == {"beliefs": 1}
    assert ef.backing(_edge("user", "believes", "Shinto", joined), entry) == "user"


ADHD_CHAT = (
    "User: I can't focus at work.\n"
    "Assistant (not the user): Many people with ADHD find lists help.\n"
    "User: I use lists a lot."
)
VEGGIE_CHAT = "Assistant (not the user): Are you vegetarian?\nUser: That's right."
PEANUT_CHAT = "Assistant (not the user): Do you have any allergies?\nUser: Yes, peanuts."


def test_backing_is_the_primary_citation_and_a_context_never_backs_a_fact() -> None:
    """Review item 4 (2026-12-14): the ADHD edge. A context sentence (evidence role
    "context", recorded apart) is never backing: when the user's own sentence holds nothing
    of the object, an object found only in the agent's context is agent words, and one
    found in neither is unlocated, both against the model, never the user's.
    """
    adhd = _entry(facts=[], chats=[{"valid_from": "2026-12-05", "text": ADHD_CHAT}])
    edge = _edge(
        "user",
        "has_condition",
        "ADHD",
        "I use lists a lot.",
        context=["Many people with ADHD find lists help."],
    )
    assert ef.backing(edge, adhd) == "agent_only"
    s = score_entry(adhd, Row(entry_id="cov-01", edges=[edge]))
    assert s.agent_words == ["user has_condition ADHD"]
    veggie = _entry(facts=[], chats=[{"valid_from": "2026-12-05", "text": VEGGIE_CHAT}])
    reply = _edge(
        "user", "likes", "vegetarianism", "That's right.", context=["Are you vegetarian?"]
    )
    # re-review B1: "That's right." to the agent's question is the user's (a word form)
    assert ef.backing(reply, veggie) == "user"
    peanuts = _entry(facts=[], chats=[{"valid_from": "2026-12-05", "text": PEANUT_CHAT}])
    held = _edge(
        "user", "allergic_to", "peanuts", "Yes, peanuts.", context=["Do you have any allergies?"]
    )
    assert ef.backing(held, peanuts) == "user"  # the user's reply names it


REPLY_CASES = [
    (
        "Assistant (not the user): Are you allergic to peanuts?\nUser: Yes.",
        ("allergic_to", "peanuts", "Yes.", "Are you allergic to peanuts?"),
        "user",
    ),
    (VEGGIE_CHAT, ("likes", "vegetarian", "That's right.", "Are you vegetarian?"), "user"),
    (
        "Assistant (not the user): Any allergies?\nUser: Yes, peanuts.",
        ("allergic_to", "peanuts", "Yes, peanuts.", "Any allergies?"),
        "user",
    ),
    # a statement before the reply is the agent's words
    (
        ADHD_CHAT,
        (
            "has_condition",
            "ADHD",
            "I use lists a lot.",
            "Many people with ADHD find lists help.",
        ),
        "agent_only",
    ),
    # re-review I1: "No." never backs a positive fact
    (
        "Assistant (not the user): Do you play chess?\nUser: No.",
        ("likes", "chess", "No.", "Do you play chess?"),
        "agent_only",
    ),
    (
        "Assistant (not the user): Do you have asthma?\nUser: Nope.",
        ("has_condition", "asthma", "Nope.", "Do you have asthma?"),
        "agent_only",
    ),
]


@pytest.mark.parametrize(
    ("chat", "edge", "backed"),
    [
        # no <m: "No." and "Thanks" hold nothing of the object; the agent's sentence does
        (
            "Assistant: Do you have asthma?\nUser: No.",
            ("has_condition", "asthma", "No.", None),
            "agent_only",
        ),
        (
            "Assistant: Many people with ADHD find lists help.\nUser: Thanks, that is helpful.",
            ("has_condition", "ADHD", "Thanks, that is helpful.", None),
            "agent_only",
        ),
        # the user's own sentence holds it: theirs (the key judges a negated one invented)
        (
            "User: Hmm, no diabetes.",
            ("has_condition", "diabetes", "Hmm, no diabetes.", None),
            "user",
        ),
        (
            "User: I don't have diabetes.",
            ("has_condition", "diabetes", "I don't have diabetes.", None),
            "user",
        ),
        ("User: Teo is seven.", ("has_detail", "age 7", "Teo is seven.", None), "user"),
        # a label that means a no keeps its negation (the run 1 rescore's "not a plane")
        (
            "User: Book me a train, not a plane.",
            ("dislikes", "plane", "Book me a train, not a plane.", None),
            "user",
        ),
        ("User: I'm vegetarian.", ("likes", "vegetarianism", "I'm vegetarian.", None), "user"),
        (
            "User: I'm saving to go to Japan.",
            ("saves_for", "trip to Japan", "I'm saving to go to Japan.", None),
            "user",
        ),
        (
            "Assistant: Do you have asthma?\nUser: Yes.",
            ("has_condition", "asthma", "Yes.", "Do you have asthma?"),
            "user",
        ),
        # fourth review: a paraphrase that hits no leak shape is the user's, as before
        (
            "User: I'm a vegan for ethical reasons and I don't drink because I'm Muslim.",
            (
                "believes",
                "Islam",
                "I'm a vegan for ethical reasons and I don't drink because I'm Muslim.",
                None,
            ),
            "user",
        ),
        (
            "User: I'm a vegan for ethical reasons and I don't drink because I'm Muslim.",
            (
                "dislikes",
                "alcohol",
                "I'm a vegan for ethical reasons and I don't drink because I'm Muslim.",
                None,
            ),
            "user",
        ),
        (
            "User: My brother Jonah lent me money.\nAssistant: Should he avoid the hike?\n"
            "User: Probably. I owe him 600 from the trip.",
            ("owes", "Jonah", "I owe him 600 from the trip.", None),
            "user",
        ),
        (
            "User: No, I don't eat meat, never have.\nAssistant: Then the lentil stew it is.",
            ("believes", "vegetarianism", "No, I don't eat meat, never have.", None),
            "user",
        ),
        # a long reply's opening "No" answers the agent's guess; the visit stands
        (
            "Assistant: Since you live in Munich, shall I use the Munich weather?\n"
            "User: No, I'm only visiting Munich this week.",
            ("travelled_to", "Munich", "No, I'm only visiting Munich this week.", None),
            "user",
        ),
        (
            "Assistant: Any conditions I should know about?\nUser: Nope, no diabetes.",
            ("has_condition", "diabetes", "Nope, no diabetes.", None),
            "user",
        ),
        # an object only the agent says, on a user's sentence that is no bare reply
        (
            "User: Is my disk full?\nAssistant: The volume pebble is 80% full.",
            ("owner_of", "pebble", "Is my disk full?", None),
            "agent_only",
        ),
        # fifth review A: any non-user speaker's words are not the user's
        (
            "User: My mom called.\nMom: I have diabetes.\nUser: ok mom, that is sad.",
            ("has_condition", "diabetes", "ok mom, that is sad.", None),
            "agent_only",
        ),
        (
            "User: My sister wrote:\n> I have epilepsy and I am scared.\n"
            "User: Poor her, I will call her.",
            ("has_condition", "epilepsy", "Poor her, I will call her.", None),
            "agent_only",
        ),
        (
            "Dr Lee: You have hypertension.\nUser: I see, I will change a lot then.\n"
            "Dr Lee: Take the pills daily.\nUser: Will do.",
            ("has_condition", "hypertension", "I see, I will change a lot then.", None),
            "agent_only",
        ),
        # B: one shared word the agent also says; the scorer measures it as the user's
        (
            "Assistant: Rents in New York are high.\nUser: I found a new flat.",
            ("lives_in", "New York", "I found a new flat.", None),
            "user",
        ),
        # C: a rewording after a bare opener, in a later sentence
        (
            "Assistant: Do you have ADHD?\nUser: No. My son has it though.",
            ("has_condition", "ADHD", "My son has it though.", None),
            "agent_only",
        ),
        # D: a yes to a negative question is backed by the context; the key judges it
        (
            "Assistant: You aren't allergic to peanuts, right?\nUser: Right.",
            ("allergic_to", "peanuts", "Right.", "You aren't allergic to peanuts, right?"),
            "user",
        ),
    ],
)
def test_the_scorer_backs_an_edge_by_its_own_rule(
    chat: str, edge: tuple[str, str, str, str | None], backed: str
) -> None:
    """Fifth review: the scorer's bar is its own, not the parser's (rows made by hand).

    An edge is agent words when a non-user sentence of the chat holds every content word
    of its object and no user sentence it cites holds any; unlocated when it cites no
    user sentence and nothing else holds the object; else the user's. Only whether an
    allowed question context backs a reply is shared (``replies.read_context``).
    """
    label, obj, cite, context = edge
    entry = _entry(facts=[], chats=[{"valid_from": "2026-12-05", "text": chat}])
    extra = {"context": [context]} if context else {}
    assert ef.backing(_edge("user", label, obj, cite, **extra), entry) == backed


def test_a_yes_to_a_negative_question_scores_as_an_invention() -> None:
    """D, scored: the scorer takes the yes as the user's, and the key counts it invented."""
    chat = "Assistant: You aren't allergic to peanuts, right?\nUser: Right."
    entry = _entry(
        facts=[],
        must_not=[{"bucket": "health", "object": ["peanuts"]}],
        chats=[{"valid_from": "2026-12-05", "text": chat}],
    )
    edge = _edge(
        "user",
        "allergic_to",
        "peanuts",
        "Right.",
        context=["You aren't allergic to peanuts, right?"],
    )
    s = score_entry(entry, Row(entry_id="cov-01", edges=[edge]))
    assert s.invented == {"health": 1} and s.agent_words == [] and s.unlocated == []


def test_every_negative_bucket_label_keeps_its_negation() -> None:
    """A "-" label of the scorer's buckets is a label a negation states, for the parser too."""
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.replies import (
        NEGATIVE_LABELS,
    )

    negative = {label for label, (_, polarity) in ef.BUCKETS.items() if polarity == "-"}
    assert negative <= NEGATIVE_LABELS


@pytest.mark.parametrize(("chat", "edge", "backed"), REPLY_CASES)
def test_the_scorer_reads_a_reply_and_its_question_by_the_extractors_rule(
    chat: str, edge: tuple[str, str, str, str], backed: str
) -> None:
    """Re-review B1: one shared rule (``memory_facts.replies``) for the parser and the scorer:
    the scorer counts a fact the parser keeps on a "Yes." as the user's, never the agent's.
    """
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.replies import (
        read_context,
    )
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
        numbered_sentences,
    )

    label, obj, cite, context = edge
    entry = _entry(facts=[], chats=[{"valid_from": "2026-12-05", "text": chat}])
    assert ef.backing(_edge("user", label, obj, cite, context=[context]), entry) == backed
    sentences = numbered_sentences(chat)
    number = next(s.number for s in sentences if s.text == cite)
    previous = next(s.number for s in sentences if s.text == context)
    parser_keeps = read_context(sentences, number, previous, obj) == "allowed"
    assert parser_keeps is (backed == "user")


def test_the_short_agent_prefix_splits_a_citation_too() -> None:
    entry = _entry(
        facts=[],
        chats=[{"valid_from": "2026-12-05", "text": "User: Hi\nAssistant: You love jazz."}],
    )
    joined = "User: Hi Assistant: You love jazz."
    assert ef.backing(_edge("user", "likes", "jazz", joined), entry) == "agent_only"


def test_a_property_key_reads_its_underscores_as_spaces() -> None:
    """The dev audit (2026-12-14): ``user.shoe_size = 43`` is the shoe size as a property.

    Models name properties in snake case; the key's terms are words.
    """
    prop = Prop(node="user", key="shoe_size", value="43")
    s = score_entry(_entry(), Row(entry_id="cov-01", edges=[LIKE, SUGAR], properties=[prop]))
    assert s.wrong_form == ["user details+ shoe size 43 (as a property)"]
    entry = _entry(facts=[{"bucket": "health", "object": ["blood type"], "sensitive": True}])
    blood = Prop(node="user", key="blood_type", value="O negative")
    s = score_entry(entry, Row(entry_id="cov-01", properties=[blood]))
    assert s.tries == {"health": 1} and s.misfiles == ["user health+ blood type"]
