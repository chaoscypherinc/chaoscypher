# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The fact extractor's test world: a personal pack, a scripted fact model, the real engine.

``FactLLM`` answers the fact extractor's two prompts from a script keyed by text the prompt
holds: the extraction prompt (``F|...`` lines or ``NONE``) and the check prompt (``K|i`` /
``D|i|why``). Every call's prompt and decoding is recorded. HOME, the XDG folders and
``CHAOSCYPHER_DATA_DIR`` point into the test's own directory.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlmodel import Session

from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_core.mcp.memory_link import link_db
from chaoscypher_core.services.sources.engine.deduplication.name_identity import (
    NAME_RECORD_KEYS,
    fold,
)
from chaoscypher_core.services.sources.engine.extraction.domains import (
    clear_domain_registry_cache,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.prompt import (
    CHECK_FORMAT,
    EXTRACT_FORMAT,
)
from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
    AIEntityExtractor,
)
from chaoscypher_core.utils.decoding import effective_seed
from tests.unit.mcp.memory_world import build_world, settings


PACK_NAME = "personal-facts-test"
PACK: dict[str, Any] = {
    "name": PACK_NAME,
    "description": "Facts about one person, from a chat",
    "role": "pack",
    "extends": "core",
    "templates": {
        "edge_templates": [
            {
                "name": "likes",
                "description": "The person enjoys the target",
                "source_types": ["Person"],
                "target_types": ["Concept", "Object"],
            },
            {
                "name": "lives_in",
                "description": "The person lives in the place now",
                "source_types": ["Person"],
                "target_types": ["Location"],
            },
            {
                "name": "allergic_to",
                "description": "Something the person is allergic to",
                "source_types": ["Person"],
                "target_types": ["Concept", "Object"],
            },
            {
                "name": "has_detail",
                "description": "A personal detail, named by its whole phrase",
                "source_types": ["Person"],
                "target_types": ["Concept"],
            },
            {
                "name": "believes",
                "description": "A belief the person holds",
                "source_types": ["Person"],
                "target_types": ["Concept"],
            },
        ]
    },
    "examples": {
        "relationship_examples": [
            {"source": "user", "target": "cycling", "type": "likes", "note": "pack example note"}
        ]
    },
}

Answer = str | tuple[str, str]
"""An answer's text, or ``(text, finish_reason)``."""


def is_check(prompt: str) -> bool:
    return CHECK_FORMAT in prompt


def is_extraction(prompt: str) -> bool:
    return EXTRACT_FORMAT in prompt


@dataclass
class Call:
    prompt: str
    temperature: float | None
    seed: Any


@dataclass
class FactLLM:
    """A scripted fact model: ``extract`` and ``check`` map a text the prompt holds to answers.

    An entry's value is one answer, or a list served in turn (the last one repeats). A check
    with no script keeps every fact.
    """

    extract: dict[str, Answer | list[Answer]] = field(default_factory=dict)
    check: dict[str, Answer | list[Answer]] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)
    served: dict[tuple[str, str], int] = field(default_factory=dict)
    provider_name: str = "scripted"

    @property
    def prompts(self) -> list[str]:
        return [c.prompt for c in self.calls]

    def _answer(self, kind: str, script: Mapping[str, Any], prompt: str) -> tuple[str, str]:
        keys = [k for k in script if k in prompt]
        if not keys:
            if kind == "check":
                facts = sum(1 for line in prompt.splitlines() if line[:1].isdigit())
                return "\n".join(f"K|{n}" for n in range(1, facts + 1)), "stop"
            return "NONE", "stop"
        key = max(keys, key=len)
        value = script[key]
        if isinstance(value, list):
            n = self.served.get((kind, key), 0)
            self.served[(kind, key)] = n + 1
            value = value[min(n, len(value) - 1)]
        return (value, "stop") if isinstance(value, str) else value

    async def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        prompt = str(messages[-1]["content"])
        self.calls.append(Call(prompt, kwargs.get("temperature"), effective_seed(None)))
        kind = "check" if is_check(prompt) else "extract"
        text, finish = self._answer(kind, self.check if kind == "check" else self.extract, prompt)
        return {"content": text, "finish_reason": finish, "tool_calls": None}


