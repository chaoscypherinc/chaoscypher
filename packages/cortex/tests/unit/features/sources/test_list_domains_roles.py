# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""GET /sources/domains names each domain's role (the floor, or a pack) and its prompt cost."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from chaoscypher_core.services.sources.engine.extraction.domains.registry import DomainRegistry
from chaoscypher_core.services.sources.engine.extraction.domains.stack import DomainStack
from chaoscypher_core.settings import EngineSettings
from chaoscypher_cortex.features.sources import api as sources_api


if TYPE_CHECKING:
    from chaoscypher_cortex.features.sources.models import DomainInfo


async def _list(registry: DomainRegistry) -> list[DomainInfo]:
    with (
        patch(
            "chaoscypher_core.services.sources.engine.extraction.domains.get_domain_registry",
            return_value=registry,
        ),
        patch(
            "chaoscypher_core.app_config.engine_factory.build_engine_settings",
            return_value=EngineSettings(),
        ),
    ):
        response = await sources_api.list_domains(_="user", settings=MagicMock())
    return response.domains


@pytest.mark.asyncio
async def test_the_floor_is_role_floor_and_every_other_domain_a_pack() -> None:
    roles = {d.name: d.role for d in await _list(DomainRegistry(database_name="default"))}
    assert roles.pop("generic") == "floor"
    assert roles
    assert set(roles.values()) == {"pack"}


@pytest.mark.asyncio
async def test_the_floor_and_one_pack_add_up_to_the_prompt_a_source_gets() -> None:
    """A pack is rendered on the floor, never alone, so its cost is measured there."""
    registry = DomainRegistry(database_name="default")
    tokens = {d.name: d.prompt_tokens for d in await _list(registry)}
    system = len(EngineSettings().extraction.system_prompt)
    floor = tokens.pop("generic")
    assert floor == (system + max(DomainStack.resolve(registry, []).rendered_sizes())) // 4
    for name, cost in tokens.items():
        sent = system + max(DomainStack.resolve(registry, [name]).rendered_sizes())
        # never under what is sent; a little over when a pack's larger part is in the smaller prompt
        assert sent // 4 - 1 <= floor + cost <= sent // 4 * 1.15, name


@pytest.mark.asyncio
async def test_a_pack_with_a_limit_nothing_reads_is_listed_with_its_warning(tmp_path: Path) -> None:
    shipped = DomainRegistry.builtin_plugin_dir() / "literary.jsonld"
    pack = json.loads(shipped.read_text(encoding="utf-8"))
    pack |= {"name": "mine", "extraction_limits": {"max_degree": 90}}
    (tmp_path / "mine.jsonld").write_text(json.dumps(pack), encoding="utf-8")
    registry = DomainRegistry(database_name="default", user_plugin_dirs=[tmp_path])
    domains = await _list(registry)
    (mine,) = [d for d in domains if d.name == "mine"]
    assert mine.warnings == ["extraction_limits 'max_degree' is not a setting: it is ignored"]
    assert all(d.warnings == [] for d in domains if d is not mine)
