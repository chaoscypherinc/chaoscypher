# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What a person changed on a source's node or edge outlives every rebuild (``person_edits``).

Real SQLite graph. The person writes through ``NodeService`` and ``EdgeService``, as the
interface, the API, the CLI and the SDK do; the sources come and go through the real
merge and release.
"""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text
from sqlmodel import SQLModel, select

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import GraphTemplate, HeldPersonEdits, SourceRow
from chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository import GraphRepository
from chaoscypher_core.models import (
    EdgeCreate,
    EdgeUpdate,
    NodeCreate,
    NodeUpdate,
    RestoredEdits,
    TemplateCreate,
)
from chaoscypher_core.services.graph.management.edge import EdgeService
from chaoscypher_core.services.graph.management.node import NodeService
from chaoscypher_core.services.graph.management.release import (
    LazyEmbedder,
    refresh_after_release,
    release_source_graph,
)
from chaoscypher_core.services.graph.management.source import SourceService
from chaoscypher_core.services.graph.resolution.apply import apply_resolution
from chaoscypher_core.services.graph.resolution.person_edits import join, record, refused
from chaoscypher_core.services.graph.resolution.plan import (
    AliasDrop,
    Merge,
    ResolutionPlan,
)
from chaoscypher_core.services.workflows.tools.engine.handlers.node_handlers import (
    NodeToolHandlers,
)
from chaoscypher_core.settings import EngineSettings, GraphSettings


DESC = {
    "a": "Heir to a vast fortune who returns from abroad.",
    "b": "Stout young man with spectacles at the soirée.",
}
MINE = "Zzyzx, as a person wrote it"
"""A person's text: no source writes it."""


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)), checkfirst=True)
    a = SqliteAdapter(str(db_path), database_name="test")
    a.connect()
    yield a
    a.disconnect()


@pytest.fixture
def repo(adapter: SqliteAdapter) -> GraphRepository:
    """Source a's Pierre loves Natasha; b's Pierre Bezúkhov loves its own Natasha, unmerged."""
    r = GraphRepository(adapter.session, database_name="test")
    for tpl, kind in (("character", "node"), ("rel", "edge")):
        r.create_template(TemplateCreate(name=tpl, template_type=kind), custom_id=tpl)
    for sid in ("a", "b"):
        r.session.add(
            SourceRow(
                id=sid,
                database_name="test",
                filename=f"{sid}.txt",
                filepath=f"/tmp/{sid}.txt",
                file_type="text",
                file_size=1,
                content_hash=f"hash-{sid}",
                status="committed",
                forced_domain="literary",
            )
        )
    r.session.commit()
    for sid, pierre in (("a", "Pierre"), ("b", "Pierre Bezúkhov")):
        for nid, label, desc in (
            (f"{sid}_pierre", pierre, DESC[sid]),
            (f"{sid}_natasha", "Natasha", ""),
        ):
            r.create_node(
                NodeCreate(
                    template_id="character",
                    label=label,
                    entity_type="character",
                    properties={"aliases": [], "description": desc},
                    source_id=sid,
                ),
                custom_id=nid,
            )
        r.create_edge(
            EdgeCreate(
                template_id="rel",
                source_node_id=f"{sid}_pierre",
                target_node_id=f"{sid}_natasha",
                label="loves",
                properties={"justification": f"loves per {sid}"},
                source_id=sid,
            ),
            custom_id=f"{sid}_loves",
        )
    r.session.commit()
    return r


@pytest.fixture
def nodes(repo: GraphRepository, adapter: SqliteAdapter) -> NodeService:
    settings = EngineSettings()
    settings.current_database = "test"
    return NodeService(repo, MagicMock(), settings, sources=adapter)


@pytest.fixture
def edges(repo: GraphRepository) -> EdgeService:
    return EdgeService(repo)


def _merge(repo: GraphRepository, *pairs: tuple[str, str]) -> None:
    apply_resolution(
        repo,
        ResolutionPlan(merges=[Merge(keep=k, drop=d, why="t") for k, d in pairs]),
    )
    repo.session.commit()


def _release(repo: GraphRepository, adapter: SqliteAdapter, sid: str) -> Any:
    released = release_source_graph(repo, sid, sources=adapter, database_name="test")
    repo.session.commit()
    return released


def _props(repo: GraphRepository, nid: str, **changes: Any) -> dict[str, Any]:
    """The node's full properties with ``changes``, as an editor sends them."""
    node = repo.get_node(nid)
    assert node is not None
    return {**node.properties, **changes}


def _whole_graph(repo: GraphRepository) -> str:
    """Every stored value of the four graph tables, as one text."""
    return "\n".join(
        str(tuple(row))
        for table in ("graph_nodes", "graph_edges", "graph_node_sources", "graph_edge_sources")
        for row in repo.session.execute(text(f"SELECT * FROM {table}")).all()
    )


# -- the edit wins, field by field ------------------------------------------------------------


