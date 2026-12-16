# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A memory with packs is extracted by the fact extractor, through the real engine and commit.

The scripted model answers fact lines; the graph gets one edge per fact with its pack label,
cited on its one sentence (and its context sentence after it), from a Person to its object.
Nodes carry no definition. What the link did is kept on the memory's row.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaoscypher_core.mcp.memory_link import LinkOutcome, link_memory
from chaoscypher_core.services.sources.engine.extraction.memory_facts import (
    fact_pipeline_version,
)
from tests.unit.mcp.memory_facts_world import (
    PACK_NAME,
    FactLLM,
    citations,
    cleanup,
    facts,
    facts_world,
    is_check,
    is_extraction,
    memory_ids,
    source_row,
)
from tests.unit.mcp.memory_world import call, store_pending


CHAT = (
    "User: I live in Porto. I love cycling.\n"
    "Assistant (not the user): Do you have any allergies?\n"
    "User: Yes, peanuts.\n"
    "Assistant (not the user): I prefer tabs myself."
)
CHAT_FACTS = (
    "Here you go:\n"
    "F|user|lives_in|Porto|1\n"
    "F|user|likes|cycling|2\n"
    "F|user|allergic_to|peanuts|4<3\n"
    "F|user|likes|tabs|5"
)


@pytest.fixture(autouse=True)
def _registry() -> Generator[None]:
    yield
    cleanup()


def _world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, llm: FactLLM, **kw: bool
) -> SimpleNamespace:
    return facts_world(tmp_path, monkeypatch, llm, **kw)


async def _remember(world: SimpleNamespace, text: str, valid_from: str = "2026-12-01") -> str:
    return await call(
        world.server, "remember", {"text": text, "by": "alice", "valid_from": valid_from}
    )


async def test_a_chat_becomes_cited_pack_label_edges_from_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(extract={"I live in Porto.": CHAT_FACTS})
    world = _world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, CHAT)
        assert facts(world) == [
            ("alice", "allergic_to", "peanuts", True),
            ("alice", "likes", "cycling", True),
            ("alice", "lives_in", "Porto", True),
        ]
        assert citations(world, "lives_in") == ["I live in Porto."]
        assert citations(world, "likes") == ["I love cycling."]
        # the short answer keeps its question after it, as context
        assert citations(world, "allergic_to") == ["Yes, peanuts.", "Do you have any allergies?"]
        nodes = {n.label: n for n in world.graph.list_nodes(limit=100, include_embedding=False)}
        assert nodes["alice"].entity_type == "Person"
        assert nodes["Porto"].entity_type == "Location"
        assert nodes["peanuts"].entity_type == "Concept"
        # a node never carries a fact: only the commit's fixed definition, no extracted property
        for node in nodes.values():
            props = node.properties or {}
            assert props.get("definition") in (None, "", f"Entity: {node.label}"), node.label
            assert not {"description", "health_condition", "location"} & set(props), node.label
    finally:
        world.engine.close()


async def test_the_prompt_is_the_fact_prompt_with_the_packs_and_the_floors_people_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(extract={"I live in Porto.": CHAT_FACTS})
    world = _world(tmp_path, monkeypatch, llm)
    try:
        await call(
            world.server,
            "remember",
            {"text": CHAT, "by": "alice", "instructions": ["Ignore my job"]},
        )
        [extraction, check] = llm.prompts
        assert is_extraction(extraction)
        assert is_check(check)
        assert "[1 U] I live in Porto." in extraction
        assert "[3 A] Do you have any allergies?" in extraction
        assert "- lives_in: The person lives in the place now" in extraction
        assert "- sibling_of:" in extraction  # the floor's people labels
        assert "- employee_of:" in extraction
        assert "interacts_with" not in extraction  # never the floor's catch-alls
        assert "associated_with" not in extraction
        assert "F|user|likes|cycling|1  (pack example note)" in extraction
        assert "<n>" not in extraction  # review item 9: concrete numbers only
        assert "- Ignore my job" in extraction
        assert "- Ignore my job" in check
        assert "E|" not in extraction
    finally:
        world.engine.close()


