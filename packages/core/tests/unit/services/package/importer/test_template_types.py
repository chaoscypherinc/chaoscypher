# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A package may carry a template of a type that is neither node nor edge.

Older versions stored any word, so an export of such a database holds it. The
import leaves that one template out and says so; the rest still comes in.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from chaoscypher_core.services.package.importer import CcxImporter
from chaoscypher_core.services.package.importer.models import ImportStats


def test_a_template_of_no_known_type_is_left_out_with_a_warning() -> None:
    graph = MagicMock()
    graph.list_templates.return_value = []
    graph.create_template.return_value = SimpleNamespace(id="made")
    stats = ImportStats()
    ids: dict[str, str] = {}
    doc = SimpleNamespace(
        namespace="chaoscypher",
        name="templates",
        doc={
            "@graph": [
                {"@id": "urn:x:1", "name": "Fruit", "template_type": "banana"},
                {"@id": "urn:x:2", "name": "Person", "template_type": "node"},
            ]
        },
    )

    CcxImporter(graph_repository=graph, sources_repository=MagicMock())._import_templates(
        [doc], "default", stats, ids, {}
    )

    assert ids == {"Person": "made"}
    assert stats.templates_imported == 1
    assert any("Fruit" in w and "banana" in w for w in stats.warnings), stats.warnings