def test_a_corrected_name_survives_another_sources_delete(
    repo: GraphRepository, adapter: SqliteAdapter, nodes: NodeService
) -> None:
    _merge(repo, ("a_pierre", "b_pierre"))
    nodes.update_node("a_pierre", NodeUpdate(label=MINE))

    _release(repo, adapter, "b")

    pierre = repo.get_node("a_pierre")
    assert pierre is not None
    assert pierre.label == MINE
    # the field the person left alone follows the sources: b's text is gone from it
    assert pierre.properties["description"] == DESC["a"]
    assert not pierre.person_made


def test_a_corrected_and_a_removed_property_survive(
    repo: GraphRepository, adapter: SqliteAdapter, nodes: NodeService
) -> None:
    _merge(repo, ("a_pierre", "b_pierre"))
    props = _props(repo, "a_pierre", rank="count")
    del props["description"]
    nodes.update_node("a_pierre", NodeUpdate(properties=props))

    _release(repo, adapter, "b")

    pierre = repo.get_node("a_pierre")
    assert pierre is not None
    assert pierre.properties["rank"] == "count"
    assert "description" not in pierre.properties
    assert pierre.label == "Pierre"  # not edited: as source a wrote it


def test_a_corrected_edge_survives(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService
) -> None:
    _merge(repo, ("a_pierre", "b_pierre"), ("a_natasha", "b_natasha"))
    edges.update_edge("a_loves", EdgeUpdate(label="adores", properties={"justification": MINE}))

    _release(repo, adapter, "b")

    loves = repo.get_edge("a_loves")
    assert loves is not None
    assert (loves.label, loves.properties["justification"]) == ("adores", MINE)


def test_an_edit_survives_a_later_merge(repo: GraphRepository, nodes: NodeService) -> None:
    nodes.update_node(
        "a_pierre", NodeUpdate(label=MINE, properties=_props(repo, "a_pierre", description="Mine."))
    )
    _merge(repo, ("a_pierre", "b_pierre"))
    pierre = repo.get_node("a_pierre")
    assert pierre is not None
    assert (pierre.label, pierre.properties["description"]) == (MINE, "Mine.")


def test_the_edits_of_the_node_folded_away_go_with_it(
    repo: GraphRepository, adapter: SqliteAdapter, nodes: NodeService, edges: EdgeService
) -> None:
    """The dropped node and its moved edge had been corrected: the kept rows read so, and stay so."""
    nodes.update_node("b_pierre", NodeUpdate(properties=_props(repo, "b_pierre", description=MINE)))
    edges.update_edge("b_loves", EdgeUpdate(properties={"justification": "By hand."}))
    _merge(repo, ("a_pierre", "b_pierre"))  # b's Natasha stays apart: its edge is moved

    _release(repo, adapter, "a")

    pierre = repo.get_node("a_pierre")
    assert pierre is not None
    assert pierre.properties["description"] == MINE
    (moved,) = repo.list_edges(source_node_id="a_pierre")
    assert moved.properties["justification"] == "By hand."


def test_a_moved_edges_reading_is_still_its_sources(
    repo: GraphRepository, edges: EdgeService
) -> None:
    """A person's text is not written down as what the source said."""
    edges.update_edge("b_loves", EdgeUpdate(properties={"justification": MINE}))
    _merge(repo, ("a_pierre", "b_pierre"))
    (moved,) = [e for e in repo.list_edges(source_node_id="a_pierre") if e.id != "a_loves"]
    assert moved.properties["justification"] == MINE
    assert MINE not in str(repo.edge_members(moved.id))


def test_an_alias_a_person_set_is_not_dropped(repo: GraphRepository, nodes: NodeService) -> None:
    nodes.update_node(
        "a_pierre", NodeUpdate(properties=_props(repo, "a_pierre", aliases=["Natasha"]))
    )
    report = apply_resolution(
        repo,
        ResolutionPlan(
            alias_drops=[AliasDrop(node="a_pierre", alias="Natasha", owner="a_natasha")]
        ),
    )
    pierre = repo.get_node("a_pierre")
    assert pierre is not None
    assert pierre.properties["aliases"] == ["Natasha"]
    assert report.aliases_dropped == []


# -- it holds nothing alive, and leaves nothing behind ------------------------------------------


def test_an_edited_node_goes_with_its_last_source(
    repo: GraphRepository, adapter: SqliteAdapter, nodes: NodeService, edges: EdgeService
) -> None:
    _merge(repo, ("a_pierre", "b_pierre"), ("a_natasha", "b_natasha"))
    nodes.update_node("a_pierre", NodeUpdate(label=MINE))
    edges.update_edge("a_loves", EdgeUpdate(properties={"justification": MINE}))
    assert MINE in _whole_graph(repo)

    _release(repo, adapter, "a")
    assert repo.get_node("a_pierre") is not None  # b still attests it
    released = _release(repo, adapter, "b")

    assert "a_pierre" in released.deleted_node_ids
    assert repo.get_node("a_pierre") is None
    assert repo.get_edge("a_loves") is None
    assert MINE not in _whole_graph(repo)
    assert MINE not in repr(released)  # what a log line would print


# -- undoing an edit ------------------------------------------------------------------------------


