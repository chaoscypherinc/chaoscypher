# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``forget`` with a ``scope``: only those scopes' memories exist for the call.

Nothing outside the scope is previewed, forgotten or confirmed to exist. A filter the
caller sets on itself: without ``scope`` every memory is reached, as before.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from chaoscypher_core.adapters.sqlite.models import MemoryAuditRow
from chaoscypher_core.mcp.memory import COUNTS_IN_SCOPE, SCOPES_REFUSED, handle_forget
from tests.unit.mcp.memory_world import build_world, call, call_raw, memory_sources
from tests.unit.mcp.test_memory_history import (
    HILLS,
    LYON,
    MOSCOW,
    PARIS,
    QUIET_HILLS,
    SCRIPT,
    _handle,
)


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    """Bald Hills is stated in ``work`` and in ``secret``; Moscow is filed under no scope."""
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


async def test_a_scoped_query_previews_only_its_scopes(world: SimpleNamespace) -> None:
    text = await call(world.server, "forget", {"query": "Pierre", "scope": ["travel", "work"]})
    assert PARIS in text and HILLS in text
    for elsewhere in ("Lyon", "Moscow", "quietly", "eve", "carol", "more, narrow"):
        assert elsewhere not in text
    nothing = await call(world.server, "forget", {"query": "Lyon", "scope": ["travel"]})
    assert nothing == "No memory matches."
    # the control: without a scope every memory is matched
    every = await call(world.server, "forget", {"query": "Pierre"})
    assert all(t in every for t in (PARIS, LYON, HILLS, QUIET_HILLS, MOSCOW))


@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("elsewhere", [LYON, MOSCOW])
async def test_another_scopes_handle_is_answered_as_one_that_never_existed(
    world: SimpleNamespace, elsewhere: str, confirm: bool
) -> None:
    """The same words as for an unknown handle, and nothing is forgotten; an unscoped memory too."""
    handle = _handle(world, elsewhere)
    args = {"scope": ["travel"], "confirm": confirm}
    answer = await call_raw(world.server, "forget", {"handle": handle, **args})
    unknown = await call_raw(world.server, "forget", {"handle": "z" * len(handle), **args})
    assert answer == (f"No memory has handle {handle}.", True)
    assert unknown == (f"No memory has handle {'z' * len(handle)}.", True)
    assert len(memory_sources(world.storage)) == 5


async def test_a_handle_is_never_called_ambiguous_for_another_scopes_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two ids sharing a prefix in two scopes: each scope reads the short handle as its own."""
    ids = iter(["abcdef0" + "1" * 25, "abcdef0" + "2" * 25])
    monkeypatch.setattr("chaoscypher_core.mcp.memory.generate_hex_id", lambda: next(ids))
    w = build_world(tmp_path, monkeypatch, script=SCRIPT)
    try:
        await call(w.server, "remember", {"text": PARIS, "scope": "travel"})
        await call(w.server, "remember", {"text": LYON, "scope": "home"})
        preview = await call(w.server, "forget", {"query": "Lyon", "scope": ["home"]})
        assert preview.startswith("1. abcdef [")  # not a longer handle, which would tell
        args = {"handle": "abcdef", "scope": ["home"], "confirm": True}
        assert (await call(w.server, "forget", args)).startswith("Forgotten abcdef: ")
        assert [r["id"][7] for r in memory_sources(w.storage)] == ["1"]
    finally:
        w.engine.close()


async def test_a_scoped_forget_counts_as_its_scope_sees_and_audits_the_truth(
    world: SimpleNamespace,
) -> None:
    """``secret`` states Bald Hills too: "1 stays" would confirm that to ``work``.

    The answer says its counts are the scope's own, whether or not another scope matters.
    """
    handle = _handle(world, HILLS)
    unscoped = await call(world.server, "forget", {"handle": handle})
    assert "- 0 facts go, 1 stays (also stated elsewhere)" in unscoped
    assert COUNTS_IN_SCOPE not in unscoped
    both = await call(world.server, "forget", {"handle": handle, "scope": ["work", "secret"]})
    assert "- 0 facts go, 1 stays (also stated elsewhere)" in both
    scoped = await call(world.server, "forget", {"handle": handle, "scope": ["work"]})
    assert scoped.splitlines()[0].endswith("- 1 facts go, 0 stays")
    assert both.splitlines()[1] == scoped.splitlines()[1] == COUNTS_IN_SCOPE
    done = await call(
        world.server, "forget", {"handle": handle, "scope": ["work"], "confirm": True}
    )
    assert done.splitlines()[0] == (
        f"Forgotten {handle}: 1 facts no longer stated in these scopes, 0 still are."
    )
    [row] = world.storage.session.exec(select(MemoryAuditRow)).all()
    assert (row.scope, row.facts_removed, row.facts_kept) == ("work", 0, 1)
    assert "Bald Hills" in await call(world.server, "facts", {"about": "Pierre Bezukhov"})


async def test_a_null_scope_is_no_scope(world: SimpleNamespace) -> None:
    """The handler answers as with ``scope`` left out, in the preview and in the receipt.

    Through the server a null is refused by the schema check first, as for the reading tools.
    """
    _, is_error = await call_raw(world.server, "forget", {"query": "Pierre", "scope": None})
    assert is_error
    handle, settings = _handle(world, HILLS), world.engine.settings
    preview = await handle_forget(world.engine, {"handle": handle, "scope": None}, settings)
    assert preview.content[0].text == await call(world.server, "forget", {"handle": handle})
    args = {"handle": handle, "scope": None, "confirm": True}
    done = await handle_forget(world.engine, args, settings)
    assert done.content[0].text.startswith(f"Forgotten {handle}: 0 facts removed, 1 kept.")


async def test_the_confirm_line_keeps_the_scope(world: SimpleNamespace) -> None:
    text = await call(world.server, "forget", {"query": "Paris", "scope": ["work", "travel"]})
    assert text.splitlines()[-1] == (
        f'To forget one: forget(handle="{_handle(world, PARIS)}", confirm=true, '
        'scope=["travel", "work"])'
    )


@pytest.mark.parametrize("scope", ["travel", [], [""], ["travel", " "], [3]])
async def test_a_scope_that_is_no_list_of_names_is_refused(
    world: SimpleNamespace, scope: object
) -> None:
    """Never read as every scope: a bad filter must not widen a removal.

    The server's schema check refuses a wrong type first; the handler refuses each of them too.
    """
    args = {"handle": _handle(world, LYON), "confirm": True, "scope": scope}
    _, is_error = await call_raw(world.server, "forget", args)
    assert is_error
    refused = await handle_forget(world.engine, args, world.engine.settings)
    assert refused.isError and refused.content[0].text == SCOPES_REFUSED
    assert len(memory_sources(world.storage)) == 5
