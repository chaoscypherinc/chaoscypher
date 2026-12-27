# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Clustering coefficient: set-intersection triangle count, pinned to the pair loop."""

import random
from types import SimpleNamespace

from chaoscypher_core.services.graph.engine.algorithms import calculate_clustering_coefficient
from chaoscypher_core.services.graph.engine.traversal import build_adjacency


def _graph(edge_pairs: list[tuple[str, str]], ids: list[str]) -> tuple[list, list]:
    nodes = [SimpleNamespace(id=i, label=i) for i in ids]
    edges = [SimpleNamespace(source_node_id=a, target_node_id=b) for a, b in edge_pairs]
    return nodes, edges


def _reference(nodes: list, edges: list) -> dict[str, float]:
    """The neighbour-pair loop the set-intersection count replaced."""
    adjacency, _ = build_adjacency(nodes, edges)
    result = {}
    for node in nodes:
        neighbors = [n for n in adjacency[node.id] if n != node.id]
        k = len(neighbors)
        if k < 2:
            result[node.id] = 0.0
            continue
        between = sum(
            1 for i, a in enumerate(neighbors) for b in neighbors[i + 1 :] if b in adjacency[a]
        )
        result[node.id] = between / (k * (k - 1) / 2)
    return result


def test_matches_the_pair_loop_on_random_graphs_with_hubs_and_self_loops() -> None:
    """Every coefficient is identical (==, not approx) to the old loop's."""
    rng = random.Random(1107)
    ids = [f"n{i}" for i in range(120)]
    pairs = [(rng.choice(ids[:5]), rng.choice(ids)) for _ in range(300)]  # hubs
    pairs += [(rng.choice(ids), rng.choice(ids)) for _ in range(400)]
    pairs += [(i, i) for i in ids[::7]]  # self-loops
    pairs += [("n0", "ghost")]  # an edge to a node outside the set is ignored
    nodes, edges = _graph(pairs, ids)

    result = calculate_clustering_coefficient(nodes, edges)

    expected = _reference(nodes, edges)
    assert result["clustering_coefficients"] == expected
    assert result["average_clustering"] == sum(expected.values()) / len(expected)
    assert any(0.0 < c < 1.0 for c in expected.values())


def test_a_nodes_own_self_loop_is_not_a_neighbour() -> None:
    """A-A and A-B: A has one neighbour and no triangle, so 0.0 (it read 1.0)."""
    nodes, edges = _graph([("A", "A"), ("A", "B")], ["A", "B"])

    result = calculate_clustering_coefficient(nodes, edges)

    assert result["clustering_coefficients"] == {"A": 0.0, "B": 0.0}


def test_a_self_loop_beside_a_real_triangle_leaves_the_triangle_whole() -> None:
    """A-B, A-C, B-C plus A-A: every corner still has coefficient 1.0."""
    nodes, edges = _graph([("A", "B"), ("A", "C"), ("B", "C"), ("A", "A")], ["A", "B", "C"])

    result = calculate_clustering_coefficient(nodes, edges)

    assert result["clustering_coefficients"] == {"A": 1.0, "B": 1.0, "C": 1.0}


class _CountedId(str):
    """A node id that counts the set and dict lookups made with it."""

    __slots__ = ()
    lookups = 0

    def __hash__(self) -> int:
        _CountedId.lookups += 1
        return super().__hash__()


def _hub_lookups(leaves: int) -> int:
    """The lookups the count makes for a hub of ``leaves`` leaves joined in a line."""
    ids: list[str] = [_CountedId("hub"), *(_CountedId(f"leaf{i}") for i in range(leaves))]
    pairs = [(ids[0], leaf) for leaf in ids[1:]]
    pairs += [(ids[i], ids[i + 1]) for i in range(1, leaves)]
    nodes, edges = _graph(pairs, ids)

    _CountedId.lookups = 0
    result = calculate_clustering_coefficient(nodes, edges)
    lookups = _CountedId.lookups

    assert result["clustering_coefficients"]["hub"] == (leaves - 1) / (leaves * (leaves - 1) / 2)
    return lookups


def test_a_hub_does_not_cost_a_pass_per_neighbour_pair() -> None:
    """Four times the leaves cost about four times the lookups; a pair loop costs sixteen.

    Lookups are counted, not timed: a time limit measured how busy the CI runner was.
    """
    assert _hub_lookups(1200) < 6 * _hub_lookups(300)