def test_a_field_set_back_to_the_sources_value_follows_them_again(
    repo: GraphRepository, adapter: SqliteAdapter, nodes: NodeService
) -> None:
    _merge(repo, ("b_pierre", "a_pierre"))  # the fuller name is kept, as the planner ranks them
    before = repo.get_node("b_pierre")
    assert before is not None
    nodes.update_node(
        "b_pierre",
        NodeUpdate(label=MINE, properties=_props(repo, "b_pierre", description="Mine.")),
    )
    assert set(repo.node_person_edits("b_pierre")) == {"label", "properties"}

    nodes.update_node(
        "b_pierre",
        NodeUpdate(
            properties=_props(repo, "b_pierre", description=before.properties["description"])
        ),
    )
    assert repo.node_person_edits("b_pierre") == {"label": MINE}
    nodes.update_node("b_pierre", NodeUpdate(label=before.label))
    assert repo.node_person_edits("b_pierre") == {}

    _release(repo, adapter, "b")
    pierre = repo.get_node("b_pierre")
    assert pierre is not None
    assert (pierre.label, pierre.properties["description"]) == ("Pierre", DESC["a"])


def test_the_losing_sources_name_is_a_correction_not_an_undo(
    repo: GraphRepository, nodes: NodeService
) -> None:
    """One source writes "Pierre", but the sources together say "Pierre Bezúkhov"."""
    _merge(repo, ("b_pierre", "a_pierre"))
    nodes.update_node("b_pierre", NodeUpdate(label=MINE))
    nodes.update_node("b_pierre", NodeUpdate(label="Pierre"))
    assert repo.node_person_edits("b_pierre") == {"label": "Pierre"}


def test_an_edge_set_back_follows_its_sources_again(
    repo: GraphRepository, edges: EdgeService
) -> None:
    edges.update_edge("a_loves", EdgeUpdate(label="adores"))
    assert repo.edge_person_edits("a_loves") == {"label": "adores"}
    edges.update_edge("a_loves", EdgeUpdate(label="loves"))
    assert repo.edge_person_edits("a_loves") == {}


def test_an_edit_the_sources_come_to_agree_with_stays_until_it_is_changed() -> None:
    """Saving another field is no undo of this one."""
    edits = {"label": "X"}
    after = record(edits, ("X", {}), ("X", {"rank": "count"}), ("X", {}))
    assert after == {"label": "X", "properties": {"rank": "count"}}


# -- a person, not an agent ------------------------------------------------------------------------


def _tools(repo: GraphRepository) -> NodeToolHandlers:
    handlers = NodeToolHandlers.__new__(NodeToolHandlers)
    handlers.graph = repo
    handlers.search = MagicMock()

    async def _indexed(_node: Any) -> bool:
        return True

    handlers._index_written = _indexed  # type: ignore[method-assign]
    return handlers


@pytest.mark.asyncio
async def test_an_agents_update_is_not_a_persons_edit(
    repo: GraphRepository, adapter: SqliteAdapter
) -> None:
    _merge(repo, ("a_pierre", "b_pierre"))
    answer = await _tools(repo).update_node("a_pierre", label="Agent's name")
    assert answer["success"] is True
    assert repo.node_person_edits("a_pierre") == {}

    _release(repo, adapter, "b")
    pierre = repo.get_node("a_pierre")
    assert pierre is not None
    assert pierre.label == "Pierre"


@pytest.mark.asyncio
async def test_an_agent_cannot_change_a_persons_field_and_is_told(
    repo: GraphRepository, nodes: NodeService
) -> None:
    nodes.update_node("a_pierre", NodeUpdate(label=MINE))

    refusal = await _tools(repo).update_node("a_pierre", label="Agent's name")
    assert refusal["success"] is False
    assert refusal["kept_person_edits"] == ["label"]
    assert "Nothing was changed" in refusal["error"]
    assert "graph node update" in refusal["error"]

    partly = await _tools(repo).update_node(
        "a_pierre", label="Agent's name", properties=_props(repo, "a_pierre", rank="count")
    )
    assert partly["success"] is True
    assert partly["kept_person_edits"] == ["label"]
    assert "Kept as a person set it: label" in partly["message"]
    pierre = repo.get_node("a_pierre")
    assert pierre is not None
    assert (pierre.label, pierre.properties["rank"]) == (MINE, "count")


@pytest.mark.asyncio
async def test_an_agent_cannot_change_what_a_person_typed_in(
    repo: GraphRepository, nodes: NodeService, edges: EdgeService
) -> None:
    made = nodes.create_node(
        NodeCreate(template_id="character", label=MINE, properties={"rank": "count"})
    )
    answer = await _tools(repo).update_node(
        made["id"], label="Agent's name", properties={"rank": "prince", "note": "added"}
    )
    assert answer["kept_person_edits"] == ["label", "rank"]
    node = repo.get_node(made["id"])
    assert node is not None
    assert (node.label, node.properties) == (MINE, {"rank": "count", "note": "added"})
    nodes.update_node(made["id"], NodeUpdate(label="Pierre"))  # the person still can
    assert repo.node_person_edits(made["id"])["label"] == "Pierre"

    drawn = edges.create_edge(
        EdgeCreate(
            template_id="rel",
            source_node_id=made["id"],
            target_node_id="a_natasha",
            label="knows",
        )
    )
    assert edges.get_edge(drawn["id"])["corrected_fields"] == ["label"]


