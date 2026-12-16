# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Clustering coefficient: set-intersection triangle count, pinned to the pair loop."""

import random
import time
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
        neighbors = list(adjacency[node.id])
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


def test_a_hub_does_not_cost_a_pass_per_neighbour_pair() -> None:
    """A degree-15000 hub (112M neighbour pairs, ~4 s as a pair loop) takes under 1 s."""
    ids = ["hub"] + [f"leaf{i}" for i in range(15000)]
    pairs = [("hub", leaf) for leaf in ids[1:]]
    pairs += [(ids[i], ids[i + 1]) for i in range(1, len(ids) - 1)]  # a ring of leaves
    nodes, edges = _graph(pairs, ids)

    # CPU time, not wall time: on a shared CI runner a busy host stretched the wall clock to
    # 1.5 s (PRs #993 and #1048, 2026-12-12) while the pair loop this guards against costs ~4 s
    # of CPU either way, so the same 1 s bound still fails a regression.
    started = time.process_time()
    result = calculate_clustering_coefficient(nodes, edges)
    elapsed = time.process_time() - started

    assert result["clustering_coefficients"]["hub"] == 14999 / (15000 * 14999 / 2)
    assert elapsed < 1.0
