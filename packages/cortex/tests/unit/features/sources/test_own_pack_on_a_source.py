# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A document extracted with a pack of the user's own: its score, its icon and "pack changed".

The pack is a file in the data directory. A lookup that is not given the settings
does not find it, and falls back to the general rules without a word.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from chaoscypher_core.app_config import Settings
from chaoscypher_core.app_config.engine_factory import build_engine_settings
from chaoscypher_core.services.sources.engine.extraction.domain_resolver import quality_config_of
from chaoscypher_core.services.sources.engine.extraction.domains.factory import (
    clear_domain_registry_cache,
)
from chaoscypher_core.services.sources.engine.extraction.domains.fingerprint import (
    resolve_domain_fingerprint,
)
from chaoscypher_core.services.sources.engine.extraction.domains.registry import DomainRegistry
from chaoscypher_core.services.sources.engine.extraction.orchestration import cache_quality_scores
from chaoscypher_cortex.features.quality.service import QualityService
from chaoscypher_cortex.features.sources.mappers import (
    attach_quality_scores,
    build_domain_fingerprint_map,
    build_domain_icon_map,
    enrich_domain_changed,
    enrich_domain_icons,
)


_OWN_SCORE = 5
"""What the pack scores a character: far less than the general rules score a person."""

_CHARACTER = {
    "name": "Mavra",
    "type": "Person",
    "properties": {"entity_subtype": "character"},
    "source_chunk_indices": [0],
}


def _write_pack(data_dir: Path, **changes: Any) -> None:
    """The literary pack under the name ``mine``, as a user's own, with its own score for a character."""
    pack = json.loads((DomainRegistry.builtin_plugin_dir() / "literary.jsonld").read_text("utf-8"))
    next(s for s in pack["subtypes"] if s["name"] == "Character")["quality_score"] = _OWN_SCORE
    pack.update({"name": "mine", "@id": "domain:mine", "icon": "Anchor", "builtin": False})
    pack.update(changes)
    folder = data_dir / "plugins" / "domains"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "mine.jsonld").write_text(json.dumps(pack), "utf-8")
    clear_domain_registry_cache()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    settings = Settings()
    settings.paths.data_dir = str(tmp_path)
    _write_pack(tmp_path)
    return settings


def _score(settings: Settings, domain: str) -> float:
    entities = [dict(_CHARACTER)]
    attach_quality_scores(entities, {"extraction_domain": domain}, settings, "default")
    return float(entities[0]["quality_score"])


def test_an_entity_scores_by_the_packs_own_rules(settings: Settings) -> None:
    general = _score(settings, "generic")
    assert _score(settings, "literary") == general
    assert _score(settings, "mine") < general


def test_every_scorer_reads_the_same_rules(settings: Settings) -> None:
    engine_settings = build_engine_settings(settings)
    rules = quality_config_of("mine", settings=engine_settings)
    assert rules["subtype_scores"]["character"] == _OWN_SCORE
    service = QualityService(MagicMock(), "default", engine_settings)
    assert service._get_quality_config_for_domain("mine") == rules

    def cached(domain: str) -> float:
        scores = cache_quality_scores(
            MagicMock(), "s1", [dict(_CHARACTER)], [], domain, "default", engine_settings, 1
        )
        assert scores is not None
        return float(scores["cached_avg_entity_quality"])

    assert cached("mine") == _score(settings, "mine")
    assert cached("mine") < cached("generic")


def test_the_source_shows_the_packs_icon(settings: Settings) -> None:
    source: dict[str, Any] = {"extraction_domain": "mine"}
    enrich_domain_icons([source], build_domain_icon_map(settings, "default"))
    assert source["extraction_domain_icon"] == "Anchor"


def test_the_source_says_when_the_pack_changed(settings: Settings, tmp_path: Path) -> None:
    def source() -> dict[str, Any]:
        row = {"extraction_domain": "mine", "domain_content_hash": stored}
        enrich_domain_changed([row], build_domain_fingerprint_map(settings, "default"))
        return row

    _, stored = resolve_domain_fingerprint("mine", "default", build_engine_settings(settings))
    assert stored is not None
    assert source()["domain_changed_since_extraction"] is False
    _write_pack(tmp_path, entity_guidance="Something else.")
    assert source()["domain_changed_since_extraction"] is True