@pytest.mark.asyncio
async def test_what_an_agent_or_a_source_creates_is_no_persons_text(
    repo: GraphRepository, nodes: NodeService
) -> None:
    """An agent's own node (``person_made`` too) stays the agent's to change and delete."""
    agents = repo.create_node(NodeCreate(template_id="character", label="Ana"), person_made=True)
    assert (await _tools(repo).update_node(agents.id, label="Anna"))["success"] is True
    assert (await _tools(repo).delete_node(agents.id))["success"] is True
    imported = nodes.create_node(NodeCreate(template_id="character", label="Boris", source_id="a"))
    assert repo.node_person_edits(imported["id"]) == {}


@pytest.mark.asyncio
async def test_an_agent_cannot_delete_what_a_person_typed_in_or_changed(
    repo: GraphRepository, nodes: NodeService, edges: EdgeService
) -> None:
    made = nodes.create_node(NodeCreate(template_id="character", label=MINE))["id"]
    nodes.update_node("a_pierre", NodeUpdate(label=MINE))
    edges.update_edge("b_loves", EdgeUpdate(label="adores"))  # b_natasha's, itself unedited
    for node_id in (made, "a_pierre", "b_natasha"):
        answer = await _tools(repo).delete_node(node_id)
        assert (answer["success"], answer["code"]) == (False, "PERSON_EDITED")
        assert "Nothing was deleted" in answer["error"]
        assert "chaoscypher graph node delete" in answer["error"]
        assert repo.get_node(node_id) is not None
    assert repo.get_edge("b_loves") is not None

    nodes.delete_node("a_pierre")  # the person can
    assert repo.get_node("a_pierre") is None


# -- a source read again ---------------------------------------------------------------------------


def _read_again(repo: GraphRepository, adapter: SqliteAdapter, sid: str) -> None:
    repo.hold_person_edits(sid)
    _release(repo, adapter, sid)


def _held(repo: GraphRepository) -> list[HeldPersonEdits]:
    return list(repo.session.exec(select(HeldPersonEdits)).all())


def test_an_item_that_returns_under_another_id_is_known_by_type_and_name(
    repo: GraphRepository, adapter: SqliteAdapter, nodes: NodeService, edges: EdgeService
) -> None:
    """The kept row had a's id; once a is gone, only b's new commit writes it, with its own id."""
    _merge(repo, ("a_pierre", "b_pierre"), ("a_natasha", "b_natasha"))
    nodes.update_node("a_pierre", NodeUpdate(label=MINE))
    (loves,) = repo.list_edges(source_node_id="a_pierre")
    edges.update_edge(loves.id, EdgeUpdate(label="adores"))
    _release(repo, adapter, "a")
    _read_again(repo, adapter, "b")
    assert repo.get_node("a_pierre") is None
    assert len(_held(repo)) == 2

    for nid, label in (("new_p", " pierre bezúkhov"), ("new_n", "Natasha"), ("new_x", "Boris")):
        repo.create_node(
            NodeCreate(template_id="character", label=label, source_id="b"), custom_id=nid
        )
    for eid, target in (("new_loves", "new_n"), ("new_other", "new_x")):
        repo.create_edge(
            EdgeCreate(
                template_id="rel",
                source_node_id="new_p",
                target_node_id=target,
                label="loves",
                source_id="b",
            ),
            custom_id=eid,
        )
    assert repo.restore_person_edits("b") == RestoredEdits(node_ids=frozenset({"new_p"}))
    pierre = repo.get_node("new_p")
    assert pierre is not None
    assert pierre.label == MINE
    labels = {e.id: e.label for e in repo.list_edges(source_node_id="new_p")}
    assert labels == {"new_loves": "adores", "new_other": "loves"}
    assert _held(repo) == []


def test_edits_go_on_no_item_when_two_could_be_it(
    repo: GraphRepository, adapter: SqliteAdapter, nodes: NodeService
) -> None:
    nodes.update_node("b_pierre", NodeUpdate(label=MINE))
    _read_again(repo, adapter, "b")
    for nid in ("one", "two"):
        repo.create_node(
            NodeCreate(template_id="character", label="Pierre Bezúkhov", source_id="b"),
            custom_id=nid,
        )
    assert repo.restore_person_edits("b") == RestoredEdits()
    assert _held(repo) == []
    assert MINE not in _whole_graph(repo)


def test_only_the_rows_the_release_deletes_are_held(
    repo: GraphRepository, adapter: SqliteAdapter, nodes: NodeService
) -> None:
    """A row another source attests keeps its edits itself, and so does one a person typed in."""
    _merge(repo, ("a_pierre", "b_pierre"))
    nodes.update_node("a_pierre", NodeUpdate(label=MINE))
    nodes.create_node(NodeCreate(template_id="character", label=MINE))
    _read_again(repo, adapter, "b")
    assert _held(repo) == []
    pierre = repo.get_node("a_pierre")
    assert pierre is not None
    assert pierre.label == MINE


