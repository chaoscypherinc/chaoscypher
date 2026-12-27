# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``facts``: one subject's facts as history, with dates, sentences and forget handles.

Spec 2026-12-15 § 12.2 and § 12.6. The facts a memory states, open and closed; each names the
handles of the memories stating it, so ``forget`` with those handles forgets the fact.
"""

from __future__ import annotations

import random
import re
from collections.abc import Generator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from chaoscypher_core.mcp import memory_history
from chaoscypher_core.mcp.memory import memory_handle
from chaoscypher_core.mcp.memory_seed import memory_rows, node_by_label
from tests.unit.mcp.memory_world import build_world, call, list_tools, settings


if TYPE_CHECKING:
    from tests.fakes.scripted_llm import Script


PARIS = "Pierre Bezukhov lived in Paris."
LYON = "Pierre Bezukhov moved to Lyon."
TVER = "Pierre Bezukhov moved to Tver."
HILLS = "Pierre Bezukhov owns Bald Hills."
QUIET_HILLS = "Pierre Bezukhov quietly owns Bald Hills."
MOSCOW = "Pierre Bezukhov was born in Moscow."
ANNA = "Anna Pavlovna moved to Paris."
YORK = "I moved to York."
GREY = "The weather was grey."
FRIEND = "Anna Pavlovna is a friend of Pierre Bezukhov."
FRIEND_BACK = "Pierre Bezukhov is a friend of Anna Pavlovna."
MOTHER = "Anna Pavlovna is the mother of Pierre Bezukhov."
PIERRE = "E|Pierre Bezukhov|Person|Pierre|0.9|S1|A count\n"
ANNA_PIERRE = "E|Anna Pavlovna|Person|Anna|0.9|S1|A hostess\n" + PIERRE
BALD_HILLS = PIERRE + "E|Bald Hills|Location||0.9|S1|An estate\n"


def _city(name: str, text: str) -> Script:
    """Pierre ``located_in`` the city ``name``, as ``text`` says."""
    return (
        PIERRE + f"E|{name}|Location||0.9|S1|A city\n",
        f"R|0|1|located_in|0.9|S1|{text[:-1]}\n",
    )


SCRIPT: dict[str, Script] = {
    FRIEND: (ANNA_PIERRE, f"R|0|1|friend_of|0.9|S1|{FRIEND[:-1]}\n"),
    FRIEND_BACK: (ANNA_PIERRE, f"R|1|0|friend_of|0.9|S1|{FRIEND_BACK[:-1]}\n"),
    MOTHER: (ANNA_PIERRE, f"R|0|1|parent_of|0.9|S1|{MOTHER[:-1]}\n"),
    PARIS: _city("Paris", PARIS),
    LYON: _city("Lyon", LYON),
    TVER: _city("Tver", TVER),
    HILLS: (BALD_HILLS, f"R|0|1|owner_of|0.9|S1|{HILLS[:-1]}\n"),
    QUIET_HILLS: (BALD_HILLS, f"R|0|1|owner_of|0.9|S1|{QUIET_HILLS[:-1]}\n"),
    MOSCOW: (
        PIERRE + "E|Moscow|Location||0.9|S1|A city\n",
        "R|0|1|born_in|0.9|S1|Pierre Bezukhov was born in Moscow\n",
    ),
    ANNA: (
        "E|Anna Pavlovna|Person|Anna|0.9|S1|A hostess\nE|Paris|Location||0.9|S1|A city\n",
        "R|0|1|located_in|0.9|S1|Anna Pavlovna moved to Paris\n",
    ),
    YORK: (
        "E|user|Person||0.9|S1|The speaker\nE|York|Location||0.9|S1|A city\n",
        "R|0|1|located_in|0.9|S1|I moved to York\n",
    ),
    GREY: ("", ""),
}
HANDLES = re.compile(r" \(memor(?:y|ies) [^)]*\)$")
WAITING = "Not linked yet: 1 (1 pending, 0 linking now, 0 interrupted, 0 no model, 0 failed)"


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    w = build_world(tmp_path, monkeypatch, script=SCRIPT)
    await call(w.server, "remember", {"text": PARIS, "by": "alice", "valid_from": "2026-01-02"})
    await call(w.server, "remember", {"text": LYON, "by": "alice", "valid_from": "2026-10-20"})
    await call(w.server, "remember", {"text": HILLS, "by": "bob", "valid_from": "2026-03-01"})
    yield w
    w.engine.close()


def _ids_of(world: SimpleNamespace, text: str) -> list[str]:
    """The ids of the memories whose kept text is ``text``, newest first."""
    storage, db = world.engine.storage_adapter, world.engine.database_name
    return [
        r["id"]
        for r in memory_rows(world.engine)
        if storage.get_source_full_text(r["id"], db) == text
    ]


def _handle(world: SimpleNamespace, text: str) -> str:
    """The forget handle of the one memory whose text is ``text``."""
    [source_id] = _ids_of(world, text)
    return memory_handle(source_id, [r["id"] for r in memory_rows(world.engine)])


def _bare(text: str) -> list[str]:
    """The answer's lines without their handle notes."""
    return [HANDLES.sub("", line) for line in text.splitlines()]


