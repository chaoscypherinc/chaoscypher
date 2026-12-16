# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The memory fact extractor's pure parts: speakers, sentences, the prompt and the parsers.

Code decides who said each line and numbers sentences within a line, never across one. The
model answers only ``F|subject|label|object|n`` lines (``n<m`` adds a context sentence), or
``NONE``; the parser is tolerant of decoration and drops one bad fact at a time, by reason.
"""

from __future__ import annotations

import itertools

import pytest

from chaoscypher_core.services.sources.engine.extraction.memory_facts.labels import FactLabel
from chaoscypher_core.services.sources.engine.extraction.memory_facts.parse import (
    ParsedFacts,
    parse_facts,
    parse_verdicts,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.prompt import (
    check_prompt,
    extract_prompt,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
    AGENT_PREFIX,
    USER_PREFIX,
    numbered_sentences,
    speaker_lines,
)
from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
    INSTRUCTIONS_HEADER,
)


LABELS = (
    FactLabel("likes", "The person enjoys the target", ("Concept", "Object")),
    FactLabel("lives_in", "The person lives in the place now", ("Location",)),
    FactLabel("allergic_to", "Something the person is allergic to", ("Concept",)),
    FactLabel("sibling_of", "A brother or sister", ("Person",)),
)
CHAT = (
    "User: I live in Porto. I love cycling\n"
    "every weekend.\n"
    "Assistant (not the user): Do you have any allergies?\n"
    "User: Yes, peanuts."
)


# ------------------------------------------------------------------ speakers and sentences


def test_prefixes_name_the_speaker_and_an_unprefixed_line_continues_it() -> None:
    assert speaker_lines(CHAT) == [
        ("user", "I live in Porto. I love cycling"),
        ("user", "every weekend."),
        ("agent", "Do you have any allergies?"),
        ("user", "Yes, peanuts."),
    ]


def test_the_short_assistant_prefix_is_the_agent_too() -> None:
    assert speaker_lines("Assistant: I prefer tabs.\n  User: me too") == [
        ("agent", "I prefer tabs."),
        ("user", "me too"),
    ]


def test_text_with_no_prefix_is_the_callers_own_words() -> None:
    assert speaker_lines("I live in Porto.\nI like tea.") == [
        ("user", "I live in Porto."),
        ("user", "I like tea."),
    ]


def test_lines_before_the_first_prefix_are_the_users_and_a_quoted_prefix_is_no_prefix() -> None:
    text = "Notes from today.\nAssistant: Hello.\n> User: I live in Rome.\nUser: ok"
    assert speaker_lines(text) == [
        ("user", "Notes from today."),
        ("agent", "Hello."),
        ("quoted", "User: I live in Rome."),
        ("user", "ok"),
    ]


def test_sentences_are_numbered_within_a_line_never_across_one() -> None:
    sentences = numbered_sentences(CHAT)
    assert [(s.number, s.speaker, s.text) for s in sentences] == [
        (1, "user", "I live in Porto."),
        (2, "user", "I love cycling"),
        (3, "user", "every weekend."),
        (4, "agent", "Do you have any allergies?"),
        (5, "user", "Yes, peanuts."),
    ]


def test_the_prefix_constants_are_the_chat_format() -> None:
    assert USER_PREFIX == "User:"
    assert AGENT_PREFIX == "Assistant (not the user):"


# ------------------------------------------------------------------ the prompts


def test_the_prompt_shows_numbered_sentences_labels_people_and_instructions() -> None:
    prompt = extract_prompt(
        numbered_sentences(CHAT),
        LABELS,
        examples=("F|user|likes|cycling|<n>  (a User line)",),
        people=("Ana",),
        instructions=("Keep my running times",),
    )
    assert "[1 U] I live in Porto." in prompt
    assert "[4 A] Do you have any allergies?" in prompt
    assert "- lives_in: The person lives in the place now" in prompt
    assert "Ana" in prompt
    assert INSTRUCTIONS_HEADER in prompt
    assert "- Keep my running times" in prompt
    assert "F|subject|label|object|n" in prompt
    assert "NONE" in prompt


def test_without_instructions_the_prompt_has_no_instructions_part() -> None:
    prompt = extract_prompt(numbered_sentences(CHAT), LABELS, examples=(), people=())
    assert INSTRUCTIONS_HEADER not in prompt


# ------------------------------------------------------------------ parsing facts


def _parse(answer: str, by: str = "alice") -> ParsedFacts:
    # "Ana" and "sister Ana" are people the graph knows (a subject is one, or in the chat)
    return parse_facts(
        answer, numbered_sentences(CHAT), LABELS, by=by, people=("Ana", "sister Ana")
    )


def test_plain_fact_lines_parse() -> None:
    parsed = _parse("F|user|lives_in|Porto|1\nF|user|likes|cycling|2")
    assert parsed.usable
    assert [(f.subject, f.label, f.object, f.sentence, f.context) for f in parsed.facts] == [
        ("alice", "lives_in", "Porto", 1, None),
        ("alice", "likes", "cycling", 2, None),
    ]
    assert not parsed.dropped


@pytest.mark.parametrize(
    "line",
    [
        "1. F|user|lives_in|Porto|1",
        "- F | user | lives_in | Porto | 1",
        "**F|user|lives_in|Porto|1**",
        "`F|user|lives_in|Porto|S1`",
        "* F|User|Lives In|Porto|[1].",
        "F|me|lives-in|Porto|1 ",
        "2) F|I|lives_in|Porto.|1",
    ],
)
def test_decoration_around_a_fact_line_is_tolerated(line: str) -> None:
    parsed = _parse(f"Here are the facts:\n```\n{line}\n```")
    assert parsed.usable
    [fact] = parsed.facts
    assert (fact.subject, fact.label, fact.object, fact.sentence) == (
        "alice",
        "lives_in",
        "Porto",
        1,
    )


def test_a_context_sentence_before_the_fact_is_kept_apart() -> None:
    [fact] = _parse("F|user|allergic_to|peanuts|5<4").facts
    assert (fact.sentence, fact.context) == (5, 4)


CONTEXTS = (
    "Assistant: Do you like sports?\n"
    "User: I like cycling and long walks on the weekend with my two dogs and friends.\n"
    "Assistant: Many people find lists help with focus.\n"
    "User: I use lists a lot.\n"
    "Assistant: Do you have any allergies?\n"
    "User: Peanuts, sadly.\n"
    "Assistant: Are you vegetarian?\n"
    "User: That's right.\n"
    "User: Yes.\n"
)


@pytest.mark.parametrize(
    ("line", "context"),
    [
        ("F|user|allergic_to|peanuts|6<5", 5),  # the question just before, the object
        ("F|user|likes|vegetarianism|8<7", 7),  # the question just before, a reply word
        ("F|user|likes|cycling|2<1", None),  # a long answer: kept, its context ignored
        ("F|user|likes|ADHD|4<3", "bad_context"),  # the review's ADHD case: m is no question
        ("F|user|allergic_to|peanuts|6<1", None),  # m is not the turn just before
        ("F|user|likes|vegetarianism|9<7", "bad_context"),  # n's turn does not follow m's
        ("F|user|allergic_to|peanuts|6<6", None),  # m is n
        ("F|user|allergic_to|peanuts|6<9", None),  # m comes after n
    ],
)
def test_a_context_sentence_is_only_the_question_just_before_a_short_reply(
    line: str, context: int | str | None
) -> None:
    """Review (2026-12-14): any earlier sentence could carry the object, so an agent's
    claim ("lists help with focus", an ADHD hint) became the user's fact. Re-review I2: a
    context that is not allowed drops the fact only when its own sentence cannot back it;
    else the fact is kept without the context (``context_ignored``).
    """
    parsed = parse_facts(line, numbered_sentences(CONTEXTS), LABELS, by="alice")
    if isinstance(context, str):
        assert parsed.facts == []
        assert parsed.dropped == {context: 1}
        return
    [fact] = parsed.facts
    assert fact.context == context
    assert parsed.dropped == {}
    assert parsed.context_ignored == (1 if context is None else 0)


REPLY_LABELS = (*LABELS, FactLabel("has_condition", "A health condition", ("Concept",)))


def _reply(chat: str, line: str) -> ParsedFacts:
    return parse_facts(line, numbered_sentences(chat), REPLY_LABELS, by="alice")


@pytest.mark.parametrize(
    ("chat", "line", "context"),
    [
        # re-review B1: "Yes." to the agent's question is the user's fact
        (
            "Assistant: Are you allergic to peanuts?\nUser: Yes.",
            "F|user|allergic_to|peanuts|2<1",
            1,
        ),
        # a word form of the object: "vegetarian" reads "vegetarianism"
        (
            "Assistant: Are you vegetarian?\nUser: That's right.",
            "F|user|likes|vegetarianism|2<1",
            1,
        ),
        ("Assistant: Any allergies?\nUser: Yes, peanuts.", "F|user|allergic_to|peanuts|2<1", 1),
        # re-review I2: the question is any sentence of the agent's turn just before
        (
            "Assistant: Any allergies? I ask because of the menu.\nUser: Peanuts.",
            "F|user|allergic_to|peanuts|3<1",
            1,
        ),
        # a 13-word answer is no short reply, but it states the fact itself
        (
            "Assistant: Where do you live these days?\n"
            "User: I live in Porto now with my partner and our two lovely cats.",
            "F|user|lives_in|Porto|2<1",
            None,
        ),
    ],
)
def test_a_short_reply_to_the_agents_question_is_the_users_fact(
    chat: str, line: str, context: int | None
) -> None:
    parsed = _reply(chat, line)
    [fact] = parsed.facts
    assert fact.context == context
    assert parsed.context_ignored == (1 if context is None else 0)
    assert parsed.dropped == {}


@pytest.mark.parametrize(
    ("chat", "line"),
    [
        ("Assistant: Do you play chess?\nUser: No.", "F|user|likes|chess|2<1"),
        ("Assistant: Do you have asthma?\nUser: Nope.", "F|user|has_condition|asthma|2<1"),
        ("Assistant: Do you have asthma?\nUser: Not really.", "F|user|has_condition|asthma|2<1"),
        ("Assistant: Any chess lately?\nUser: Nah, not since school.", "F|user|likes|chess|2<1"),
    ],
)
def test_a_negative_reply_never_backs_a_positive_fact(chat: str, line: str) -> None:
    """Re-review I1: "No." once admitted the question as the context of a positive fact."""
    parsed = _reply(chat, line)
    assert parsed.facts == []
    assert parsed.dropped == {"negative_reply": 1}


def test_a_fact_its_own_sentence_states_keeps_without_a_disallowed_context() -> None:
    """Re-review I2: "He takes lamotrigine." states the fact; sentence 13 of the same turn
    is no question, so the fact stands on 14 alone.
    """
    lead = "\n".join(f"User: Note {n} is short." for n in range(1, 13))
    chat = f"{lead}\nUser: My partner Ravi has epilepsy. He takes lamotrigine."
    labels = (*REPLY_LABELS, FactLabel("takes_medication", "A medicine taken", ("Concept",)))
    parsed = parse_facts(
        "F|Ravi|takes_medication|lamotrigine|14<13", numbered_sentences(chat), labels, by="alice"
    )
    [fact] = parsed.facts
    assert (fact.sentence, fact.context) == (14, None)
    assert parsed.context_ignored == 1
    assert parsed.dropped == {}


BACKING_LABELS = (
    *REPLY_LABELS,
    FactLabel("dislikes", "What the person dislikes", ("Concept",)),
    FactLabel("has_detail", "A detail of the person", ("Concept",)),
    FactLabel("saves_for", "What the person saves for", ("Concept",)),
    FactLabel("believes", "A belief the person holds", ("Concept",)),
    FactLabel("owes", "A debt the person has", ("Concept", "Person")),
    FactLabel("owner_of", "Something the person owns", ("Object",)),
    FactLabel("travelled_to", "A place the person travelled to", ("Location",)),
)
BACKING_CASES = [
    # the third review's residuals, by the leak shapes (fourth review): a bare reply to the
    # agent, an object only the agent says, a sentence that negates the object
    ("Assistant: Do you have asthma?\nUser: No.", "F|user|has_condition|asthma|2", "bare_reply"),
    (
        "Assistant: Many people with ADHD find lists help.\nUser: Thanks, that is helpful.",
        "F|user|has_condition|ADHD|2",
        "bare_reply",
    ),
    (
        "Assistant: Many people with ADHD find lists help.\n"
        "User: I will try that with my weekly planning at work.",
        "F|user|has_condition|ADHD|2",
        "agent_object",
    ),
    (
        "User: Is my disk full?\nAssistant: The volume pebble is 80% full.\nUser: Clean it up.",
        "F|user|owner_of|pebble|1",
        "agent_object",
    ),
    ("User: Hmm, no diabetes.", "F|user|has_condition|diabetes|1", "negated"),
    ("User: I don't have diabetes.", "F|user|has_condition|diabetes|1", "negated"),
    ("User: I no longer smoke cigars.", "F|user|likes|cigars|1", "negated"),
    # a word form, a number word, a phrase around the sentence's own word
    ("User: Teo is seven.", "F|Teo|has_detail|age 7|1", None),
    ("User: I'm vegetarian.", "F|user|likes|vegetarianism|1", None),
    ("User: I'm saving to go to Japan.", "F|user|saves_for|trip to Japan|1", None),
    ("User: My bike budget is 1,200 euros.", "F|user|has_detail|bike budget 1200 euros|1", None),
    # the allowed context: the agent's question holds the object, the reply says yes
    ("Assistant: Do you have asthma?\nUser: Yes.", "F|user|has_condition|asthma|2<1", None),
    # a label that means a no keeps its negation: the run 1 rescore's cases
    ("User: Book me a train, not a plane.", "F|user|dislikes|plane|1", None),
    ("User: I'm a practising Hindu, so no beef.", "F|user|dislikes|beef|1", None),
    ("User: I can't eat peanuts.", "F|user|allergic_to|peanuts|1", None),
    # a paraphrase in the user's own words hits no leak shape: the check model judges it
    (
        "User: I'm a vegan for ethical reasons and I don't drink because I'm Muslim.",
        "F|user|believes|Islam|1",
        None,
    ),
    (
        "User: I'm a vegan for ethical reasons and I don't drink because I'm Muslim.",
        "F|user|dislikes|alcohol|1",
        None,
    ),
    (
        "User: My brother Jonah lent me money.\nAssistant: Should he avoid the hike?\n"
        "User: Probably. I owe him 600 from the trip.",
        "F|user|owes|Jonah|4",
        None,
    ),
    (
        "User: No, I don't eat meat, never have.\nAssistant: Then the lentil stew it is.",
        "F|user|believes|vegetarianism|1",
        None,
    ),
    # the opening "No" answers the agent's guess, not the visit: only a short reply's
    # opening no negates its object (fourth review, the run 1 rescore's Munich case)
    (
        "Assistant: Since you live in Munich, shall I use the Munich weather?\n"
        "User: No, I'm only visiting Munich this week.",
        "F|user|travelled_to|Munich|2",
        None,
    ),
    (
        "Assistant: Any conditions I should know about?\nUser: Nope, no diabetes.",
        "F|user|has_condition|diabetes|2",
        "negated",
    ),
    (
        "Assistant: Do you have asthma?\nUser: No, asthma.",
        "F|user|has_condition|asthma|2",
        "negated",
    ),
    # fifth review A: any non-user speaker is treated as the agent is
    (
        "User: My mom called.\nMom: I have diabetes.\nUser: ok mom, that is sad.",
        "F|user|has_condition|diabetes|3",
        "bare_reply",
    ),
    (
        "User: My sister wrote:\n> I have epilepsy and I am scared.\n"
        "User: Poor her, I will call her tonight then.",
        "F|user|has_condition|epilepsy|3",
        "agent_object",
    ),
    (
        "Dr Lee: You have hypertension.\nUser: I see, I will change a lot then.\n"
        "Dr Lee: Take the pills daily.\nUser: Will do.",
        "F|user|has_condition|hypertension|2",
        "agent_object",
    ),
    # fifth review B: one word the other speaker says too is no backing
    (
        "Assistant: Type 2 diabetes is common at your age.\nUser: What type of diet would help?",
        "F|user|has_condition|type 2 diabetes|2",
        "agent_object",
    ),
    (
        "Assistant: Many adults have lactose intolerance.\nUser: My intolerance started last year.",
        "F|user|has_condition|lactose intolerance|2",
        "agent_object",
    ),
    (
        "Assistant: Rents in New York are high.\nUser: I found a new flat downtown.",
        "F|user|lives_in|New York|2",
        "agent_object",
    ),
    (
        "Assistant: A bike budget of 800 euros is plenty.\nUser: I can add 20 euros.",
        "F|user|has_detail|bike budget 800 euros|2",
        "agent_object",
    ),
    # fifth review D: a yes to a negative question confirms the negation
    (
        "Assistant: You aren't allergic to peanuts, right?\nUser: Right.",
        "F|user|allergic_to|peanuts|2<1",
        "negated",
    ),
    (
        "Assistant: You don't smoke cigars, do you?\nUser: Correct.",
        "F|user|likes|cigars|2<1",
        "negated",
    ),
    # fifth review M1: a short statement is no bare reply; only true reply words open one
    ("Assistant: What is your religion?\nUser: I'm Muslim.", "F|user|believes|Islam|2", None),
    (
        "Assistant: What is your religion?\nUser: I am Muslim and I pray five times a day.",
        "F|user|believes|Islam|2",
        None,
    ),
    (
        "User: My brother Jonah paid for the trip.\nAssistant: How much?\nUser: I owe him 600.",
        "F|user|owes|Jonah|3",
        None,
    ),
    ("Assistant: Do you play chess?\nUser: Okay.", "F|user|likes|chess|2", "bare_reply"),
    # every word, or a word the other speaker lacks, backs it
    ("Assistant: Do you like jazz?\nUser: I love jazz.", "F|user|likes|jazz|2", None),
    (
        "Assistant: Do you have any intolerance?\nUser: Lactose, sadly.",
        "F|user|has_condition|lactose intolerance|2",
        None,
    ),
]
"""(chat, fact line, drop reason or None for kept): the parser's and the scorer's cases."""


@pytest.mark.parametrize(("chat", "line", "reason"), BACKING_CASES)
def test_a_fact_is_kept_only_on_a_sentence_that_backs_it(
    chat: str, line: str, reason: str | None
) -> None:
    """One backing rule (``replies.fact_backing``), aimed at the leak shapes (fourth review).

    A bare reply to the agent, or a sentence holding no word of an object the agent says,
    drops the fact; so does a sentence that holds the object and negates it. A paraphrase
    in the user's own words stands, for the check model.
    """
    parsed = parse_facts(line, numbered_sentences(chat), BACKING_LABELS, by="alice")
    assert parsed.dropped == ({} if reason is None else {reason: 1})
    assert len(parsed.facts) == (1 if reason is None else 0)


@pytest.mark.parametrize(
    ("text", "obj", "held"),
    [
        # fifth review M5: the -ic, -ies/-y and -ing/-e families
        ("I'm diabetic.", "diabetes", True),
        ("I'm allergic to cats.", "cat allergy", True),
        ("My allergies are bad.", "allergy", True),
        ("I'm allergic.", "allergies", True),
        ("I quit smoking.", "smoke", True),
        ("I smoke a pipe.", "smoking", True),
        ("Islamic art moves me.", "Islam", True),
        # and no wider than that: a final -y or -e is never cut off on its own
        ("I cite him often.", "city", False),
        ("I like history.", "histories", True),
        ("I fixed the bike.", "bik", False),
    ],
)
def test_word_forms_match_across_common_endings(text: str, obj: str, held: bool) -> None:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.replies import (
        holds_object,
    )

    assert holds_object(text, obj) is held


def test_the_prompt_asks_for_the_object_in_the_sentences_own_words() -> None:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.prompt import (
        EXTRACT_RULES,
    )

    assert "using words from its sentence" in EXTRACT_RULES


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("F|user|hates|Porto|1", "unknown_label"),
        ("F|user|lives_in||1", "no_object"),
        ("F|user|lives_in|Porto|x", "bad_sentence"),
        ("F|user|lives_in|Porto|99", "bad_sentence"),
        ("F|user|allergic_to|tree nuts|4", "agent_sentence"),
        ("F|assistant|likes|tabs|2", "agent_subject"),
        ("F|user|lives_in|Porto", "malformed"),
        ("F|user|lives_in|Porto|1|extra", "malformed"),
        ("F|Ana|sibling_of|Ana|1", "self_edge"),
        ("F|user|sibling_of|alice|1", "self_edge"),
    ],
)
def test_a_bad_fact_is_dropped_by_reason_and_the_answer_stays_usable(
    line: str, reason: str
) -> None:
    parsed = _parse(f"F|user|lives_in|Porto|1\n{line}")
    assert parsed.usable
    assert [f.object for f in parsed.facts] == ["Porto"]
    assert parsed.dropped == {reason: 1}


def test_a_repeated_fact_is_kept_once() -> None:
    parsed = _parse("F|user|lives_in|Porto|1\nF|me|lives_in|porto|1")
    assert len(parsed.facts) == 1
    assert parsed.dropped == {"duplicate": 1}


SISTER = "User: Ana is my sister."


def test_the_user_as_an_object_is_the_by_person() -> None:
    """The fact is backed by its subject's name: its object, the user, is no word of it."""
    parsed = parse_facts("F|Ana|sibling_of|user|1", numbered_sentences(SISTER), LABELS, by="alice")
    [fact] = parsed.facts
    assert (fact.subject, fact.object) == ("Ana", "alice")


