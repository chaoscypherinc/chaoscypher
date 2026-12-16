# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Speaker parsing fails closed: a line is the user's only when nothing says otherwise.

Review of the fact extractor (2026-12-14): a prefix written ``**user** :``, behind a byte-order
mark, or as ``Claude:`` was read as the user continuing; a chat flattened onto one line had all
its agent words in the user's turn; an unknown speaker's line was the user's.
"""

from __future__ import annotations

import pytest

from chaoscypher_core.services.sources.engine.extraction.memory_facts.labels import FactLabel
from chaoscypher_core.services.sources.engine.extraction.memory_facts.parse import parse_facts
from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
    inline_parts,
    numbered_sentences,
    speaker_lines,
)


@pytest.mark.parametrize(
    "line",
    [
        chr(0xFEFF) + "Assistant: You live in Leeds.",
        "assistant: You live in Leeds.",
        "ASSISTANT : You live in Leeds.",
        "**Assistant:** You live in Leeds.",
        "**Assistant**: You live in Leeds.",
        "_Assistant_: You live in Leeds.",
        "Assistant (Not The User): You live in Leeds.",
        "Assistant(not the user) : You live in Leeds.",
        "AI: You live in Leeds.",
        "Claude: You live in Leeds.",
        "Tsukumo: You live in Leeds.",
        "Agent: You live in Leeds.",
        "bot: You live in Leeds.",
        "Cla" + chr(0x200B) + "ude: You live in Leeds.",
    ],
)
def test_every_agent_prefix_form_is_the_agent(line: str) -> None:
    assert speaker_lines(f"User: Hi.\n{line}") == [
        ("user", "Hi."),
        ("agent", "You live in Leeds."),
    ]


@pytest.mark.parametrize(
    "line", ["user: I live in Porto.", "**User**: I live in Porto.", " USER :I live in Porto."]
)
def test_every_user_prefix_form_is_the_user(line: str) -> None:
    assert speaker_lines(f"Assistant: Hi.\n{line}")[-1] == ("user", "I live in Porto.")


def test_a_flattened_chat_is_split_at_its_inline_prefixes() -> None:
    flat = "User: Hi there. Assistant: You live in Leeds, I think. User: I live in Porto."
    assert speaker_lines(flat) == [
        ("user", "Hi there."),
        ("agent", "You live in Leeds, I think."),
        ("user", "I live in Porto."),
    ]
    assert inline_parts("Hi. Assistant (not the user): Hello.") == [
        (None, "Hi."),
        ("agent", "Hello."),
    ]


def test_an_unknown_speaker_in_a_chat_is_unknown_and_never_backs_a_fact() -> None:
    """A transcript speaker starts two lines or more (re-review minor)."""
    chat = "User: Hi.\nMom: I live in Lisbon.\nand I love jazz.\nUser: ok\nMom: Bye."
    assert speaker_lines(chat) == [
        ("user", "Hi."),
        ("unknown", "I live in Lisbon."),
        ("unknown", "and I love jazz."),
        ("user", "ok"),
        ("unknown", "Bye."),
    ]
    sentences = numbered_sentences(chat)
    labels = [FactLabel("lives_in", "", ())]
    parsed = parse_facts("F|user|lives_in|Lisbon|2", sentences, labels, by="alice")
    assert parsed.facts == [] and parsed.dropped == {"unknown_sentence": 1}


def test_a_one_off_name_colon_line_continues_the_speaker() -> None:
    """Re-review minor: "Shoe size: 43" or "PS: ..." in a user turn is the user's own line."""
    chat = "User: Some details.\nShoe size: 43\nPS: I like tea.\nAssistant: Noted."
    assert speaker_lines(chat) == [
        ("user", "Some details."),
        ("user", "Shoe size: 43"),
        ("user", "PS: I like tea."),
        ("agent", "Noted."),
    ]


@pytest.mark.parametrize(
    "name",
    ["ChatGPT", "GPT", "Gemini", "Copilot", "Bard", "Llama", "Mistral", "System", "Model", "Bing"],
)
def test_other_assistants_names_are_the_agent(name: str) -> None:
    """Third review L2: an unlisted agent name was read as the user continuing."""
    assert speaker_lines(f"User: Hi.\n{name}: You have epilepsy.") == [
        ("user", "Hi."),
        ("agent", "You have epilepsy."),
    ]


