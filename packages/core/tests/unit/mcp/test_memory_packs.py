# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``mcp.memory.packs``: the packs ``remember`` extracts with, on the floor every memory has.

The packs are read once when a memory is stored and written on its row, so a relink (a
later start, ``chaoscypher memory relink``) extracts with the packs the memory was stored
under, never with whatever the settings say by then. A name that is no registered pack
fails when the server starts, not on the first memory.
"""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from sqlmodel import Session

from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_core.mcp.extraction import ExtractionOrchestrator
from chaoscypher_core.mcp.memory_link import LinkOutcome, link_db, link_memory
from chaoscypher_core.mcp.server import create_mcp_server
from chaoscypher_core.models import MEMORY_SOURCE_TYPE, MemoryLinkState
from chaoscypher_core.services.sources.engine.extraction.domains import (
    clear_domain_registry_cache,
)
from chaoscypher_core.services.sources.engine.extraction.domains.packs import InvalidPacksError
from chaoscypher_core.services.sources.engine.extraction.memory_facts.prompt import (
    CHECK_FORMAT,
    EXTRACT_FORMAT,
)
from chaoscypher_core.settings import EngineSettings, MemorySettings
from tests.unit.mcp.memory_world import build_world, call, engine_at, settings


if TYPE_CHECKING:
    from tests.fakes.scripted_llm import Script


PACK_NAME = "personal-test"
MARKER = "the person enjoys it (personal-test marker)"
PACK = {
    "name": PACK_NAME,
    "description": "Facts about one person",
    "role": "pack",
    "extends": "core",
    "templates": {"edge_templates": [{"name": "likes", "description": MARKER}]},
}
TEXT = "Anna keeps bees in Lyon."
DOCUMENT = (
    "E|Anna|Person||0.9|S1|A beekeeper\nE|Lyon|Place||0.9|S1|A city\n",
    "R|0|1|located_in|0.9|S1|She keeps bees in Lyon\n",
)
FACTS = ("F|Anna|located_in|Lyon|1", "F|Anna|located_in|Lyon|1")
CHECK = ("K|1", "K|1")


def _answer(prompt: str) -> tuple[str, str]:
    """A memory with packs is asked by the fact extractor; one without by the document one."""
    if CHECK_FORMAT in prompt:
        return CHECK
    return FACTS if EXTRACT_FORMAT in prompt else DOCUMENT


SCRIPT: dict[str, Script] = {TEXT: _answer}


def _settings(tmp_path: Path, packs: list[str]) -> EngineSettings:
    s = settings()
    s.paths.data_dir = str(tmp_path)
    s.mcp.memory.packs = packs
    return s


@pytest.fixture(autouse=True)
def user_pack(tmp_path: Path) -> Generator[None]:
    """The test pack in the data dir's user packs folder; the registry cache cleared around it."""
    folder = tmp_path / "plugins" / "domains"
    folder.mkdir(parents=True)
    (folder / f"{PACK_NAME}.jsonld").write_text(json.dumps(PACK), encoding="utf-8")
    clear_domain_registry_cache()
    yield
    clear_domain_registry_cache()


def _row(world: SimpleNamespace, source_id: str) -> SourceRow:
    with Session(link_db(world.engine)) as session:
        row = session.get(SourceRow, source_id)
    assert row is not None
    return row


def _world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, packs: list[str]) -> SimpleNamespace:
    return build_world(tmp_path, monkeypatch, script=SCRIPT, s=_settings(tmp_path, packs))


async def _store_pending(world: SimpleNamespace, packs: list[str]) -> str:
    """A memory stored, not linked, its row naming ``packs`` (as remember writes them)."""
    result = await world.engine.process_document(
        TEXT,
        filename="memory-pending.txt",
        forced_domain="generic",
        source_type=MEMORY_SOURCE_TYPE,
        source_fields={
            "memory_by": "alice",
            "valid_from": "2026-12-01",
            "full_text": TEXT,
            "memory_link_state": MemoryLinkState.PENDING.value,
            "forced_packs": packs,
        },
        extract=False,
    )
    return result.source_id


def test_the_default_is_the_floor_alone() -> None:
    assert MemorySettings().packs == []


async def test_remember_extracts_with_the_configured_packs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch, [PACK_NAME])
    try:
        await call(world.server, "remember", {"text": TEXT})
        assert any(MARKER in p for p in world.llm.prompts)
        [source] = world.storage.list_sources(source_type="memory", page_size=5)[0]
        assert _row(world, source["id"]).forced_packs == [PACK_NAME]
    finally:
        world.engine.close()


async def test_without_packs_the_prompt_has_the_floor_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch, [])
    try:
        await call(world.server, "remember", {"text": TEXT})
        assert world.llm.prompts
        assert not any(MARKER in p for p in world.llm.prompts)
        [source] = world.storage.list_sources(source_type="memory", page_size=5)[0]
        assert _row(world, source["id"]).forced_packs == []
    finally:
        world.engine.close()


async def test_a_relink_extracts_with_the_rows_packs_not_the_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch, [])
    try:
        with_pack = await _store_pending(world, [PACK_NAME])
        assert await link_memory(world.engine, with_pack) is LinkOutcome.LINKED
        assert any(MARKER in p for p in world.llm.prompts)
    finally:
        world.engine.close()


async def test_a_relink_of_a_floor_memory_ignores_packs_set_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, monkeypatch, [PACK_NAME])
    try:
        floor_only = await _store_pending(world, [])
        assert await link_memory(world.engine, floor_only) is LinkOutcome.LINKED
        assert world.llm.prompts
        assert not any(MARKER in p for p in world.llm.prompts)
    finally:
        world.engine.close()


async def test_the_shipped_personal_pack_is_chosen_by_name_and_offers_its_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The built-in ``personal`` pack (the one the extraction benchmark measures) is a valid
    ``mcp.memory.packs`` name, and the fact extractor offers its health and money labels.
    """
    world = _world(tmp_path, monkeypatch, ["personal"])
    try:
        await call(world.server, "remember", {"text": TEXT})
        [source] = world.storage.list_sources(source_type="memory", page_size=5)[0]
        assert _row(world, source["id"]).forced_packs == ["personal"]
        [prompt, *_] = [p for p in world.llm.prompts if EXTRACT_FORMAT in p]
        for label in ("has_health_detail", "pays_for", "works_as", "believes"):
            assert label in prompt, label
    finally:
        world.engine.close()


def test_a_name_that_is_no_pack_fails_when_the_server_starts(tmp_path: Path) -> None:
    engine = engine_at(tmp_path, _settings(tmp_path, ["no-such-pack"]))
    try:
        with pytest.raises(InvalidPacksError, match="no-such-pack"):
            create_mcp_server(engine)
    finally:
        engine.close()


def test_an_mcp_extraction_plans_with_a_user_pack(tmp_path: Path) -> None:
    """The plan reads the engine's own registry: a pack in the data dir is on the stack, not left out."""
    engine = SimpleNamespace(settings=_settings(tmp_path, []))
    engine.settings.current_database = "default"
    orchestrator = ExtractionOrchestrator(engine=engine)  # type: ignore[arg-type]
    row = {"id": "s1", "forced_packs": [PACK_NAME]}
    with_pack = orchestrator._plan_for(row, (PACK_NAME,)).chunk_kwargs
    assert with_pack != orchestrator._plan_for(row, ()).chunk_kwargs