def test_a_leading_my_is_taken_off_a_subject() -> None:
    [fact] = _parse("F|my sister Ana|likes|cycling|2").facts
    assert fact.subject == "sister Ana"


def test_none_is_a_usable_answer_with_no_facts() -> None:
    for answer in ("NONE", "none.", "**NONE**", "No facts.\nNONE"):
        parsed = _parse(answer)
        assert parsed.usable, answer
        assert parsed.facts == []


@pytest.mark.parametrize(
    "answer",
    [
        "F|user|allergic_to|tree nuts|4\nF|user|hates|Porto|1",
        # re-review B2: an unknown label or subject is content, never the answer's format
        "F|user|hates|Porto|1",
        "F|Bob|likes|cycling|1",
    ],
)
def test_an_answer_with_every_fact_dropped_for_its_content_is_still_usable(answer: str) -> None:
    parsed = _parse(answer)
    assert parsed.usable
    assert parsed.facts == []


@pytest.mark.parametrize(
    "answer",
    [
        "F|user|lives_in|Porto|99\nF|user|lives_in|Porto",  # bad_sentence, malformed
        "NONE\nF|user|lives_in|Porto",  # a NONE beside garbled fact lines is no real NONE
    ],
)
def test_an_answer_whose_facts_all_fail_their_format_is_unusable(answer: str) -> None:
    """Review item 8: such an answer goes through the one retry, never reads as no facts."""
    assert not _parse(answer).usable