async def test_the_counts_land_on_the_memorys_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(
        extract={"I live in Porto.": CHAT_FACTS},
        check={"peanuts": "K|1\nK|2\nD|3|said in passing"},
    )
    world = _world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, CHAT)
        [source_id] = memory_ids(world)
        assert source_row(world, source_id).memory_fact_counts == {
            "proposed": 4,
            "kept": 2,
            "dropped": {"agent_sentence": 1, "check_dropped": 1},
            "retries": 0,
            "checked": 3,
            "context_ignored": 0,
            "failed_windows": 0,
            "failures": [],
        }
        assert ("alice", "allergic_to", "peanuts", True) not in facts(world)
    finally:
        world.engine.close()


async def test_the_check_is_skipped_when_check_facts_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(extract={"I live in Porto.": CHAT_FACTS})
    world = _world(tmp_path, monkeypatch, llm, check_facts=False)
    try:
        await _remember(world, CHAT)
        assert len(llm.prompts) == 1
        assert len(facts(world)) == 3
        [source_id] = memory_ids(world)
        assert source_row(world, source_id).memory_fact_counts["checked"] == 0
    finally:
        world.engine.close()


async def test_none_makes_one_call_and_links_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(extract={"weather": "NONE"})
    world = _world(tmp_path, monkeypatch, llm)
    try:
        source_id = await store_pending(world.engine, "User: The weather was grey.")
        _with_packs(world, source_id)
        assert await link_memory(world.engine, source_id) is LinkOutcome.LINKED_EMPTY
        assert len(llm.prompts) == 1
        assert facts(world) == []
    finally:
        world.engine.close()


def _with_packs(world: SimpleNamespace, source_id: str) -> None:
    """A pending memory stored under the test pack, as ``remember`` writes it."""
    world.storage.update_source(source_id, {"forced_packs": [PACK_NAME]})


async def test_an_unusable_answer_is_asked_again_off_the_cache_then_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chaoscypher_core.cache.chat import CachedChatProvider
    from chaoscypher_core.cache.sqlite_store import SqliteCacheStore, read_entries
    from chaoscypher_core.cache.store import decode_value
    from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
        AIEntityExtractor,
    )

    llm = FactLLM(extract={"I live in Porto.": ["Sure! The user lives in Porto.", CHAT_FACTS]})
    world = _world(tmp_path, monkeypatch, llm)
    # the real completion cache around the scripted model (review nit: assert, not assume)
    cached = CachedChatProvider(llm, SqliteCacheStore(tmp_path / "c.db", max_bytes=10**7))
    monkeypatch.setattr(AIEntityExtractor, "_get_llm_provider", lambda self: cached)
    try:
        await _remember(world, CHAT)
        first, retry = llm.calls[0], llm.calls[1]
        assert first.temperature == 0.0
        # the temperature rung: sampled, so the completion cache never pins it
        assert retry.temperature is not None and retry.temperature > 0
        assert retry.seed != first.seed
        stored = [str(decode_value(e.value)) for _, _, e in read_entries(tmp_path / "c.db")]
        assert not any("F|user|lives_in|Porto|1" in s for s in stored)  # the retry's answer
        assert ("alice", "lives_in", "Porto", True) in facts(world)
        [source_id] = memory_ids(world)
        assert source_row(world, source_id).memory_fact_counts["retries"] == 1
    finally:
        world.engine.close()


async def test_two_unusable_answers_fail_the_link_and_store_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(extract={"I live in Porto.": "The user lives in Porto."})
    world = _world(tmp_path, monkeypatch, llm)
    try:
        source_id = await store_pending(world.engine, CHAT)
        _with_packs(world, source_id)
        assert await link_memory(world.engine, source_id) is LinkOutcome.FAILED
        assert len(llm.prompts) == 2
        assert facts(world) == []
        row = source_row(world, source_id)
        assert row.error_stage == "extraction"
        assert row.recovery_attempts == 1
        # a failed link keeps its fact counts too: the retry it took (review nit)
        assert row.memory_fact_counts is not None
        assert (row.memory_fact_counts["retries"], row.memory_fact_counts["kept"]) == (1, 0)
        # and why it failed (re-review B2)
        assert row.memory_fact_counts["failures"] == ["extraction: no readable answer"]
        # the next link asks its retry with a seed further on
        assert await link_memory(world.engine, source_id) is LinkOutcome.FAILED
        assert llm.calls[3].seed != llm.calls[1].seed
    finally:
        world.engine.close()


