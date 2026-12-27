# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""An edge takes the orphan flag off both its ends, whichever path writes it.

Real SQLite graph, one test per way the repository writes an edge.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Generator
from pathlib import Path
from typing import Any

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository import GraphRepository
from chaoscypher_core.models import EdgeCreate, NodeCreate, NodeUpdate, TemplateCreate
from chaoscypher_core.services.graph.management.release import rebuild_from_members
from chaoscypher_core.services.sources.engine.deduplication.name_identity import ORPHAN_KEY
from tests.fakes.domain_tables import domain_conventions


@pytest.fixture
def repo(tmp_path: Path) -> Generator[GraphRepository]:
    """Four nodes of source ``a``: three flagged orphans, and one whose text says "orphan"."""
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)), checkfirst=True)
    adapter = SqliteAdapter(str(db_path), database_name="test")
    adapter.connect()
    r = GraphRepository(adapter.session, database_name="test")
    for tpl, kind in (("character", "node"), ("rel", "edge")):
        r.create_template(TemplateCreate(name=tpl, template_type=kind), custom_id=tpl)
    r.session.add(
        SourceRow(
            id="a",
            database_name="test",
            filename="a.txt",
            filepath="a.txt",
            file_type="text",
            file_size=1,
            content_hash="hash-a",
            status="committed",
        )
    )
    r.session.commit()
    for nid, orphan in (("marya", True), ("julie", True), ("alone", True), ("sonya", "yes")):
        r.create_node(
            NodeCreate(
                template_id="character",
                label=nid,
                properties={ORPHAN_KEY: orphan, "description": nid},
                source_id="a",
            ),
            custom_id=nid,
        )
    yield r
    adapter.disconnect()


def _edge(src: str = "marya", tgt: str = "julie", source_id: str | None = None) -> EdgeCreate:
    return EdgeCreate(
        template_id="rel",
        source_node_id=src,
        target_node_id=tgt,
        label="mother of",
        source_id=source_id,
    )


def _flags(repo: GraphRepository) -> dict[str, Any]:
    repo.session.expire_all()
    out = {}
    for nid in ("marya", "julie", "alone", "sonya"):
        node = repo.get_node(nid)
        assert node is not None
        assert node.properties["description"] == nid  # nothing else is touched
        out[nid] = node.properties.get(ORPHAN_KEY)
    return out


async def _by_person(repo: GraphRepository) -> None:
    repo.create_edge(_edge(), person_made=True)


async def _by_source(repo: GraphRepository) -> None:
    repo.create_edge(_edge(source_id="a"))


async def _by_package(repo: GraphRepository) -> None:
    repo.upsert_edge_by_ccx_iri("urn:e", _edge(), "test")


async def _by_batch(repo: GraphRepository) -> None:
    await repo.create_edges_batch([_edge()])


async def _by_commit(repo: GraphRepository) -> None:
    await repo.upsert_edges_batch([_edge(source_id="a")])


@pytest.mark.asyncio
@pytest.mark.parametrize("write", [_by_person, _by_source, _by_package, _by_batch, _by_commit])
async def test_every_path_that_creates_an_edge_clears_both_ends(
    repo: GraphRepository, write: Callable[[GraphRepository], Awaitable[None]]
) -> None:
    assert _flags(repo) == {"marya": True, "julie": True, "alone": True, "sonya": "yes"}
    await write(repo)
    assert _flags(repo) == {"marya": None, "julie": None, "alone": True, "sonya": "yes"}


def test_an_edge_moved_to_new_ends_clears_them(repo: GraphRepository) -> None:
    edge = repo.create_edge(_edge(), person_made=True)
    repo.repoint_edge(edge.id, source_node_id="marya", target_node_id="alone")
    repo.session.commit()
    assert _flags(repo)["alone"] is None


def test_a_package_that_moves_an_edge_clears_its_new_ends(repo: GraphRepository) -> None:
    repo.upsert_edge_by_ccx_iri("urn:e", _edge(), "test")
    repo.upsert_edge_by_ccx_iri("urn:e", _edge(tgt="alone"), "test")
    assert _flags(repo)["alone"] is None


def test_the_text_s_own_orphan_property_stays(repo: GraphRepository) -> None:
    repo.create_edge(_edge(tgt="sonya"), person_made=True)
    assert _flags(repo)["sonya"] == "yes"


def test_a_rebuild_does_not_put_it_back_while_the_edge_is_there(repo: GraphRepository) -> None:
    """The source's reading still says orphan: it had no edge when it was committed."""
    edge = repo.create_edge(_edge(), person_made=True)
    rebuilt = rebuild_from_members(repo, ["marya"], [], domain_conventions("literary"))
    repo.session.commit()
    assert _flags(repo)["marya"] is None
    assert "marya" not in rebuilt.changed_node_ids  # nothing changed: no new embedding

    repo.delete_edge(edge.id)
    rebuild_from_members(repo, ["marya"], [], domain_conventions("literary"))
    repo.session.commit()
    assert _flags(repo)["marya"] is True


def test_an_editor_opened_before_the_link_does_not_put_it_back(repo: GraphRepository) -> None:
    """It sends every property back, the flag included: neither the flag nor an edit of it stays."""
    before = repo.get_node("marya")
    assert before is not None
    repo.create_edge(_edge(), person_made=True)
    repo.update_node(
        "marya", NodeUpdate(properties={**before.properties, "rank": "lady"}), by_person=True
    )
    assert _flags(repo)["marya"] is None
    assert repo.node_person_edits("marya") == {"properties": {"rank": "lady"}}