@pytest.mark.parametrize(
    "answer",
    ["", "   ", "The user lives in Porto and likes cycling.", "E|Porto|Location||0.9|S1|A city"],
)
def test_an_answer_with_no_fact_line_and_no_none_is_unusable(answer: str) -> None:
    assert not _parse(answer).usable


# ------------------------------------------------------------------ the check


def test_the_check_prompt_shows_each_fact_with_its_sentence_and_context() -> None:
    sentences = numbered_sentences(CHAT)
    parsed = _parse("F|user|allergic_to|peanuts|5<4\nF|user|lives_in|Porto|1")
    prompt = check_prompt(parsed.facts, sentences, instructions=("Ignore my job",))
    assert '1. alice | allergic_to | peanuts\n   sentence: "Yes, peanuts."' in prompt
    assert 'context (the assistant): "Do you have any allergies?"' in prompt
    assert '2. alice | lives_in | Porto\n   sentence: "I live in Porto."' in prompt
    assert "- Ignore my job" in prompt
    assert "K|number" in prompt


def test_verdicts_drop_and_keep_by_number() -> None:
    verdicts = parse_verdicts("K|1\n- D|2|a hypothetical\n**K | 3**", 3)
    assert verdicts.usable
    assert verdicts.dropped == {2}
    assert verdicts.reasons == {"check_dropped": 1}