async def _remember(world: SimpleNamespace, text: str, **args: str) -> None:
    await call(world.server, "remember", {"text": text, "by": "alice", **args})


async def test_a_subjects_facts_are_listed_as_history(world: SimpleNamespace) -> None:
    text = await call(world.server, "facts", {"about": "pierre bezukhov"})
    assert _bare(text) == [
        "Pierre Bezukhov: 3 facts, 1 replaced.",
        "Labels: located_in (2), owner_of (1).",
        "located_in:",
        f'  Pierre Bezukhov located_in Lyon [alice 2026-10-20] "{LYON}"',
        f'  Pierre Bezukhov located_in Paris [alice 2026-01-02..2026-10-20, replaced] "{PARIS}"',
        "owner_of:",
        f'  Pierre Bezukhov owner_of Bald Hills [bob 2026-03-01] "{HILLS}"',
    ]
    lines = text.splitlines()
    assert lines[3].endswith(f" (memory {_handle(world, LYON)})")
    assert lines[4].endswith(f" (memory {_handle(world, PARIS)})")


async def test_a_label_narrows_the_list(world: SimpleNamespace) -> None:
    text = await call(world.server, "facts", {"about": "Pierre Bezukhov", "label": "located_in"})
    assert _bare(text)[:3] == [
        "Pierre Bezukhov: 2 facts, 1 replaced.",
        "Labels: located_in (2).",
        "located_in:",
    ]
    assert "owner_of" not in text


@pytest.mark.parametrize("label", ["Located_In", "located in", "  LOCATED  IN "])
async def test_a_label_is_matched_in_its_canonical_form(world: SimpleNamespace, label: str) -> None:
    exact = await call(world.server, "facts", {"about": "Pierre Bezukhov", "label": "located_in"})
    assert await call(world.server, "facts", {"about": "Pierre Bezukhov", "label": label}) == exact


async def test_without_about_it_lists_the_speakers_facts(world: SimpleNamespace) -> None:
    await call(world.server, "remember", {"text": YORK, "valid_from": "2026-11-01"})
    text = await call(world.server, "facts", {})
    assert _bare(text) == [
        "user: 1 facts, 0 replaced.",
        "Labels: located_in (1).",
        "located_in:",
        f'  user located_in York [user 2026-11-01] "{YORK}"',
    ]


async def test_nothing_matches_and_nothing_stated(world: SimpleNamespace) -> None:
    assert await call(world.server, "facts", {"about": "Zoe"}) == "Nothing remembered about Zoe."
    assert await call(world.server, "facts", {"about": "Pierre Bezukhov", "label": "owes"}) == (
        "Nothing remembered about Pierre Bezukhov."
    )
    assert await call(world.server, "facts", {"about": "Lyon"}) == (
        "Nothing remembered about Lyon."  # Lyon is a node, but no fact is about it
    )


