# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Several scopes at once: ``recall``, ``list_memories``, ``digest`` and ``facts`` read their union.

``scope`` is a list of scope names; the memories of any of them are read together and
nothing of another scope, or of no scope, shows: not its chats, not its facts, not its
words quoted as a fact's sentence (``GraphProvenance(only=...)`` over the union). A scope
only narrows: an empty list, a blank name or a bare string is refused.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaoscypher_core.mcp.memory import (
    SCOPE_REFUSED,
    SCOPES_REFUSED,
    parse_memory_args,
    parse_scopes,
)
from chaoscypher_core.models import scope_name
from chaoscypher_core.settings import EngineSettings
from tests.unit.mcp.memory_world import build_world, call, call_raw, memory_sources
from tests.unit.mcp.test_memory_history import HILLS, LYON, MOSCOW, PARIS, QUIET_HILLS, SCRIPT


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    """Pierre's homes in ``travel`` and ``home``, Bald Hills in ``work`` and ``secret``, Moscow unscoped."""
    w = build_world(tmp_path, monkeypatch, script=SCRIPT)
    memories = (
        (PARIS, "alice", "travel", "2026-01-02"),
        (LYON, "alice", "home", "2026-10-20"),
        (HILLS, "bob", "work", "2026-03-01"),
        (QUIET_HILLS, "eve", "secret", "2026-06-01"),
        (MOSCOW, "carol", None, "2026-02-01"),
    )
    for text, by, scope, valid_from in memories:
        args = {"text": text, "by": by, "valid_from": valid_from}
        await call(w.server, "remember", args | ({"scope": scope} if scope else {}))
    yield w
    w.engine.close()


async def test_recall_reads_the_union_of_its_scopes_and_nothing_else(
    world: SimpleNamespace,
) -> None:
    both = await call(
        world.server, "recall", {"query": "Where does Pierre live?", "scope": ["travel", "home"]}
    )
    assert PARIS in both and LYON in both
    for elsewhere in ("Bald Hills", "Moscow", "bob", "eve", "carol"):
        assert elsewhere not in both
    one = await call(
        world.server, "recall", {"query": "Where does Pierre live?", "scope": ["home"]}
    )
    assert LYON in one and PARIS not in one
    # the control: without a scope every memory is read, the unscoped one included
    every = await call(world.server, "recall", {"query": "Where does Pierre live?"})
    assert PARIS in every and LYON in every and MOSCOW in every


async def test_list_memories_lists_the_union(world: SimpleNamespace) -> None:
    text = await call(world.server, "list_memories", {"scope": ["travel", "work"]})
    assert [line.split('"')[1] for line in text.splitlines()] == [HILLS, PARIS]


async def test_digest_quotes_a_fact_from_the_union_only(world: SimpleNamespace) -> None:
    """The newest memory stating Bald Hills is ``secret``'s: shown with it, never without it."""
    with_secret = await call(world.server, "digest", {"scope": ["work", "secret"]})
    assert f'owner_of Bald Hills [eve 2026-06-01] "{QUIET_HILLS}"' in with_secret
    without = await call(world.server, "digest", {"scope": ["work", "home"]})
    assert f'owner_of Bald Hills [bob 2026-03-01] "{HILLS}"' in without
    assert "eve" not in without and "quietly" not in without
    assert "Moscow" not in without


async def test_digest_shows_a_replaced_fact_a_scope_of_the_union_states(
    world: SimpleNamespace,
) -> None:
    """Lyon (``home``) replaced Paris (``travel``): replaced only when ``travel`` is read too."""
    home = await call(world.server, "digest", {"scope": ["home"]})
    assert "Replaced: none" in home.splitlines() and "Paris" not in home
    both = await call(world.server, "digest", {"scope": ["home", "travel"]})
    assert "Pierre Bezukhov located_in Paris" in both.split("Replaced:")[1]


async def test_a_closing_date_from_an_unread_scope_never_shows(world: SimpleNamespace) -> None:
    """Lyon (``home``, 2026-10-20) replaced Paris (``travel``). Read with ``travel`` but not
    ``home``, Paris shows as current: its closing date would tell when ``home``'s memory was
    said (strict choice, 2026-12-15). ``facts`` and both of ``digest``'s sections agree.
    """
    scope = ["travel", "work"]
    facts = await call(world.server, "facts", {"about": "Pierre Bezukhov", "scope": scope})
    assert "Pierre Bezukhov: 2 facts, 0 replaced." in facts
    assert f'located_in Paris [alice 2026-01-02] "{PARIS}"' in facts
    digest = await call(world.server, "digest", {"scope": scope, "since": "2020-01-01"})
    assert f'located_in Paris [alice 2026-01-02] "{PARIS}"' in digest
    assert "Replaced: none" in digest.splitlines()
    for text in (facts, digest):
        assert "2026-10-20" not in text and "replaced]" not in text and "Lyon" not in text
    # the control: read with home, the replacement and its date show
    both = await call(
        world.server, "facts", {"about": "Pierre Bezukhov", "scope": ["travel", "home"]}
    )
    assert "located_in Paris [alice 2026-01-02..2026-10-20, replaced]" in both
    assert "1 replaced." in both