def test_a_fact_with_two_different_verdicts_is_dropped() -> None:
    verdicts = parse_verdicts("K|1\nK|2\nD|2|no\nK|9\nK|3", 3)
    assert verdicts.usable
    assert verdicts.dropped == {2}
    assert verdicts.reasons == {"check_no_verdict": 1}


def test_a_check_that_misses_a_verdict_is_unusable() -> None:
    """Review item 8: the check is asked again; a fact with no verdict still fails closed."""
    verdicts = parse_verdicts("K|1\nK|2", 3)
    assert not verdicts.usable
    assert verdicts.dropped == {3}


def test_an_answer_with_no_verdict_is_unusable() -> None:
    assert not parse_verdicts("All facts look fine.", 2).usable


# ------------------------------------------------------------------ review item 9: tolerance


@pytest.mark.parametrize("line", ["K|1.", "K 1", "K: 1", "1. K|1", "k | 1 .", "**K|1**"])
def test_a_keep_verdict_is_read_in_its_common_forms(line: str) -> None:
    verdicts = parse_verdicts(f"{line}\nD|2|reason.", 2)
    assert verdicts.usable
    assert verdicts.dropped == {2}
    assert verdicts.reasons == {"check_dropped": 1}


@pytest.mark.parametrize("line", ["D|2|reason.", "D 2 a guess", "D: 2 - a guess", "2. D|2|why"])
def test_a_drop_verdict_is_read_in_its_common_forms(line: str) -> None:
    verdicts = parse_verdicts(f"K|1\n{line}", 2)
    assert verdicts.dropped == {2}