async def test_nothing_remembered_still_counts_what_is_not_linked(
    world: SimpleNamespace,
) -> None:
    world.engine.settings.mcp.memory.link_on_remember = False
    await call(world.server, "remember", {"text": GREY})
    text = await call(world.server, "facts", {"about": "Zoe"})
    assert text.splitlines() == ["Nothing remembered about Zoe.", WAITING]


async def test_a_scope_lists_its_own_facts_with_its_own_handles(world: SimpleNamespace) -> None:
    await call(world.server, "remember", {"text": HILLS, "by": "bob", "scope": "estate"})
    text = await call(world.server, "facts", {"about": "Pierre Bezukhov", "scope": ["estate"]})
    assert _bare(text)[:3] == [
        "Pierre Bezukhov: 1 facts, 0 replaced.",
        "Labels: owner_of (1).",
        "owner_of:",
    ]
    # the other memory stating it is filed under no scope: neither its handle nor a hint
    estate = next(r["id"] for r in memory_rows(world.engine) if r["memory_scope"] == "estate")
    handle = memory_handle(estate, [r["id"] for r in memory_rows(world.engine)])
    assert text.splitlines()[3].endswith(f" (memory {handle})")
    everything = await call(world.server, "facts", {"about": "Pierre Bezukhov"})
    assert "(memories " in everything
    assert await call(world.server, "facts", {"about": "Pierre Bezukhov", "scope": ["x"]}) == (
        "Nothing remembered about Pierre Bezukhov."
    )


async def _two_scopes(world: SimpleNamespace) -> None:
    """Bald Hills stated in scope ``work`` by bob and, later, in scope ``secret`` by eve."""
    args = {"by": "bob", "scope": "work", "valid_from": "2026-03-01"}
    await call(world.server, "remember", {"text": HILLS, **args})
    args = {"by": "eve", "scope": "secret", "valid_from": "2026-06-01"}
    await call(world.server, "remember", {"text": QUIET_HILLS, **args})


async def test_a_scope_quotes_only_its_own_memories(world: SimpleNamespace) -> None:
    """The newest memory stating the fact is another scope's: its words are not shown."""
    await _two_scopes(world)
    args = {"about": "Pierre Bezukhov", "label": "owner_of", "scope": ["work"]}
    line = (await call(world.server, "facts", args)).splitlines()[3]
    assert f'[bob 2026-03-01] "{HILLS}"' in line
    assert "eve" not in line
    assert "quietly" not in line
    unscoped = await call(world.server, "facts", {"about": "Pierre Bezukhov", "label": "owner_of"})
    assert f'[eve 2026-06-01] "{QUIET_HILLS}"' in unscoped.splitlines()[3]


async def test_a_scoped_digest_quotes_only_its_own_memories(world: SimpleNamespace) -> None:
    await _two_scopes(world)
    text = await call(world.server, "digest", {"scope": ["work"]})
    assert f'Pierre Bezukhov owner_of Bald Hills [bob 2026-03-01] "{HILLS}"' in text
    assert "eve" not in text
    assert "quietly" not in text


async def test_a_scoped_digest_leaves_out_another_scopes_replaced_fact(
    world: SimpleNamespace,
) -> None:
    """Tver in scope ``work`` replaces Lyon, which no memory of ``work`` states."""
    await _remember(world, TVER, scope="work", valid_from="2026-11-01")
    scoped = await call(world.server, "digest", {"scope": ["work"]})
    assert "Replaced: none" in scoped.splitlines()
    assert "Lyon" not in scoped
    unscoped = await call(world.server, "digest", {})
    assert "Pierre Bezukhov located_in Lyon" in unscoped


