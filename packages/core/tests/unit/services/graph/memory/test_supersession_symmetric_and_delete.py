# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A marriage is one fact from both its ends, and a hand delete leaves the older fact current."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from chaoscypher_core.operations.bulk.bulk_service import BulkOperationsService
from chaoscypher_core.services.graph.management.edge import EdgeService
from chaoscypher_core.services.graph.memory.supersession import delete_edges, delete_nodes
from chaoscypher_core.services.graph.resolution.apply import apply_resolution
from chaoscypher_core.services.graph.resolution.plan import Merge, ResolutionPlan
from chaoscypher_core.services.workflows.tools.engine.handlers.node_handlers import NodeToolHandlers
from tests.unit.services.graph.memory.test_supersession import _fact, _supersede, repo


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository import GraphRepository

__all__ = ["repo"]  # the shared fixture: three dated memories, five nodes


def _window(repo: GraphRepository, edge_id: str) -> tuple[date | None, str | None]:
    edge = repo.get_edge(edge_id)
    assert edge is not None
    return edge.valid_to, edge.closed_by_source_id


@pytest.mark.parametrize("first", [("anna", "pierre"), ("pierre", "anna")])
@pytest.mark.parametrize("second", [("boris", "pierre"), ("pierre", "boris")])
def test_a_second_marriage_closes_the_first_whichever_way_either_is_stored(
    repo: GraphRepository, first: tuple[str, str], second: tuple[str, str]
) -> None:
    _fact(repo, first[0], "married_to", first[1], "m_paris", "e_first")
    _supersede(repo, "m_paris")
    _fact(repo, second[0], "married_to", second[1], "m_lyon", "e_second")
    closed = _supersede(repo, "m_lyon")
    assert [(c.subject, c.old_object, c.new_object, c.self_closed) for c in closed] == [
        ("Pierre", "Anna", "Boris", False)
    ]
    assert _window(repo, "e_first") == (date(2026, 10, 20), "m_lyon")
    assert _window(repo, "e_second") == (None, None)


def test_the_other_ends_recompute_does_not_reopen_the_ended_marriage(repo: GraphRepository) -> None:
    _fact(repo, "anna", "married_to", "pierre", "m_paris", "e_first")
    _fact(repo, "pierre", "married_to", "boris", "m_lyon", "e_second")
    _supersede(repo, "m_lyon")
    assert _supersede(repo, "m_paris") == []  # Anna's own later pass changes nothing
    assert _window(repo, "e_first") == (date(2026, 10, 20), "m_lyon")


def test_one_marriage_stored_both_ways_never_closes_itself(repo: GraphRepository) -> None:
    _fact(repo, "anna", "spouse_of", "pierre", "m_paris", "e_one")
    _fact(repo, "pierre", "spouse_of", "anna", "m_lyon", "e_other")
    assert _supersede(repo, "m_lyon") == []
    assert _window(repo, "e_one") == _window(repo, "e_other") == (None, None)


def test_a_place_two_people_live_in_is_no_shared_fact(repo: GraphRepository) -> None:
    _fact(repo, "pierre", "lives_in", "paris", "m_paris", "e_pierre")
    _fact(repo, "anna", "lives_in", "paris", "m_lyon", "e_anna")
    assert _supersede(repo, "m_lyon") == []
    assert _window(repo, "e_pierre") == (None, None)


def _paris_then_lyon(repo: GraphRepository) -> None:
    _fact(repo, "pierre", "located_in", "paris", "m_paris", "e_paris")
    _fact(repo, "pierre", "located_in", "lyon", "m_lyon", "e_lyon")
    _supersede(repo, "m_lyon")
    assert _window(repo, "e_paris") == (date(2026, 10, 20), "m_lyon")


def test_deleting_the_current_edge_by_hand_reopens_the_older_fact(repo: GraphRepository) -> None:
    _paris_then_lyon(repo)
    EdgeService(repo).delete_edge("e_lyon")
    assert _window(repo, "e_paris") == (None, None)


def test_deleting_the_current_facts_node_reopens_the_older_fact(repo: GraphRepository) -> None:
    _paris_then_lyon(repo)
    assert delete_nodes(repo, ["lyon"]) == 1
    assert _window(repo, "e_paris") == (None, None)


@pytest.mark.parametrize(("kind", "item"), [("edge", "e_lyon"), ("node", "lyon")])
def test_a_bulk_delete_reopens_the_older_fact(repo: GraphRepository, kind: str, item: str) -> None:
    _paris_then_lyon(repo)
    _, errors = BulkOperationsService.__new__(BulkOperationsService)._execute_batch_delete(
        [item], {item: 0}, kind, f"delete_{kind}s_batch", repo
    )
    assert errors == []
    assert _window(repo, "e_paris") == (None, None)


def test_deleting_a_closed_link_of_a_chain_closes_the_one_before_by_the_one_after(
    repo: GraphRepository,
) -> None:
    _fact(repo, "pierre", "located_in", "anna", "m_old", "e_old")
    _paris_then_lyon(repo)
    assert _window(repo, "e_old") == (date(2026, 3, 2), "m_paris")
    delete_edges(repo, ["e_paris"])
    assert _window(repo, "e_old") == (date(2026, 10, 20), "m_lyon")


def test_deleting_a_marriage_frees_both_ends(repo: GraphRepository) -> None:
    _fact(repo, "anna", "married_to", "pierre", "m_old", "e_pierre_first")
    _fact(repo, "lyon", "married_to", "boris", "m_old", "e_boris_first")
    _fact(repo, "boris", "married_to", "pierre", "m_lyon", "e_now")
    _supersede(repo, "m_lyon")
    assert _window(repo, "e_pierre_first")[1] == _window(repo, "e_boris_first")[1] == "m_lyon"
    delete_edges(repo, ["e_now"])
    assert _window(repo, "e_pierre_first") == _window(repo, "e_boris_first") == (None, None)


def test_deleting_an_undated_or_missing_edge_is_a_plain_delete(repo: GraphRepository) -> None:
    _fact(repo, "pierre", "located_in", "paris", "doc", "e_doc")
    assert delete_edges(repo, ["e_doc", "nowhere"]) == 1
    assert repo.get_edge("e_doc") is None


def _merge(repo: GraphRepository, keep: str, drop: str, **kwargs: frozenset[str]) -> None:
    apply_resolution(
        repo, ResolutionPlan(merges=[Merge(keep=keep, drop=drop, why="test")]), **kwargs
    )


def test_a_merge_settles_a_label_a_pack_declares(repo: GraphRepository) -> None:
    _fact(repo, "pierre", "works_as", "paris", "m_paris", "e_one")
    _fact(repo, "anna", "works_as", "lyon", "m_lyon", "e_two")
    _merge(repo, "pierre", "anna", single_valued=frozenset({"works_as"}))
    assert _window(repo, "e_one") == (date(2026, 10, 20), "m_lyon")


def test_a_merge_settles_a_marriage_stored_from_the_other_end(repo: GraphRepository) -> None:
    _fact(repo, "lyon", "married_to", "pierre", "m_paris", "e_one")
    _fact(repo, "boris", "married_to", "anna", "m_lyon", "e_two")
    _merge(repo, "pierre", "anna")
    assert _window(repo, "e_one") == (date(2026, 10, 20), "m_lyon")


async def test_the_delete_node_tool_reopens_the_older_fact(repo: GraphRepository) -> None:
    _paris_then_lyon(repo)
    handlers = NodeToolHandlers.__new__(NodeToolHandlers)
    handlers.graph = repo
    assert (await handlers.delete_node("lyon"))["success"] is True
    assert _window(repo, "e_paris") == (None, None)