def test_clearing_the_graph_clears_the_held_edits(
    repo: GraphRepository, adapter: SqliteAdapter, nodes: NodeService
) -> None:
    nodes.update_node("b_pierre", NodeUpdate(label=MINE))
    _read_again(repo, adapter, "b")
    assert len(_held(repo)) == 1
    repo.clear_all()
    assert _held(repo) == []


# -- a relationship a person drew, when its ends are read again -------------------------------------


def _drawn(edges: EdgeService, source: str, target: str, template_id: str = "rel") -> str:
    """The id of a relationship a person drew between two nodes."""
    drawn = edges.create_edge(
        EdgeCreate(
            template_id=template_id,
            source_node_id=source,
            target_node_id=target,
            label="writes to",
            properties={"note": MINE},
        )
    )
    return str(drawn["id"])


def _reads(repo: GraphRepository, sid: str, **labels: str) -> None:
    """A new reading of ``sid``, in progress until ``_commits``: nodes by id, with their labels."""
    for nid, label in labels.items():
        repo.create_node(
            NodeCreate(template_id="character", label=label, source_id=sid), custom_id=nid
        )


def _being_read(repo: GraphRepository, sid: str, *, done: bool = False) -> None:
    row = repo.session.get(SourceRow, sid)
    assert row is not None
    row.status = "committed" if done else "indexed"
    row.commit_complete = done
    repo.session.add(row)
    repo.session.commit()


def _ends(repo: GraphRepository, edge_id: str) -> tuple[str, str] | None:
    edge = repo.get_edge(edge_id)
    return None if edge is None else (edge.source_node_id, edge.target_node_id)


@pytest.mark.parametrize("ids", [("b_pierre", "b_natasha"), ("new_p", "new_n")])
def test_a_drawn_edge_is_drawn_again_when_both_ends_return(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService, ids: tuple[str, str]
) -> None:
    drawn = _drawn(edges, "b_pierre", "b_natasha")
    before = repo.get_edge(drawn)
    typed = repo.edge_person_edits(drawn)
    _read_again(repo, adapter, "b")
    assert repo.get_edge(drawn) is None
    _reads(repo, "b", **{ids[0]: "pierre bezúkhov ", ids[1]: "Natasha"})
    repo.create_node(
        NodeCreate(template_id="character", label="Natasha", source_id="a"), custom_id="another"
    )
    repo.restore_person_edits("b")

    after = repo.get_edge(drawn)
    assert before is not None
    assert after is not None
    assert _ends(repo, drawn) == ids
    assert (after.label, after.properties, after.person_made) == (
        "writes to",
        {"note": MINE},
        True,
    )
    assert after.created_at == before.created_at
    assert repo.edge_person_edits(drawn) == typed
    assert _held(repo) == []
    _release(repo, adapter, "a")
    assert _ends(repo, drawn) == ids


@pytest.mark.parametrize(
    "back",
    [{"new_p": "Pierre Bezúkhov"}, {"p": "Pierre Bezúkhov", "n1": "Natasha", "n2": "Natasha"}],
)
def test_a_drawn_edge_goes_when_an_end_does_not_return_or_two_could_be_it(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService, back: dict[str, str]
) -> None:
    drawn = _drawn(edges, "b_pierre", "b_natasha")
    _read_again(repo, adapter, "b")
    _reads(repo, "b", **back)
    repo.restore_person_edits("b")
    assert repo.get_edge(drawn) is None
    assert _held(repo) == []


@pytest.mark.parametrize("merged", [False, True])
def test_a_drawn_edge_finds_the_end_that_stayed(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService, merged: bool
) -> None:
    """Its other end is source a's, and may have been folded into another node meanwhile."""
    drawn = _drawn(edges, "b_pierre", "a_natasha")
    _read_again(repo, adapter, "b")
    _reads(repo, "a", other="Countess Natasha")
    if merged:
        _merge(repo, ("other", "a_natasha"))
    _reads(repo, "b", new_p="Pierre Bezúkhov")
    repo.restore_person_edits("b")
    assert _ends(repo, drawn) == ("new_p", "other" if merged else "a_natasha")


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_a_drawn_edge_waits_for_both_sources_being_read_again(
    repo: GraphRepository,
    adapter: SqliteAdapter,
    edges: EdgeService,
    order: tuple[str, str],
) -> None:
    drawn = _drawn(edges, "a_pierre", "b_natasha")
    for sid in ("a", "b"):
        _read_again(repo, adapter, sid)
        _being_read(repo, sid)
    new = {"a": {"new_p": "Pierre"}, "b": {"new_n": "Natasha"}}
    for sid in order:
        assert repo.get_edge(drawn) is None
        assert [h.row_id for h in _held(repo)] == [drawn]
        _reads(repo, sid, **new[sid])
        repo.restore_person_edits(sid)
        _being_read(repo, sid, done=True)
    assert _ends(repo, drawn) == ("new_p", "new_n")
    assert _held(repo) == []


def test_a_drawn_edge_waits_for_no_source_that_was_read(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService, nodes: NodeService
) -> None:
    """The end that stayed was deleted by hand: nothing brings it back."""
    drawn = _drawn(edges, "a_pierre", "b_natasha")
    _read_again(repo, adapter, "b")
    nodes.delete_node("a_pierre")
    _reads(repo, "b", new_n="Natasha")
    repo.restore_person_edits("b")
    assert repo.get_edge(drawn) is None
    assert _held(repo) == []