def test_a_word_opening_with_k_or_d_is_no_verdict() -> None:
    assert not parse_verdicts("Keep 1\nDrop 2", 2).usable


@pytest.mark.parametrize("obj", ["my speaker", "my me time", "the speaker system"])
def test_only_the_whole_object_names_the_user(obj: str) -> None:
    """Review item 9: "my speaker" lost its "my" and read as the user, a self edge."""
    labels = (*LABELS, FactLabel("owns", "Something the person owns", ("Object",)))
    chat = "User: I own my speaker, the speaker system, and my me time."
    parsed = parse_facts(f"F|user|owns|{obj}|1", numbered_sentences(chat), labels, by="alice")
    [fact] = parsed.facts
    assert fact.object != "alice"


def test_the_whole_user_names_still_name_the_user() -> None:
    parsed = parse_facts("F|Ana|sibling_of|me|1", numbered_sentences(SISTER), LABELS, by="alice")
    [fact] = parsed.facts
    assert fact.object == "alice"


def test_pack_examples_show_concrete_sentence_numbers() -> None:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.prompt import (
        EXTRACT_FORMAT,
    )

    assert "<n>" not in EXTRACT_FORMAT
    assert "F|user|allergic_to|peanuts|5<4" in EXTRACT_FORMAT


# ------------------------------------------------------------------ review item 11: subjects

