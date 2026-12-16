# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""answered_questions: the agent questions a short user reply answers, the extractor's own rule."""

from __future__ import annotations

from chaoscypher_core.services.sources.engine.extraction.memory_facts.replies import (
    SHORT_REPLY_WORDS,
    answered_questions,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
    numbered_sentences,
)


CHAT = (
    "User: My cousin is getting married.\n"
    "Assistant (not the user): How lovely! Who is he marrying?\n"
    "User: Mathilde.\n"
    "Assistant (not the user): Lovely. Where will it be? I'll remind you Thursday.\n"
    "User: We have not decided where it will be held yet, it depends a great deal on the "
    "budget and on whether her family can travel.\n"
)


def test_a_question_before_a_short_reply_is_answered() -> None:
    sentences = numbered_sentences(CHAT)
    texts = {s.number: s.text for s in sentences}
    kept = {texts[n] for n in answered_questions(sentences)}
    assert kept == {"Who is he marrying?"}


def test_a_long_reply_answers_no_question_and_a_user_line_is_never_one() -> None:
    sentences = numbered_sentences(CHAT)
    last = sentences[-1]
    assert last.speaker == "user" and len(last.text.split()) > SHORT_REPLY_WORDS
    assert all(sentences[n - 1].speaker == "agent" for n in answered_questions(sentences))
    assert "Where will it be?" not in {sentences[n - 1].text for n in answered_questions(sentences)}


def test_no_agent_no_answered_question() -> None:
    assert answered_questions(numbered_sentences("Pierre moved to Lyon.")) == set()