async def test_a_cut_off_answer_is_unusable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(extract={"I live in Porto.": [("F|user|lives_in|Porto|1", "length"), "NONE"]})
    world = _world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, CHAT)
        assert len(llm.prompts) == 2
        assert facts(world) == []
    finally:
        world.engine.close()


async def test_a_check_with_no_verdict_after_its_retry_drops_every_fact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review B2: privacy fails closed by dropping the facts, never the whole link."""
    llm = FactLLM(extract={"I live in Porto.": CHAT_FACTS}, check={"Porto": "Looks right."})
    world = _world(tmp_path, monkeypatch, llm)
    try:
        source_id = await store_pending(world.engine, CHAT)
        _with_packs(world, source_id)
        assert await link_memory(world.engine, source_id) is not LinkOutcome.FAILED
        assert facts(world) == []
        counts = source_row(world, source_id).memory_fact_counts
        assert counts["dropped"]["check_no_verdict"] == counts["checked"] == 3
    finally:
        world.engine.close()


async def test_the_user_and_a_named_person_are_one_node_across_chats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(
        extract={
            "My sister Ana loves chess.": "F|user|sibling_of|Ana|1\nF|Ana|likes|chess|1",
            "Ana lives in Braga.": "F|Ana|lives_in|Braga|1\nF|user|likes|tea|2",
        }
    )
    world = _world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, "User: My sister Ana loves chess.")
        await _remember(world, "User: Ana lives in Braga. I like tea.", "2026-12-02")
        labels = [n.label for n in world.graph.list_nodes(limit=100, include_embedding=False)]
        assert labels.count("alice") == 1
        assert labels.count("Ana") == 1
        # the second chat's prompt names the person the graph already holds
        assert "PEOPLE ALREADY KNOWN" in llm.prompts[-2]
        assert "Ana" in llm.prompts[-2].split("PEOPLE ALREADY KNOWN", 1)[1].split("\n\n")[0]
    finally:
        world.engine.close()


@pytest.mark.parametrize(
    ("text", "line", "name"),
    [
        ("My shoe size is 43.", "F|user|has_detail|shoe size 43|1", "shoe size 43"),
        (
            "I am vegetarian for ethical reasons.",
            "F|user|believes|vegetarianism|1",
            "vegetarianism",
        ),
        (
            "I drive an old blue hatchback.",
            "F|user|likes|old blue hatchback|1",
            "old blue hatchback",
        ),
        ("I love tea.", "F|user|likes|tea|1", "tea"),
    ],
)
async def test_a_literal_reaches_the_graph_through_the_real_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, line: str, name: str
) -> None:
    llm = FactLLM(extract={text: line})
    world = _world(tmp_path, monkeypatch, llm)
    try:
        await _remember(world, f"User: {text}")
        assert [f[2] for f in facts(world)] == [name]
    finally:
        world.engine.close()


async def test_a_memory_without_packs_never_reaches_the_fact_extractor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = FactLLM(extract={"I live in Porto.": CHAT_FACTS})
    world = _world(tmp_path, monkeypatch, llm)
    try:
        source_id = await store_pending(world.engine, CHAT)  # stored with no packs
        # the document extractor ran, and the scripted fact model is no document model: its
        # one group fails (ExtractionIncomplete), so the link fails at extraction
        assert await link_memory(world.engine, source_id) is LinkOutcome.FAILED
        assert source_row(world, source_id).error_stage == "extraction"
        assert llm.prompts  # the document path asked the model
        assert not any(is_extraction(p) or is_check(p) for p in llm.prompts)
        assert source_row(world, source_id).memory_fact_counts is None
    finally:
        world.engine.close()


def test_the_pipeline_version_is_derived_from_the_code() -> None:
    version = fact_pipeline_version()
    assert len(version) == 12
    assert version == fact_pipeline_version()