def test_a_drawn_edge_brings_back_the_type_that_went_with_its_source(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService
) -> None:
    repo.create_template(
        TemplateCreate(name="letters", template_type="edge", color="#123456", source_id="b"),
        custom_id="letters",
    )
    drawn = _drawn(edges, "b_pierre", "b_natasha", "letters")
    _read_again(repo, adapter, "b")
    assert repo.get_template("letters") is None
    _reads(repo, "b", new_p="Pierre Bezúkhov", new_n="Natasha")
    repo.restore_person_edits("b")
    edge = repo.get_edge(drawn)
    assert edge is not None
    template = repo.get_template(edge.template_id)
    assert template is not None
    assert (template.name, template.color, template.source_id) == ("letters", "#123456", None)


def test_a_drawn_edge_takes_the_type_the_new_reading_wrote(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService
) -> None:
    for sid in ("a", "b"):
        repo.create_template(
            TemplateCreate(name="letters", template_type="edge", source_id=sid),
            custom_id=f"letters_{sid}",
        )
    drawn = _drawn(edges, "b_pierre", "b_natasha", "letters_b")
    _read_again(repo, adapter, "b")
    repo.create_template(
        TemplateCreate(name="letters", template_type="edge", source_id="b"), custom_id="z_new"
    )
    _reads(repo, "b", new_p="Pierre Bezúkhov", new_n="Natasha")
    repo.restore_person_edits("b")
    edge = repo.get_edge(drawn)
    assert edge is not None
    assert edge.template_id == "z_new"


def test_a_drawn_edge_takes_the_system_type_of_its_name(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService
) -> None:
    """Its own type went; a system one of the same name and kind is there: no second one is made."""
    repo.create_template(
        TemplateCreate(name="letters", template_type="edge", source_id="b"), custom_id="letters_b"
    )
    for kind in ("node", "edge"):
        repo.create_template(
            TemplateCreate(name="letters", template_type=kind),
            custom_id=f"system_{kind}",
            is_system=True,
        )
    drawn = _drawn(edges, "b_pierre", "b_natasha", "letters_b")
    _read_again(repo, adapter, "b")
    _reads(repo, "b", new_p="Pierre Bezúkhov", new_n="Natasha")
    restored = repo.restore_person_edits("b")
    edge = repo.get_edge(drawn)
    assert edge is not None
    assert edge.template_id == "system_edge"
    assert restored.template_ids == frozenset()


def test_a_drawn_edge_whose_ends_became_one_item_goes(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService
) -> None:
    """The new reading's Pierre and Natasha were merged: no relationship of an item with itself."""
    drawn = _drawn(edges, "b_pierre", "b_natasha")
    _read_again(repo, adapter, "b")
    _reads(repo, "b", new_p="Pierre Bezúkhov", new_n="Natasha")
    _merge(repo, ("new_p", "new_n"))
    repo.restore_person_edits("b")
    assert repo.get_edge(drawn) is None
    assert _held(repo) == []


# -- a held relationship keeps no word of a source that is gone ------------------------------------


def _delete_for_good(repo: GraphRepository, adapter: SqliteAdapter, sid: str) -> None:
    """Delete a source as ``SourceService`` does: its graph rows, then its row."""
    release_source_graph(repo, sid, sources=adapter, database_name="test")
    adapter.delete_source_db(sid, "test")
    adapter.session.commit()


def _held_text(repo: GraphRepository) -> str:
    """Every stored value of the held rows, unescaped, as one text."""
    return "\n".join(
        json.dumps([h.source_id, h.row_id, h.edits, h.item], ensure_ascii=False)
        for h in _held(repo)
    )


def test_a_deleted_sources_name_leaves_the_held_edge(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService
) -> None:
    """Source a called b's Pierre "Zadkiel"; a is deleted while b is being read again."""
    _reads(repo, "a", a_secret="Zadkiel")  # pragma: allowlist secret
    _merge(repo, ("a_secret", "b_pierre"))
    drawn = _drawn(edges, "a_secret", "b_natasha")
    _read_again(repo, adapter, "b")
    _being_read(repo, "b")
    assert "zadkiel" in _held_text(repo)

    _delete_for_good(repo, adapter, "a")

    assert [h.source_id for h in _held(repo)] == ["b"]
    assert "zadkiel" not in _held_text(repo)
    assert '"a"' not in _held_text(repo)
    _reads(repo, "b", new_p="Pierre Bezúkhov", new_n="Natasha")
    repo.restore_person_edits("b")
    assert _ends(repo, drawn) == ("new_p", "new_n")


def test_a_held_edge_goes_with_the_only_source_of_an_end(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService
) -> None:
    """Held for a's next commit; b, the only source of its other end, is deleted."""
    _reads(repo, "b", b_secret="Zadkiel")  # pragma: allowlist secret
    _drawn(edges, "a_pierre", "b_secret")
    _read_again(repo, adapter, "a")
    _being_read(repo, "a")
    assert [h.source_id for h in _held(repo)] == ["a"]
    _delete_for_good(repo, adapter, "b")
    assert _held(repo) == []