async def test_a_disabled_memory_is_not_shown(world: SimpleNamespace) -> None:
    """With or without ``label``: the visibility recall reads by."""
    [hills] = _ids_of(world, HILLS)
    world.engine.storage_adapter.update_source(hills, {"enabled": False})
    text = await call(world.server, "facts", {"about": "Pierre Bezukhov"})
    assert "owner_of" not in text
    assert "Bald Hills" not in text
    assert _handle(world, HILLS) not in text
    assert await call(world.server, "facts", {"about": "Pierre Bezukhov", "label": "owner_of"}) == (
        "Nothing remembered about Pierre Bezukhov."
    )


async def test_a_fact_a_switched_off_memory_states_too_is_marked_without_its_handle(
    world: SimpleNamespace,
) -> None:
    await call(world.server, "remember", {"text": QUIET_HILLS, "by": "eve"})
    [secret] = _ids_of(world, QUIET_HILLS)
    hidden = _handle(world, QUIET_HILLS)
    world.engine.storage_adapter.update_source(secret, {"enabled": False})
    text = await call(world.server, "facts", {"about": "Pierre Bezukhov", "label": "owner_of"})
    line = text.splitlines()[3]
    assert line.endswith(f" (memory {_handle(world, HILLS)}, also in a switched-off memory)")
    assert f'[bob 2026-03-01] "{HILLS}"' in line
    assert hidden not in text


async def test_a_document_only_fact_is_left_out_and_a_shared_one_is_marked(
    world: SimpleNamespace,
) -> None:
    await world.engine.process_document(MOSCOW, filename="book.txt")
    assert "born_in" not in await call(world.server, "facts", {"about": "Pierre Bezukhov"})
    await call(world.server, "remember", {"text": MOSCOW, "by": "alice"})
    text = await call(world.server, "facts", {"about": "Pierre Bezukhov", "label": "born_in"})
    assert text.splitlines()[3].endswith(f" (memory {_handle(world, MOSCOW)}, also in a document)")


async def test_a_fact_a_pack_states_too_is_marked(world: SimpleNamespace) -> None:
    await world.engine.process_document(MOSCOW, filename="pack.txt", source_type="imported")
    await call(world.server, "remember", {"text": MOSCOW, "by": "alice"})
    text = await call(world.server, "facts", {"about": "Pierre Bezukhov", "label": "born_in"})
    assert text.splitlines()[3].endswith(f" (memory {_handle(world, MOSCOW)}, also in a pack)")


async def test_forgetting_a_facts_handles_forgets_the_fact(world: SimpleNamespace) -> None:
    handle = _handle(world, LYON)
    preview = await call(world.server, "forget", {"handle": handle})
    assert preview.startswith(f"1. {handle} ")
    await call(world.server, "forget", {"handle": handle, "confirm": True})
    text = await call(world.server, "facts", {"about": "Pierre Bezukhov", "label": "located_in"})
    assert _bare(text) == [
        "Pierre Bezukhov: 1 facts, 0 replaced.",
        "Labels: located_in (1).",
        "located_in:",
        f'  Pierre Bezukhov located_in Paris [alice 2026-01-02] "{PARIS}"',
    ]


