# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``embed_node_texts``: a memory's nodes are embedded as private text, the others are not."""

from __future__ import annotations

from collections.abc import Iterable
from types import SimpleNamespace
from typing import Any

from chaoscypher_core.services.graph.memory.node_vectors import embed_node_texts
from chaoscypher_core.utils.logging.privacy import private_text, text_is_private


class _Repo:
    """The one read the function makes: what kind of source each id names."""

    def memory_source_fields(self, source_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        kinds = {"mem": "memory", "doc": "text"}
        return {s: {"source_type": kinds[s]} for s in source_ids if s in kinds}


class _Provider:
    def __init__(self, short: int = 0) -> None:
        self.calls: list[tuple[bool, list[str]]] = []
        self.short = short

    async def batch_embed(self, texts: list[str]) -> SimpleNamespace:
        self.calls.append((text_is_private(), texts))
        return SimpleNamespace(
            embeddings=[[float(len(t))] for t in texts[: len(texts) - self.short]]
        )


def _node(label: str, *members: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=label,
        label=label,
        properties={},
        source_id=members[0] if members else None,
        member_source_ids=list(members),
    )


async def test_a_mixed_batch_keeps_its_order_and_only_a_memorys_nodes_are_private() -> None:
    provider = _Provider()
    nodes = [_node("a", "doc"), _node("bb", "doc", "mem"), _node("ccc"), _node("dddd", "mem")]
    vectors = await embed_node_texts(_Repo(), nodes, provider)
    assert vectors == [[1.0], [2.0], [3.0], [4.0]]
    assert provider.calls == [(False, ["a", "ccc"]), (True, ["bb", "dddd"])]


async def test_nodes_of_one_kind_are_one_call() -> None:
    documents, memories = _Provider(), _Provider()
    await embed_node_texts(_Repo(), [_node("a", "doc"), _node("b", "gone"), _node("c")], documents)
    await embed_node_texts(_Repo(), [_node("a", "mem"), _node("b", "mem")], memories)
    assert documents.calls == [(False, ["a", "b", "c"])]
    assert memories.calls == [(True, ["a", "b"])]
    assert await embed_node_texts(_Repo(), [], documents) == []


async def test_inside_private_text_every_node_stays_private() -> None:
    provider = _Provider()
    with private_text():
        await embed_node_texts(_Repo(), [_node("a", "doc")], provider)
    assert provider.calls == [(True, ["a"])]


async def test_a_vector_the_provider_left_out_shifts_no_other() -> None:
    nodes = [_node("a", "doc"), _node("bb", "mem"), _node("ccc", "doc"), _node("dddd", "mem")]
    assert await embed_node_texts(_Repo(), nodes, _Provider(short=1)) == [[1.0], [2.0], [], []]
    assert await embed_node_texts(_Repo(), nodes[::2], _Provider(short=1)) == [[1.0]]