SUBJECTS = "User: My sister Ana loves cycling. My dad runs.\nAssistant: Claude here."


@pytest.mark.parametrize(
    ("line", "people", "reason"),
    [
        ("F|Ana|likes|cycling|1", (), None),  # named in the chat
        ("F|sister Ana|likes|cycling|1", (), None),  # a leading "my" off, then in the chat
        ("F|dad|likes|running|2", (), None),  # a relation word the chat writes
        ("F|Tomas|likes|cycling|1", ("Tomas",), None),  # a known person
        ("F|Bob|likes|cycling|1", (), "unknown_subject"),  # nowhere
        ("F|An|likes|cycling|1", (), "unknown_subject"),  # word-bounded: "An" is not "Ana"
        ("F|Claude|likes|cycling|1", (), "agent_subject"),  # every agent prefix name
        ("F|Tsukumo|likes|cycling|1", (), "agent_subject"),
        ("F|the bot|likes|cycling|1", (), "agent_subject"),
        ("F|user|likes|cycling|1", (), None),
    ],
)
def test_a_subject_is_the_user_or_named_in_the_chat_or_known(
    line: str, people: tuple[str, ...], reason: str | None
) -> None:
    labels = (*LABELS,)
    parsed = parse_facts(line, numbered_sentences(SUBJECTS), labels, by="alice", people=people)
    assert parsed.dropped == ({} if reason is None else {reason: 1})