async def test_handles_are_unique_over_every_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two memories sharing seven characters in two scopes: a handle forget can resolve."""
    ids: Iterator[str] = iter(["abcdef0" + "1" * 25, "abcdef0" + "2" * 25])
    monkeypatch.setattr("chaoscypher_core.mcp.memory.generate_hex_id", lambda: next(ids))
    w = build_world(tmp_path, monkeypatch, script=SCRIPT)
    try:
        await call(w.server, "remember", {"text": LYON, "scope": "travel"})
        await call(w.server, "remember", {"text": HILLS, "scope": "estate"})
        text = await call(w.server, "facts", {"about": "Pierre Bezukhov", "scope": ["travel"]})
        assert text.splitlines()[3].endswith(" (memory abcdef01)")
    finally:
        w.engine.close()


async def test_memories_not_linked_yet_are_counted(world: SimpleNamespace) -> None:
    world.engine.settings.mcp.memory.link_on_remember = False
    await call(world.server, "remember", {"text": GREY})
    text = await call(world.server, "facts", {"about": "Pierre Bezukhov"})
    assert text.splitlines()[-1] == WAITING


async def test_the_cut_keeps_the_counts_the_label_index_and_the_waiting_line(
    world: SimpleNamespace,
) -> None:
    """Only the facts are cut; ``more`` doubles the room and shows them all."""
    world.engine.settings.mcp.memory.link_on_remember = False
    await call(world.server, "remember", {"text": GREY})
    world.engine.settings.mcp.memory.result_chars = 300
    text = await call(world.server, "facts", {"about": "Pierre Bezukhov"})
    lines = text.splitlines()
    assert len(text) <= 300
    assert lines[:2] == [
        "Pierre Bezukhov: 3 facts, 1 replaced.",
        "Labels: located_in (2), owner_of (1).",
    ]
    assert lines[-1] == WAITING
    assert re.fullmatch(r"\(\d+ more, ask with more=true\)", lines[-2])
    assert "owner_of:" not in lines
    full = await call(world.server, "facts", {"about": "Pierre Bezukhov", "more": True})
    assert len(full) <= 600
    assert "owner_of:" in full.splitlines()
    assert full.splitlines()[-1] == WAITING
    assert "more" not in full


async def test_several_matching_nodes_each_get_a_heading(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two nodes answering one name (a typed twin of a person's node): one heading each."""
    await call(world.server, "remember", {"text": ANNA, "valid_from": "2026-04-01"})
    pierre = node_by_label(world.engine, "Pierre Bezukhov")
    anna = node_by_label(world.engine, "Anna Pavlovna")
    monkeypatch.setattr(memory_history, "nodes_by_label", lambda _e, _n: [pierre, anna])
    lines = (await call(world.server, "facts", {"about": "Pierre Bezukhov"})).splitlines()
    assert lines[:4] == [
        "Pierre Bezukhov (Person): 3 facts, 1 replaced.",
        "Labels: located_in (2), owner_of (1).",
        "Anna Pavlovna (Person): 1 facts, 0 replaced.",
        "Labels: located_in (1).",
    ]
    assert "Pierre Bezukhov (Person):" in lines
    assert "Anna Pavlovna (Person):" in lines


async def test_a_symmetric_fact_is_listed_under_both_people(world: SimpleNamespace) -> None:
    """``friend_of`` is stored one way only (ordered by node id): each side lists it.

    Each side asks with ``label`` too, so whichever end the node ids put first, one of the
    two reads the fact through an edge into the subject with a label filter.
    """
    await _remember(world, FRIEND, valid_from="2026-05-01")
    for who, other in (("Pierre Bezukhov", "Anna Pavlovna"), ("Anna Pavlovna", "Pierre Bezukhov")):
        fact = f'  {who} friend_of {other} [alice 2026-05-01] "{FRIEND}"'
        for args in ({"about": who}, {"about": who, "label": "friend_of"}):
            text = await call(world.server, "facts", args)
            assert fact in _bare(text)
        labelled = await call(world.server, "facts", {"about": who, "label": "friend_of"})
        assert _bare(labelled) == [
            f"{who}: 1 facts, 0 replaced.",
            "Labels: friend_of (1).",
            "friend_of:",
            fact,
        ]
        assert labelled.splitlines()[3].endswith(f" (memory {_handle(world, FRIEND)})")