def redirect_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HOME, XDG and the data dir inside the test's directory: nothing reaches the real home."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(home / name.lower()))
    monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(tmp_path))


def install_pack(tmp_path: Path, pack: Mapping[str, Any] = PACK) -> None:
    folder = tmp_path / "plugins" / "domains"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{pack['name']}.jsonld").write_text(json.dumps(pack), encoding="utf-8")
    clear_domain_registry_cache()


def facts_world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    llm: FactLLM,
    *,
    check_facts: bool = True,
    configure: Callable[[Any], None] | None = None,
) -> SimpleNamespace:
    """An engine whose memories extract with the test pack; ``engine.close()`` it."""
    redirect_home(tmp_path, monkeypatch)
    install_pack(tmp_path)
    s = settings()
    s.paths.data_dir = str(tmp_path)
    s.mcp.memory.packs = [PACK_NAME]
    s.mcp.memory.check_facts = check_facts
    if configure is not None:
        configure(s)
    world = build_world(tmp_path, monkeypatch, script={}, s=s)
    monkeypatch.setattr(AIEntityExtractor, "_get_llm_provider", lambda self: llm)
    world.llm = llm
    return world


def source_row(world: SimpleNamespace, source_id: str) -> SourceRow:
    with Session(link_db(world.engine)) as session:
        row = session.get(SourceRow, source_id)
    assert row is not None
    return row


def memory_ids(world: SimpleNamespace) -> list[str]:
    rows = world.storage.list_sources(source_type="memory", page_size=50)[0]
    return [str(r["id"]) for r in rows]


def facts(world: SimpleNamespace) -> list[tuple[str, str, str, bool]]:
    """Every edge the model stated (no synthetic inverse) as ``(subject, label, object, open)``."""
    nodes = {n.id: n for n in world.graph.list_nodes(limit=1000, include_embedding=False)}
    return sorted(
        (nodes[e.source_node_id].label, e.label, nodes[e.target_node_id].label, e.valid_to is None)
        for e in world.graph.list_edges(limit=1000)
        if not (e.properties or {}).get("inverse_of")
    )


def citations(world: SimpleNamespace, label: str) -> list[str]:
    """The cited sentences of the edges labelled ``label``, in their stored order."""
    ids = [e.id for e in world.graph.list_edges(limit=1000) if e.label == label]
    out: list[str] = []
    for cite in world.storage.get_relationship_citations_batch(world.engine.database_name, ids):
        out.extend(str(s.get("text")) for s in cite.get("sentences") or [])
    return out


def citation_roles(world: SimpleNamespace, label: str) -> list[tuple[str, str | None]]:
    """The cited sentences of the edges labelled ``label`` with their evidence role."""
    ids = [e.id for e in world.graph.list_edges(limit=1000) if e.label == label]
    out: list[tuple[str, str | None]] = []
    for cite in world.storage.get_relationship_citations_batch(world.engine.database_name, ids):
        out.extend((str(s.get("text")), s.get("role")) for s in cite.get("sentences") or [])
    return out


NAME_KEYS = ("aliases", *NAME_RECORD_KEYS)
"""Where a node carries a name besides its label."""


def no_borrowed_names(world: SimpleNamespace) -> None:
    """No node carries a name besides its own: no fact text ever lands in aliases."""
    for n in world.graph.list_nodes(limit=1000, include_embedding=False):
        for key, value in (n.properties or {}).items():
            if key in NAME_KEYS and value:
                values = value if isinstance(value, list) else [value]
                assert all(fold(str(v)) == fold(n.label) for v in values), (n.label, key, value)


def cleanup() -> None:
    clear_domain_registry_cache()
