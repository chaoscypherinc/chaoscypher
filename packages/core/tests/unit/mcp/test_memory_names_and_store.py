# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A common name still finds its own node; a memory whose store failed partway is recallable at once."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from chaoscypher_core.mcp.memory_seed import nodes_by_label
from chaoscypher_core.models import NodeCreate, TemplateCreate
from tests.unit.mcp.memory_world import build_world, call, settings


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    w = build_world(tmp_path, monkeypatch)
    yield w
    w.engine.close()


def _node(world: SimpleNamespace, node_id: str, label: str, **properties: Any) -> None:
    node = world.graph.create_node(
        NodeCreate(template_id="t_person", label=label, properties=properties), custom_id=node_id
    )
    world.search.index_node(node)


def test_a_common_first_name_finds_its_own_node(world: SimpleNamespace) -> None:
    world.graph.create_template(
        TemplateCreate(name="Somebody", template_type="node"), custom_id="t_person"
    )
    _node(
        world, "own", "Ánna", description="the hostess whose evenings the whole town talks of " * 8
    )
    for i in range(15):
        _node(world, f"other{i}", f"Anna Anna-{i}", description="Anna")
    assert [n.id for n in nodes_by_label(world.engine, "anna")] == ["own"]
    assert nodes_by_label(world.engine, "Annette") == []
    assert nodes_by_label(world.engine, "?!") == []


def test_a_name_finds_every_node_of_it(world: SimpleNamespace) -> None:
    """The keyword index splits "O'Brien" and holds no new node yet; one match there hides neither."""
    world.graph.create_template(
        TemplateCreate(name="Somebody", template_type="node"), custom_id="t_person"
    )
    _node(world, "plain", "OBrien")
    _node(world, "split", "O'Brien")
    world.graph.create_node(
        NodeCreate(template_id="t_person", label="OBrien", properties={}), custom_id="unindexed"
    )
    for name in ("OBrien", "o'brien"):
        assert world.graph.node_ids_named(name) == ["plain", "split", "unindexed"]


@pytest.mark.parametrize(
    ("service", "step"),
    [("chunking_service", "create_chunks"), ("indexing_service", "create_index")],
)
async def test_a_store_that_failed_partway_is_recalled_before_any_relink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, service: str, step: str
) -> None:
    s = settings()
    s.mcp.memory.link_on_remember = False
    w = build_world(tmp_path, monkeypatch, s=s)
    try:
        real = getattr(getattr(w.engine, service), step)
        failures = [RuntimeError("database is locked")]

        async def once(*args: Any, **kwargs: Any) -> Any:
            if failures:
                raise failures.pop()
            return await real(*args, **kwargs)

        monkeypatch.setattr(getattr(w.engine, service), step, once)
        text = await call(w.server, "remember", {"text": "The spare key is under the blue pot."})
        assert "Kept as a note" in text
        assert "blue pot" in await call(w.server, "recall", {"query": "spare key"})
        chunks, total = w.storage.get_chunks_by_source(
            w.storage.list_sources(source_type="memory")[0][0]["id"]
        )
        assert total == 1 and len(chunks) == 1  # chunked again, not twice
    finally:
        w.engine.close()


async def test_a_store_that_keeps_failing_still_keeps_the_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = settings()
    s.mcp.memory.link_on_remember = False
    w = build_world(tmp_path, monkeypatch, s=s)
    try:

        async def broken(*_: Any, **__: Any) -> Any:
            msg = "no space left"
            raise RuntimeError(msg)

        monkeypatch.setattr(w.engine.chunking_service, "create_chunks", broken)
        text = await call(w.server, "remember", {"text": "The spare key is under the blue pot."})
        assert text.startswith("Remembered") and "Kept as a note" in text
        assert "blue pot" in await call(w.server, "list_memories", {})
    finally:
        w.engine.close()


@pytest.mark.parametrize("vectors", [True, False])
async def test_recall_over_more_memories_than_sqlite_binds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vectors: bool
) -> None:
    """SQLite binds at most 32,766 values in one statement; a brain may hold more memories."""
    w = build_world(tmp_path, monkeypatch, s=settings(vectors=vectors))
    try:
        await call(w.server, "remember", {"text": "Pierre Bezukhov moved to Lyon.", "by": "alice"})
        [row] = w.storage.list_source_scopes()
        many = [row, *({**row, "id": f"memory-{i}"} for i in range(33_000))]
        monkeypatch.setattr(w.storage, "list_source_scopes", lambda: many)
        text = await call(w.server, "recall", {"query": "Where does Pierre live, Lyon?"})
        assert "moved to Lyon" in text
    finally:
        w.engine.close()