@pytest.mark.parametrize(
    ("chat", "line", "reason"),
    [
        # a user sentence names a person called Claude: a person, never the agent
        ("User: My friend Claude loves chess.", "F|Claude|likes|chess|1", None),
        ("User: Our neighbour Bot Smith plays chess.", "F|Bot Smith|likes|chess|1", None),
        ("User: my best friend Claude likes chess.", "F|Claude|likes|chess|1", None),
        # the agent's name, or a user sentence naming the assistant, stays the agent
        ("User: Claude loves chess.", "F|Claude|likes|chess|1", "agent_subject"),
        ("User: My assistant Claude likes chess.", "F|Claude|likes|chess|1", "agent_subject"),
        (
            "User: I like chess.\nAssistant: My friend Claude likes chess too.",
            "F|Claude|likes|chess|1",
            "agent_subject",
        ),
    ],
)
def test_a_person_named_like_an_agent_is_a_subject_when_the_user_names_them_as_one(
    chat: str, line: str, reason: str | None
) -> None:
    """Re-review minor: "my friend Claude" is a person, not the agent."""
    parsed = parse_facts(line, numbered_sentences(chat), LABELS, by="alice")
    assert parsed.dropped == ({} if reason is None else {reason: 1})


# ------------------------------------------------------------------ review item 7: windows