@pytest.mark.parametrize(
    ("line", "speaker", "text"),
    [
        ("Mom: I have diabetes.", "unknown", "I have diabetes."),  # a sentence: someone speaks
        ("Shoe size: 43", "user", "Shoe size: 43"),  # a field: the user's line
        ("PS: I moved to Berlin.", "user", "PS: I moved to Berlin."),  # a continuation word
        ("Note: I moved to Berlin.", "user", "Note: I moved to Berlin."),
        ("Update: I moved to Berlin.", "user", "Update: I moved to Berlin."),
    ],
)
def test_a_one_off_name_line_that_speaks_a_sentence_is_someone_elses(
    line: str, speaker: str, text: str
) -> None:
    """Third review L2: a one-off ``Name:`` before a whole sentence is a speaker, for that
    line only; PS, NB, Note, Edit and Update always continue the speaker.
    """
    chat = f"User: Some news.\n{line}\nmore from me.\nAssistant: Noted."
    lines = speaker_lines(chat)
    assert lines[1] == (speaker, text)
    assert lines[2] == ("user", "more from me.")  # the line after is the user's again
    assert lines[3] == ("agent", "Noted.")


@pytest.mark.parametrize("name", ["Human", "Me", "human", "**Me**"])
def test_human_and_me_are_the_user(name: str) -> None:
    chat = f"{name}: I live in Porto.\nAI: Nice city.\n{name}: I like tea."
    assert speaker_lines(chat) == [
        ("user", "I live in Porto."),
        ("agent", "Nice city."),
        ("user", "I like tea."),
    ]


def test_a_human_ai_transcript_reads_like_a_user_assistant_one() -> None:
    chat = "Human: Hi.\nAI: Any allergies?\nHuman: Yes, peanuts.\nNote: carry a pen.\nAI: Noted."
    assert [(s.speaker, s.turn) for s in numbered_sentences(chat)] == [
        ("user", 1), ("agent", 2), ("user", 3), ("user", 3), ("agent", 4)
    ]  # fmt: skip


@pytest.mark.parametrize(
    "chat",
    [
        "User: Hi.\nUser: I like tea. Assistant: You love jazz.\nUser: ok",
        "User: Hi.\nI like tea. Assistant: You love jazz.\nUser: ok",  # a continued user line
        "User: Hi.\nUser: I like tea. **ChatGPT:** You love jazz.\nUser: ok",
    ],
)
def test_a_users_line_in_a_multi_line_chat_is_split_at_an_inline_agent_prefix(chat: str) -> None:
    """Third review L3: the agent's words joined onto a user's line rode as the user's."""
    lines = speaker_lines(chat)
    assert ("user", "I like tea.") in lines
    assert ("agent", "You love jazz.") in lines
    assert lines[-1] == ("user", "ok")


def test_a_users_inline_user_prefix_is_no_split_in_a_multi_line_chat() -> None:
    chat = "User: Hi.\nUser: I said User: hello to him.\nAssistant: Ok."
    assert speaker_lines(chat)[1] == ("user", "I said User: hello to him.")


def test_an_inline_prefix_inside_a_multi_line_chat_stays_with_its_line() -> None:
    """Re-review minor: only a chat flattened onto one line is split at inline prefixes; in
    a multi-line chat an agent's "User: ..." (a sample dialogue) stays the agent's.
    """
    chat = "User: How do I write a chat?\nAssistant: Like this. User: I love jazz.\nUser: Thanks."
    assert speaker_lines(chat) == [
        ("user", "How do I write a chat?"),
        ("agent", "Like this. User: I love jazz."),
        ("user", "Thanks."),
    ]


def test_text_with_no_prefix_at_all_stays_the_users_even_with_a_colon() -> None:
    assert speaker_lines("Note: I live in Porto.\nI like tea.") == [
        ("user", "Note: I live in Porto."),
        ("user", "I like tea."),
    ]


def test_turns_are_counted_at_each_prefix() -> None:
    chat = "User: I live in Porto. I cycle.\nmore.\nAssistant: Allergies?\nUser: Yes, peanuts."
    assert [(s.number, s.turn) for s in numbered_sentences(chat)] == [
        (1, 1), (2, 1), (3, 1), (4, 2), (5, 3)
    ]  # fmt: skip


def test_a_memory_read_back_from_its_chunks_keeps_its_line_breaks() -> None:
    """``memory_link._stored_text`` joined chunks with spaces: a turn ran into the next."""
    from types import SimpleNamespace

    from chaoscypher_core.mcp.memory_link import _stored_text

    chunks = [{"content": "User: Hi."}, {"content": "Assistant: You live in Leeds."}]
    storage = SimpleNamespace(get_chunks_by_source=lambda _id, page_size: (chunks, 2))
    engine = SimpleNamespace(storage_adapter=storage)
    text = _stored_text(engine, "s1", None)  # type: ignore[arg-type]
    assert text == "User: Hi.\nAssistant: You live in Leeds."