def test_a_held_edge_waits_for_the_source_an_end_has_left(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService
) -> None:
    """Moved to a's next commit; a is deleted, and b, which mentions the same item, returns."""
    row = repo.session.get(SourceRow, "a")
    assert row is not None
    repo.session.add(SourceRow(**row.model_dump(exclude={"id", "content_hash"}), id="c"))
    repo.session.commit()
    _reads(repo, "a", a_secret="Zadkiel")  # pragma: allowlist secret
    _reads(repo, "c", c_anna="Anna")
    _merge(repo, ("a_secret", "b_pierre"))
    drawn = _drawn(edges, "a_secret", "c_anna")
    for sid in ("c", "a", "b"):
        _read_again(repo, adapter, sid)
        _being_read(repo, sid)
    _reads(repo, "c", new_anna="Anna")
    repo.restore_person_edits("c")
    _being_read(repo, "c", done=True)
    assert [h.source_id for h in _held(repo)] == ["a"]

    _delete_for_good(repo, adapter, "a")

    assert [h.source_id for h in _held(repo)] == ["b"]
    assert "zadkiel" not in _held_text(repo)
    _reads(repo, "b", new_p="Pierre Bezúkhov")
    repo.restore_person_edits("b")
    assert _ends(repo, drawn) == ("new_p", "new_anna")
    assert _held(repo) == []


@pytest.mark.parametrize("namesake", [True, False])
def test_a_deleted_sources_type_leaves_the_held_edge(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService, namesake: bool
) -> None:
    """Drawn with a type that a wrote; a is deleted while b is being read again."""
    link = GraphSettings().default_edge_template
    repo.create_template(
        TemplateCreate(name="Link", template_type="edge"), custom_id=link, is_system=True
    )
    repo.create_template(
        TemplateCreate(
            name="letters", template_type="edge", description="Zadkiel's", source_id="a"
        ),
        custom_id="letters_a",
    )
    drawn = _drawn(edges, "b_pierre", "b_natasha", "letters_a")
    _read_again(repo, adapter, "b")
    _being_read(repo, "b")
    if namesake:  # b's new reading wrote its own already
        repo.create_template(
            TemplateCreate(name="letters", template_type="edge", source_id="b"), custom_id="mine"
        )
    assert "Zadkiel" in _held_text(repo)

    _delete_for_good(repo, adapter, "a")

    assert "Zadkiel" not in _held_text(repo)
    _reads(repo, "b", new_p="Pierre Bezúkhov", new_n="Natasha")
    assert repo.restore_person_edits("b").template_ids == frozenset()
    edge = repo.get_edge(drawn)
    assert edge is not None
    assert edge.template_id == ("mine" if namesake else link)


@pytest.mark.parametrize(
    ("type_stays", "back", "drawn_to"),
    [
        (False, {"new_anna": "person"}, "new_anna"),
        (False, {"new_anna": "person", "ship_anna": "ship"}, None),  # which one is not known
        (True, {"new_anna": "seer", "ship_anna": "ship"}, "new_anna"),
    ],
)
def test_a_deleted_sources_type_leaves_the_held_edges_end(
    repo: GraphRepository,
    adapter: SqliteAdapter,
    edges: EdgeService,
    type_stays: bool,
    back: dict[str, str],
    drawn_to: str | None,
) -> None:
    """Anna is b's, with a type a wrote; a is deleted while b is being read again."""
    for tid, name, sid in (
        ("a_seer", "Seer", "a"),
        ("person", "Person", "b"),
        ("ship", "Ship", "b"),
    ):
        repo.create_template(
            TemplateCreate(name=name, template_type="node", source_id=sid), custom_id=tid
        )
    repo.create_node(
        NodeCreate(template_id="a_seer", label="Anna", source_id="b"), custom_id="b_anna"
    )
    drawn = _drawn(edges, "b_natasha", "b_anna")
    _read_again(repo, adapter, "b")
    _being_read(repo, "b")
    if type_stays:
        repo.create_template(TemplateCreate(name="Seer", template_type="node"), custom_id="seer")
    assert "seer" in _held_text(repo)

    _delete_for_good(repo, adapter, "a")

    assert ("seer" in _held_text(repo)) == type_stays
    for tid in ("person", "ship"):  # b's types went with its first reading
        if repo.get_template(tid) is None:
            repo.create_template(
                TemplateCreate(name=tid.title(), template_type="node", source_id="b"),
                custom_id=tid,
            )
    _reads(repo, "b", new_n="Natasha")
    for nid, tid in back.items():
        repo.create_node(NodeCreate(template_id=tid, label="Anna", source_id="b"), custom_id=nid)
    repo.restore_person_edits("b")
    assert _ends(repo, drawn) == (("new_n", drawn_to) if drawn_to else None)
    assert _held(repo) == []