@pytest.mark.parametrize("inverse_edges", [True, False])
async def test_an_inverse_pair_is_listed_from_both_sides(
    world: SimpleNamespace, inverse_edges: bool
) -> None:
    """Stored as ``child_of`` (the pair's first label), with or without the commit's inverse edge.

    Without it Anna's side reads the edge from the other end; with it, the two edges are one
    fact on each side, its sentence from the edge the memory cites. Both sides by ``label``.
    """
    world.engine.settings.extraction.enable_inverse_relationships = inverse_edges
    await _remember(world, MOTHER, valid_from="2026-05-01")
    anna_node = node_by_label(world.engine, "Anna Pavlovna")
    assert anna_node is not None
    out_of_anna = world.engine.graph_repository.list_edges(source_node_id=anna_node.id)
    assert [e.label for e in out_of_anna] == (["parent_of"] if inverse_edges else [])
    for who, label, other in (
        ("Anna Pavlovna", "parent_of", "Pierre Bezukhov"),
        ("Pierre Bezukhov", "child_of", "Anna Pavlovna"),
    ):
        text = await call(world.server, "facts", {"about": who, "label": label})
        assert _bare(text) == [
            f"{who}: 1 facts, 0 replaced.",
            f"Labels: {label} (1).",
            f"{label}:",
            f'  {who} {label} {other} [alice 2026-05-01] "{MOTHER}"',
        ]
        assert text.splitlines()[3].endswith(f" (memory {_handle(world, MOTHER)})")
    anna = await call(world.server, "facts", {"about": "Anna Pavlovna"})
    assert _bare(anna)[0] == "Anna Pavlovna: 1 facts, 0 replaced."


async def test_a_plain_fact_into_a_subject_is_not_its_fact(world: SimpleNamespace) -> None:
    """``owner_of`` has no symmetry and no inverse: Bald Hills owns nothing."""
    assert await call(world.server, "facts", {"about": "Bald Hills"}) == (
        "Nothing remembered about Bald Hills."
    )


async def test_a_symmetric_fact_stated_both_ways_is_listed_once(world: SimpleNamespace) -> None:
    await _remember(world, FRIEND, valid_from="2026-05-01")
    await _remember(world, FRIEND_BACK, valid_from="2026-05-01")
    for who in ("Pierre Bezukhov", "Anna Pavlovna"):
        text = await call(world.server, "facts", {"about": who, "label": "friend_of"})
        lines = text.splitlines()
        assert lines[0] == f"{who}: 1 facts, 0 replaced."
        handles = sorted(lines[3].rpartition(" (memories ")[2].rstrip(")").split(", "))
        assert handles == sorted([_handle(world, FRIEND), _handle(world, FRIEND_BACK)])


async def test_every_edge_page_is_read(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One edge per page: the edges out of and into the subject are all listed."""
    world.engine.settings.extraction.enable_inverse_relationships = False
    await _remember(world, FRIEND, valid_from="2026-05-01")
    await _remember(world, MOTHER, valid_from="2026-05-01")
    whole = await call(world.server, "facts", {"about": "Pierre Bezukhov"})
    monkeypatch.setattr(memory_history, "EDGE_PAGE", 1)
    paged = await call(world.server, "facts", {"about": "Pierre Bezukhov"})
    assert paged == whole
    assert paged.splitlines()[:2] == [
        "Pierre Bezukhov: 5 facts, 1 replaced.",
        "Labels: child_of (1), friend_of (1), located_in (2), owner_of (1).",
    ]


async def test_facts_is_a_read_tool_of_the_memory_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = settings(mode="read")
    s.mcp.profile = "memory"
    w = build_world(tmp_path, monkeypatch, s=s)
    try:
        names = {t.name for t in await list_tools(w.server)}
        assert names == {"recall", "list_memories", "digest", "facts"}
    finally:
        w.engine.close()


def test_a_facts_handle_is_the_one_every_other_tool_prints(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read off the sorted neighbours, it is the shortest unique prefix over every memory."""
    rng = random.Random(4)
    ids = [f"{rng.getrandbits(32):08x}" for _ in range(300)]
    ids += [i[:6] + tail for i in ids[:60] for tail in ("00", "0f", "f0")]
    ids += [ids[0] + "a", ids[1] + "ab", ids[1] + "ac"]  # an id that begins another
    rows = [{"id": i, "memory_scope": None, "enabled": True} for i in dict.fromkeys(ids)]
    monkeypatch.setattr(memory_history, "memory_rows", lambda _engine: rows)
    sources = memory_history._Sources(world.engine, None)
    every = [r["id"] for r in rows]
    assert [sources.handle(i) for i in every] == [memory_handle(i, every) for i in every]