async def test_an_earlier_date_from_an_unread_scope_never_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paris said in ``home`` first (2025-05-01), then in ``travel``: the fact's own date is
    the earliest statement, ``home``'s, so read with ``travel`` alone it is ``travel``'s.
    """
    w = build_world(tmp_path, monkeypatch, script=SCRIPT)
    try:
        for by, scope, valid_from in (
            ("zed", "home", "2025-05-01"),
            ("alice", "travel", "2026-01-02"),
        ):
            args = {"text": PARIS, "by": by, "valid_from": valid_from, "scope": scope}
            await call(w.server, "remember", args)
        every = await call(w.server, "facts", {"about": "Pierre Bezukhov"})
        assert "located_in Paris [alice 2025-05-01]" in every  # the store's own date
        for tool, args in (
            ("facts", {"about": "Pierre Bezukhov", "scope": ["travel"]}),
            ("digest", {"scope": ["travel"], "since": "2020-01-01"}),
        ):
            text = await call(w.server, tool, args)
            assert "located_in Paris [alice 2026-01-02]" in text, text
            assert "2025-05-01" not in text and "zed" not in text
    finally:
        w.engine.close()


async def test_facts_reads_the_union_of_its_scopes(world: SimpleNamespace) -> None:
    args = {"about": "Pierre Bezukhov", "scope": ["work", "home"]}
    text = await call(world.server, "facts", args)
    assert "Pierre Bezukhov located_in Lyon [alice 2026-10-20]" in text
    assert f'Pierre Bezukhov owner_of Bald Hills [bob 2026-03-01] "{HILLS}"' in text
    for elsewhere in ("Paris", "Moscow", "quietly", "eve", "carol"):
        assert elsewhere not in text
    args = {"about": "Pierre Bezukhov", "label": "owner_of", "scope": ["work", "secret"]}
    assert f'[eve 2026-06-01] "{QUIET_HILLS}"' in await call(world.server, "facts", args)


@pytest.mark.parametrize("tool", ["recall", "list_memories", "digest", "facts"])
@pytest.mark.parametrize(
    ("scope", "refusal"),
    [
        # the schema's array of strings: the server refuses these before the tool runs
        ("work", "is not of type 'array'"),
        ([1], "is not of type 'string'"),
        ({"work": 1}, "is not of type 'array'"),
        # valid to the schema, refused by the tool
        ([], SCOPES_REFUSED),
        ([""], SCOPES_REFUSED),
        (["work", " "], SCOPES_REFUSED),
    ],
)
async def test_a_scope_that_is_no_list_of_names_is_refused(
    world: SimpleNamespace, tool: str, scope: object, refusal: str
) -> None:
    """Never read as every scope: a mistaken scope fails loudly rather than widens."""
    args: dict[str, object] = {"scope": scope}
    if tool == "recall":
        args["query"] = "Where does Pierre live?"
    text, is_error = await call_raw(world.server, tool, args)
    assert is_error and refusal in text, text


def test_parse_scopes_keeps_the_names_as_stored() -> None:
    assert parse_scopes({}) is None
    assert parse_scopes({"scope": None}) is None
    assert parse_scopes({"scope": ["you", "you/conversations", "you"]}) == {
        "you",
        "you/conversations",
    }
    assert parse_scopes({"scope": "you"}) == SCOPES_REFUSED
    # the scope-name rule remember files by: outer spaces dropped, a blank refused
    assert parse_scopes({"scope": [" you ", "you"]}) == {"you"}
    assert scope_name(" you/conversations ") == "you/conversations"
    assert scope_name("  ") is None and scope_name(3) is None


@pytest.mark.parametrize("scope", ["", "   ", "\n"])
async def test_remember_reads_a_blank_scope_as_no_scope(world: SimpleNamespace, scope: str) -> None:
    """A model fills an optional argument with ``""``: that, or spaces, is no scope."""
    before = {r["id"] for r in memory_sources(world.storage)}
    text, is_error = await call_raw(
        world.server, "remember", {"text": "Natasha sings.", "scope": scope}
    )
    assert not is_error, text
    [row] = [r for r in memory_sources(world.storage) if r["id"] not in before]
    assert row.get("memory_scope") is None


def test_remember_refuses_a_scope_that_is_no_string() -> None:
    """The schema refuses it first; the parser holds the same rule for any other caller."""
    for scope in (["work"], 3, {"work": 1}):
        refused = parse_memory_args({"text": "Natasha sings.", "scope": scope}, EngineSettings())
        assert refused == SCOPE_REFUSED


async def test_remember_files_a_scope_without_its_outer_spaces(world: SimpleNamespace) -> None:
    await call(world.server, "remember", {"text": "Natasha sings.", "scope": "  music "})
    listed = await call(world.server, "list_memories", {"scope": ["music"]})
    assert "Natasha sings." in listed