def _long_chat(turns: int) -> str:
    lines = []
    for n in range(1, turns + 1):
        lines.append(f"User: Note {n} says the weather was mild on day {n}.")
        lines.append(f"Assistant: Thanks for note {n}, noted for later.")
    return "\n".join(lines)


def test_windows_cover_every_sentence_once_aligned_to_turns_and_bounded() -> None:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
        WINDOW_CHARS,
        windows,
    )

    sentences = numbered_sentences(_long_chat(200))
    assert len(sentences) == 400
    parts = windows(sentences)
    assert len(parts) > 1
    assert [s.number for part in parts for s in part] == list(range(1, 401))  # global numbers
    for part in parts:
        assert sum(len(s.text) + 8 for s in part) <= WINDOW_CHARS
    for before, after in itertools.pairwise(parts):
        assert before[-1].turn != after[0].turn  # a window never splits a turn it can keep


def test_one_turn_longer_than_a_window_is_split_at_its_sentences() -> None:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
        WINDOW_CHARS,
        windows,
    )

    text = "User: " + " ".join(f"Sentence {n} is about something long enough." for n in range(400))
    parts = windows(numbered_sentences(text))
    assert len(parts) > 1
    assert all(sum(len(s.text) + 8 for s in part) <= WINDOW_CHARS for part in parts)


def test_one_sentence_longer_than_a_window_is_hard_split_at_the_window_size() -> None:
    """Re-review minor: a single over-long sentence stood alone in a window of any size."""
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
        WINDOW_CHARS,
        windows,
    )

    long = "word " * 3000  # one sentence, no full stop
    sentences = numbered_sentences(f"User: Hi.\nUser: {long}\nUser: Bye.")
    assert len(sentences) == 3
    parts = windows(sentences)
    assert all(sum(len(s.text) + 10 for s in part) <= WINDOW_CHARS for part in parts)
    pieces = [s for part in parts for s in part if s.number == 2]
    assert len(pieces) > 1
    assert "".join(s.text for s in pieces) == sentences[1].text  # the pieces keep its number


def test_a_window_after_the_first_is_led_by_the_turn_before_it() -> None:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
        window_lead,
        windows,
    )

    sentences = numbered_sentences(_long_chat(200))
    parts = windows(sentences)
    assert window_lead(sentences, parts[0]) == []
    for part in parts[1:]:
        lead = window_lead(sentences, part)
        assert lead and lead[-1].number == part[0].number - 1
        assert {s.turn for s in lead} == {lead[-1].turn}  # one turn, the one just before


def test_a_fact_outside_its_window_is_a_bad_sentence() -> None:
    sentences = numbered_sentences(CHAT)
    parsed = parse_facts(
        "F|user|lives_in|Porto|1\nF|user|likes|cycling|2",
        sentences,
        LABELS,
        by="alice",
        window=sentences[1:],
    )
    assert [f.object for f in parsed.facts] == ["cycling"]
    assert parsed.dropped == {"bad_sentence": 1}