def test_a_held_edge_that_does_not_say_whose_words_it_has_stops_no_delete(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService
) -> None:
    """Without the sources of its type and names, it keeps none of them and knows its ends by id."""
    link = GraphSettings().default_edge_template
    repo.create_template(
        TemplateCreate(name="Link", template_type="edge"), custom_id=link, is_system=True
    )
    repo.create_template(
        TemplateCreate(name="Zadkiel's", template_type="edge", source_id="b"), custom_id="letters"
    )
    drawn = _drawn(edges, "b_pierre", "b_natasha", "letters")
    _read_again(repo, adapter, "b")
    _being_read(repo, "b")
    (held,) = _held(repo)
    item = {key: value for key, value in held.item.items() if key != "type_from"}
    for side in ("from", "to"):
        item[side] = {"id": item[side]["id"], "type": item[side]["type"], "names": ["zadkiel"]}
    held.item = item
    repo.session.add(held)
    repo.session.commit()

    _delete_for_good(repo, adapter, "a")

    assert "adkiel" not in _held_text(repo)
    _reads(repo, "b", b_pierre="Pierre Bezúkhov", b_natasha="Natasha")
    repo.restore_person_edits("b")
    assert _ends(repo, drawn) == ("b_pierre", "b_natasha")


@pytest.mark.asyncio
async def test_a_type_put_back_by_a_delete_gets_its_vector(
    repo: GraphRepository, adapter: SqliteAdapter, edges: EdgeService
) -> None:
    """Held for a's next commit with both ends back: a's delete draws it, with the type that went."""
    row = repo.session.get(SourceRow, "a")
    assert row is not None
    repo.session.add(SourceRow(**row.model_dump(exclude={"id", "content_hash"}), id="c"))
    repo.session.commit()
    repo.create_template(
        TemplateCreate(name="letters", template_type="edge", source_id="c"), custom_id="letters"
    )
    _reads(repo, "c", c_anna="Anna")
    _merge(repo, ("a_pierre", "b_pierre"))
    drawn = _drawn(edges, "a_pierre", "c_anna", "letters")
    for sid in ("c", "a", "b"):
        _read_again(repo, adapter, sid)
        _being_read(repo, sid)
    _reads(repo, "c", new_anna="Anna")
    repo.restore_person_edits("c")
    _being_read(repo, "c", done=True)
    _reads(repo, "b", new_p="Pierre Bezúkhov")
    repo.restore_person_edits("b")
    _being_read(repo, "b", done=True)
    assert [h.source_id for h in _held(repo)] == ["a"]
    assert repo.get_template("letters") is None
    service = SourceService(repository=adapter, database_name="test")  # type: ignore[arg-type]

    def fail(_graph: Any) -> None:
        raise RuntimeError("rolled back")

    with pytest.raises(RuntimeError, match="rolled back"):
        service.delete_source("a", commit_with=fail)
    assert repo.get_template("letters") is None

    deletion = service.delete_source("a")

    assert _ends(repo, drawn) == ("new_p", "new_anna")
    assert deletion.released.put_back_template_ids == frozenset({"letters"})
    provider = MagicMock(model_name="stub")
    provider.embed = AsyncMock(return_value=MagicMock(embedding=[0.1, 0.2]))
    provider.aclose = AsyncMock()
    search = MagicMock(erase_owed=False)
    await refresh_after_release(
        adapter,
        "test",
        deletion.released,
        embedder=LazyEmbedder(build=lambda: provider, owned=True),
        search=search,
    )
    adapter.session.expire_all()
    template = adapter.session.get(GraphTemplate, "letters")
    assert template is not None
    assert template.embedding is not None
    assert [call.args[0] for call in search.index_template.call_args_list] == ["letters"]
    provider.aclose.assert_awaited_once()


def test_held_corrections_name_no_other_source(
    repo: GraphRepository, adapter: SqliteAdapter, nodes: NodeService, edges: EdgeService
) -> None:
    """A correction is held with what its own source called the item, whoever else mentioned it."""
    _reads(repo, "a", a_secret="Zadkiel")  # pragma: allowlist secret
    _merge(repo, ("a_secret", "b_pierre"))
    nodes.update_node("a_secret", NodeUpdate(label=MINE))
    (loves,) = repo.list_edges(source_node_id="a_secret")
    edges.update_edge(loves.id, EdgeUpdate(label="adores"))
    _read_again(repo, adapter, "b")
    assert [h.row_id for h in _held(repo)] == [loves.id], "a still mentions the item itself"
    assert "zadkiel" not in _held_text(repo)


# -- the small rules -------------------------------------------------------------------------------


def test_join_keeps_the_kept_rows_edits_where_both_have_one() -> None:
    assert join(
        {"label": "K", "removed": ["x"]},
        {"label": "D", "properties": {"x": 1, "y": 2}, "removed": ["z"]},
    ) == {"label": "K", "properties": {"y": 2}, "removed": ["x", "z"]}


def test_refused_names_only_what_was_asked_and_not_given() -> None:
    edits = {"label": "L", "properties": {"x": 1, "y": 2}, "removed": ["z"]}
    assert refused(edits, ("L", {"x": 1, "y": 3, "z": 4})) == ["y", "z"]
    assert refused(edits, (None, {"w": 1})) == []  # a property not named is not asked for
    assert refused(edits, (None, {"x": None, "z": None})) == ["x"]  # None asks to remove it
    assert refused(edits, (None, None)) == []
    assert refused({}, ("other", {"x": 9})) == []
