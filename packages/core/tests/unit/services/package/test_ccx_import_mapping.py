# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Unit tests for the pure CCX 3.0 -> domain import mapping (Task 4.2).

These functions invert ``services.export.ccx_mapping``: they consume the
JSON-LD objects / source records that a CCX 3.0 package carries and emit the
plain kwargs/dicts the importer feeds into ``NodeCreate`` / ``EdgeCreate`` and
the source/chunk repos. Everything here is pure (stdlib + ``ccx_identity``), so
it is fully unit-testable with no adapter or package fixtures. The last
section pins ``importer.core_types``: a bundle from before the core entity
types mapped onto them (its end-to-end import:
``integration/services/package/test_ccx_importer_core_types.py``).
"""

from __future__ import annotations

import hashlib

from chaoscypher_core.services.export import ccx_identity
from chaoscypher_core.services.package.importer import ccx_import_mapping as m
from chaoscypher_core.services.package.importer import core_types


# ---------------------------------------------------------------------------
# jsonld_entity_to_node
# ---------------------------------------------------------------------------


def test_entity_to_node_maps_type_name_and_properties() -> None:
    """@id -> ccx_iri, @type -> entity_type hint, name -> label, rest -> properties."""
    obj = {
        "@id": "urn:ccx:chaoscypher:node/n1",
        "@type": "Person",
        "name": "Alice",
        "age": 30,
        "city": "Berlin",
    }
    ccx_iri, kwargs = m.jsonld_entity_to_node(obj)

    assert ccx_iri == "urn:ccx:chaoscypher:node/n1"
    assert kwargs["label"] == "Alice"
    assert kwargs["entity_type"] == "Person"
    # The raw @type is carried so the importer can resolve a template_id.
    assert kwargs["type_term"] == "Person"
    assert kwargs["properties"] == {"age": 30, "city": "Berlin"}
    # local_id recovered for one of our own IRIs.
    assert kwargs["local_id"] == "n1"
    assert kwargs["template_iri"] is None


def test_entity_to_node_reads_template_reference_and_keeps_it_out_of_properties() -> None:
    """``cc:template`` is the node's template IRI — not a property, not an edge."""
    obj = {
        "@id": "urn:ccx:chaoscypher:node/n2",
        "@type": "Package",
        "name": "Valkey",
        "cc:template": {"@id": "urn:ccx:chaoscypher:template/t-item"},
        "version": "8.1",
    }
    _iri, kwargs = m.jsonld_entity_to_node(obj)

    assert kwargs["entity_type"] == "Package"
    assert kwargs["template_iri"] == "urn:ccx:chaoscypher:template/t-item"
    assert kwargs["properties"] == {"version": "8.1"}
    assert m.plain_triples_to_edges(obj) == []


def test_entity_to_node_drops_reserved_keys_and_object_refs() -> None:
    """Reserved JSON-LD keys and simple-edge object refs never leak into properties."""
    obj = {
        "@id": "urn:ccx:chaoscypher:node/n1",
        "@type": "Person",
        "@context": {"x": "y"},
        "name": "Alice",
        "knows": {"@id": "urn:ccx:chaoscypher:node/n2"},
        "tags": [{"@id": "urn:ccx:chaoscypher:node/n3"}],
        "age": 30,
    }
    _, kwargs = m.jsonld_entity_to_node(obj)

    assert kwargs["properties"] == {"age": 30}
    assert "knows" not in kwargs["properties"]
    assert "tags" not in kwargs["properties"]
    assert "@context" not in kwargs["properties"]


def test_importer_reads_the_exporters_reserved_keys() -> None:
    """Every key the exporter treats as structural is never read back as a property."""
    from chaoscypher_core.services.export import ccx_mapping

    obj: dict = {"@id": "urn:ccx:chaoscypher:node/n1", "@type": "Person", "age": 30}
    for key in ccx_mapping.RESERVED_KEYS - {"@id", "@type"}:
        obj[key] = "structural"
    _, kwargs = m.jsonld_entity_to_node(obj)

    assert kwargs["properties"] == {"age": 30}


def test_entity_to_node_foreign_iri_has_no_local_id() -> None:
    """A foreign @id keeps its IRI as a merge key but yields no local id."""
    obj = {"@id": "urn:other:thing/42", "@type": "Person", "name": "Zed"}
    ccx_iri, kwargs = m.jsonld_entity_to_node(obj)

    assert ccx_iri == "urn:other:thing/42"
    assert kwargs["local_id"] is None
    assert kwargs["entity_type"] == "Person"


def test_entity_to_node_missing_type_falls_back_to_none() -> None:
    """A bare ccx:Entity / missing type leaves entity_type unset for the importer."""
    obj = {"@id": "urn:ccx:chaoscypher:node/n9", "@type": "ccx:Entity", "name": "X"}
    _, kwargs = m.jsonld_entity_to_node(obj)

    assert kwargs["entity_type"] is None
    assert kwargs["type_term"] == "ccx:Entity"


# ---------------------------------------------------------------------------
# relationship_to_edge
# ---------------------------------------------------------------------------


def test_relationship_to_edge_carries_template_iri_and_properties() -> None:
    """A ccx:Relationship resource -> edge dict with predicate + props + template iri."""
    resource = {
        "@id": "urn:ccx:chaoscypher:rel/e2",
        "@type": "ccx:Relationship",
        "ccx:subject": {"@id": "urn:ccx:chaoscypher:node/n1"},
        "ccx:predicate": "worksFor",
        "ccx:object": {"@id": "urn:ccx:chaoscypher:node/n2"},
        "ccx:relationshipTemplate": {"@id": "urn:ccx:chaoscypher:template/t-emp"},
        "since": 2020,
    }
    edge = m.relationship_to_edge(resource)

    assert edge["ccx_iri"] == "urn:ccx:chaoscypher:rel/e2"
    assert edge["subject_iri"] == "urn:ccx:chaoscypher:node/n1"
    assert edge["object_iri"] == "urn:ccx:chaoscypher:node/n2"
    assert edge["predicate"] == "worksFor"
    assert edge["template_iri"] == "urn:ccx:chaoscypher:template/t-emp"
    assert edge["properties"] == {"since": 2020}


def test_relationship_to_edge_without_template_iri() -> None:
    """Template iri is None when ccx:relationshipTemplate is absent."""
    resource = {
        "@id": "urn:ccx:chaoscypher:rel/e3",
        "@type": "ccx:Relationship",
        "ccx:subject": {"@id": "urn:ccx:chaoscypher:node/n1"},
        "ccx:predicate": "near",
        "ccx:object": {"@id": "urn:ccx:chaoscypher:node/n2"},
    }
    edge = m.relationship_to_edge(resource)

    assert edge["template_iri"] is None
    assert edge["properties"] == {}


# ---------------------------------------------------------------------------
# plain_triples_to_edges
# ---------------------------------------------------------------------------


def _expected_triple_iri(subj: str, pred: str, obj: str) -> str:
    digest = hashlib.sha1(f"{subj}|{pred}|{obj}".encode()).hexdigest()
    return ccx_identity.mint_iri("rel", digest)


def test_plain_triples_yields_one_edge_per_object_ref() -> None:
    """A node object's object-reference predicate becomes a deterministic edge."""
    obj = {
        "@id": "urn:ccx:chaoscypher:node/n1",
        "@type": "Person",
        "name": "Alice",
        "knows": {"@id": "urn:ccx:chaoscypher:node/n2"},
        "age": 30,
    }
    edges = m.plain_triples_to_edges(obj)

    assert len(edges) == 1
    edge = edges[0]
    assert edge["subject_iri"] == "urn:ccx:chaoscypher:node/n1"
    assert edge["object_iri"] == "urn:ccx:chaoscypher:node/n2"
    assert edge["predicate"] == "knows"
    assert edge["ccx_iri"] == _expected_triple_iri(
        "urn:ccx:chaoscypher:node/n1", "knows", "urn:ccx:chaoscypher:node/n2"
    )


def test_plain_triples_is_deterministic_across_calls() -> None:
    """The same triple produces the same IRI twice (idempotent upsert key)."""
    obj = {
        "@id": "urn:ccx:chaoscypher:node/n1",
        "knows": {"@id": "urn:ccx:chaoscypher:node/n2"},
    }
    first = m.plain_triples_to_edges(obj)
    second = m.plain_triples_to_edges(obj)

    assert first[0]["ccx_iri"] == second[0]["ccx_iri"]


def test_plain_triples_handles_list_valued_predicate() -> None:
    """A list of object refs under one predicate yields one edge per ref."""
    obj = {
        "@id": "urn:ccx:chaoscypher:node/n1",
        "tags": [
            {"@id": "urn:ccx:chaoscypher:node/n2"},
            {"@id": "urn:ccx:chaoscypher:node/n3"},
        ],
    }
    edges = m.plain_triples_to_edges(obj)

    assert len(edges) == 2
    objects = {e["object_iri"] for e in edges}
    assert objects == {"urn:ccx:chaoscypher:node/n2", "urn:ccx:chaoscypher:node/n3"}
    # Distinct objects -> distinct deterministic IRIs.
    assert edges[0]["ccx_iri"] != edges[1]["ccx_iri"]


def test_plain_triples_skips_reserved_keys_and_literals() -> None:
    """Reserved keys and literal-valued terms never become edges."""
    obj = {
        "@id": "urn:ccx:chaoscypher:node/n1",
        "@type": "Person",
        "@context": {"x": "y"},
        "name": "Alice",
        "age": 30,
        "bio": "a string, not an @id ref",
        "knows": {"@id": "urn:ccx:chaoscypher:node/n2"},
    }
    edges = m.plain_triples_to_edges(obj)

    assert len(edges) == 1
    assert edges[0]["predicate"] == "knows"


def test_plain_triples_skips_non_ref_dicts() -> None:
    """A dict value without an @id is a literal object, not an edge."""
    obj = {
        "@id": "urn:ccx:chaoscypher:node/n1",
        "metadata": {"weight": 5},
    }
    assert m.plain_triples_to_edges(obj) == []


def test_a_mixed_list_keeps_its_literal_items_as_a_property() -> None:
    """A list holding an edge ref and literals keeps the literals (issue 33)."""
    obj = {
        "@id": "urn:ccx:chaoscypher:node/n1",
        "tags": ["a", {"@id": "urn:ccx:chaoscypher:node/n2"}, 3],
    }
    _, kwargs = m.jsonld_entity_to_node(obj)

    assert kwargs["properties"] == {"tags": ["a", 3]}
    assert [e["object_iri"] for e in m.plain_triples_to_edges(obj)] == [
        "urn:ccx:chaoscypher:node/n2"
    ]


def test_a_reference_to_no_package_node_stays_a_property() -> None:
    """With the package's node IRIs known, only refs to them are edges (issue 33).

    A ref naming any other IRI cannot become an edge, so it is kept as the
    value it was, and ``unresolved_object_refs`` names it for a warning.
    """
    n1, n2 = "urn:ccx:chaoscypher:node/n1", "urn:ccx:chaoscypher:node/n2"
    obj = {
        "@id": n1,
        "@type": "Person",
        "name": "Alice",
        "cc:template": {"@id": "urn:ccx:chaoscypher:template/t1"},
        "knows": {"@id": n2},
        "seeAlso": {"@id": "urn:example:thing"},
        "mixed": ["a", {"@id": n2}, {"@id": "urn:example:other", "note": "x"}],
        "refs": [{"@id": n2}],
    }
    node_iris = frozenset({n1, n2})
    _, kwargs = m.jsonld_entity_to_node(obj, node_iris)

    assert kwargs["properties"] == {
        "seeAlso": {"@id": "urn:example:thing"},
        "mixed": ["a", {"@id": "urn:example:other", "note": "x"}],
    }
    edges = m.plain_triples_to_edges(obj, node_iris)
    assert [(e["predicate"], e["object_iri"]) for e in edges] == [
        ("knows", n2),
        ("mixed", n2),
        ("refs", n2),
    ]
    assert m.unresolved_object_refs(obj, node_iris) == [
        ("seeAlso", "urn:example:thing"),
        ("mixed", "urn:example:other"),
    ]


def test_a_reference_with_extra_keys_stays_a_property() -> None:
    """An edge has no place for the other keys, so the whole value is kept."""
    n1, n2 = "urn:ccx:chaoscypher:node/n1", "urn:ccx:chaoscypher:node/n2"
    noted = {"@id": n2, "note": "met in Paris"}
    obj = {"@id": n1, "knows": noted, "mixed": [{"@id": n2}, noted]}
    node_iris = frozenset({n1, n2})

    for known in (node_iris, None):
        _, kwargs = m.jsonld_entity_to_node(obj, known)
        assert kwargs["properties"] == {"knows": noted, "mixed": [noted]}
        edges = m.plain_triples_to_edges(obj, known)
        assert [(e["predicate"], e["object_iri"]) for e in edges] == [("mixed", n2)]
    assert m.unresolved_object_refs(obj, node_iris) == [("knows", n2), ("mixed", n2)]


def test_with_no_node_iris_every_reference_is_a_property() -> None:
    """An empty node set (a lens node, which carries no edges) keeps every ref."""
    obj = {
        "@id": "urn:ccx:chaoscypher:node/lens1",
        "focus": [{"@id": "urn:ccx:chaoscypher:node/n2"}],
    }
    _, kwargs = m.jsonld_entity_to_node(obj, frozenset())

    assert kwargs["properties"] == {"focus": [{"@id": "urn:ccx:chaoscypher:node/n2"}]}
    assert m.plain_triples_to_edges(obj, frozenset()) == []


def test_id_shaped_properties_round_trip_through_the_exporter_mapping() -> None:
    """node_to_jsonld -> jsonld_entity_to_node keeps ``@id``-shaped values (issue 33)."""
    from chaoscypher_core.services.export import ccx_mapping

    properties = {
        "seeAlso": {"@id": "urn:example:thing"},
        "mixed": ["first", {"@id": "urn:example:other"}, 3],
        "age": 30,
    }
    graph = ccx_mapping.build_knowledge_graph(
        [{"id": "n1", "label": "Alice", "properties": properties}], [], {}
    )
    (member,) = graph["@graph"]
    node_iris = frozenset({member["@id"]})

    _, kwargs = m.jsonld_entity_to_node(member, node_iris)

    assert kwargs["properties"] == properties
    assert m.plain_triples_to_edges(member, node_iris) == []
    assert [term for term, _ in m.unresolved_object_refs(member, node_iris)] == [
        "seeAlso",
        "mixed",
    ]


# ---------------------------------------------------------------------------
# ccx_chunk_to_chunk
# ---------------------------------------------------------------------------


def test_chunk_selector_resolves_against_full_text() -> None:
    """A TextPositionSelector slices the full text into content + char offsets."""
    rec = {
        "@id": "urn:ccx:chaoscypher:source/s1#chunk-0",
        "@type": "ccx:Chunk",
        "source": {"@id": "urn:ccx:chaoscypher:source/s1"},
        "selector": {"type": "TextPositionSelector", "start": 0, "end": 5},
    }
    chunk = m.ccx_chunk_to_chunk(rec, "Alice works with Bob.")

    assert chunk["content"] == "Alice"
    assert chunk["char_start"] == 0
    assert chunk["char_end"] == 5
    assert chunk["source_iri"] == "urn:ccx:chaoscypher:source/s1"


def test_chunk_inline_content_passthrough() -> None:
    """An inline-content chunk passes content straight through, no offsets."""
    rec = {
        "@id": "urn:ccx:chaoscypher:source/s2#chunk-0",
        "@type": "ccx:Chunk",
        "source": {"@id": "urn:ccx:chaoscypher:source/s2"},
        "content": "hi there",
    }
    chunk = m.ccx_chunk_to_chunk(rec, None)

    assert chunk["content"] == "hi there"
    assert chunk["char_start"] is None
    assert chunk["char_end"] is None
    assert chunk["source_iri"] == "urn:ccx:chaoscypher:source/s2"


def test_chunk_selector_without_full_text_yields_empty_content() -> None:
    """A selector chunk with no full text available cannot resolve content."""
    rec = {
        "@id": "urn:ccx:chaoscypher:source/s3#chunk-0",
        "@type": "ccx:Chunk",
        "source": {"@id": "urn:ccx:chaoscypher:source/s3"},
        "selector": {"type": "TextPositionSelector", "start": 0, "end": 5},
    }
    chunk = m.ccx_chunk_to_chunk(rec, None)

    assert chunk["content"] == ""
    assert chunk["char_start"] == 0
    assert chunk["char_end"] == 5


def test_chunk_carries_citations() -> None:
    """Citations under ccx:citation are surfaced for the importer."""
    rec = {
        "@id": "urn:ccx:chaoscypher:source/s4#chunk-0",
        "@type": "ccx:Chunk",
        "source": {"@id": "urn:ccx:chaoscypher:source/s4"},
        "content": "x",
        "ccx:citation": [{"ccx:confidence": 0.9, "ccx:extractionMethod": "llm"}],
    }
    chunk = m.ccx_chunk_to_chunk(rec, None)

    assert chunk["citations"] == [{"ccx:confidence": 0.9, "ccx:extractionMethod": "llm"}]


# ---------------------------------------------------------------------------
# core_types — a bundle from before the core types, mapped onto them
# ---------------------------------------------------------------------------


def test_bundle_packs_read_the_list_then_the_old_domain_in_source_order() -> None:
    """A source's ``extractionPacks`` (stack order), else its ``extractionDomain``; each pack once."""
    records = [
        {"@type": "ccx:Source", "extractionDomain": "literary"},  # a v3-era source
        {"@type": "ccx:Chunk", "extractionDomain": "ignored"},
        {"@type": "ccx:Source", "extractionPacks": ["news", "literary"], "extractionDomain": "x"},
        {"@type": "ccx:Source", "extractionDomain": "generic"},  # the floor alone
        {"@type": "ccx:Source"},
    ]
    assert core_types.bundle_packs(records) == ("literary", "news")
    assert core_types.bundle_packs([]) == ()


def test_an_old_type_template_is_a_node_template_named_by_no_core_type() -> None:
    """Character is re-pointed; a core type's, the product's own and edge templates are not."""

    def member(name: str, local_id: str, template_type: str = "node") -> dict:
        return {
            "@id": f"urn:ccx:chaoscypher:template/{local_id}",
            "name": name,
            "template_type": template_type,
        }

    assert core_types.is_old_type_template(member("Character", "t1"))
    assert core_types.is_old_type_template(member("Quux", "t2"))
    assert not core_types.is_old_type_template(member("Person", "t3"))
    assert not core_types.is_old_type_template(member("Note", "system_template_note"))
    assert not core_types.is_old_type_template(member("Lens", "system_lens"))
    # A Replace-mode import re-ids every template, so an app graph's template
    # comes back from a loaded database under a template_* id: kept by name.
    assert {"Lens", "Workflow", "Workflow Step"} == core_types.APP_GRAPH_TEMPLATE_NAMES
    for name in core_types.APP_GRAPH_TEMPLATE_NAMES:
        assert not core_types.is_old_type_template(member(name, "template_3f2a"))
    assert not core_types.is_old_type_template(member("Imported Entity", "t4"))
    assert not core_types.is_old_type_template(member("child_of", "t5", "edge"))


def test_the_mapping_places_old_nodes_counts_them_and_repoints_their_template() -> None:
    """Old names onto core types with the subtype; unknown ones unplaced; core ones untouched."""
    mapping = core_types.CoreTypeMapping(core_types.bundle_vocabulary(("literary",), None))
    character_iri = "urn:ccx:chaoscypher:template/t-character"
    assert mapping.skip_template({"@id": character_iri, "name": "Character"})
    assert not mapping.skip_template({"@id": "urn:ccx:chaoscypher:template/p", "name": "Person"})

    _iri, pierre = m.jsonld_entity_to_node(
        {
            "@id": "urn:ccx:chaoscypher:node/n1",
            "@type": "Character",
            "name": "Pierre",
            "cc:template": {"@id": character_iri},
        }
    )
    placed = mapping.place(pierre)
    assert placed["entity_type"] == "Person"
    assert placed["properties"] == {"entity_subtype": "character"}
    assert placed["type_term"] == "Character"  # the raw term stays for the template lookup
    assert mapping.core_template_type(placed, {}) == "Person"

    quux = mapping.place({"entity_type": "Quux", "properties": {"a": 1}, "template_iri": None})
    assert quux["entity_type"] == "Concept"
    assert quux["properties"] == {"a": 1, "unplaced_type": True, "written_type": "Quux"}
    assert mapping.core_template_type(quux, {}) is None  # no re-pointed template: its own stands

    person = {"entity_type": "Person", "properties": {}, "template_iri": None}
    assert mapping.place(person) == person
    mapping.place(dict(pierre))

    assert mapping.as_dict() == {
        "Character": {"core_type": "Person", "count": 2},
        "Quux": {"core_type": "Concept", "count": 1, "unplaced": True},
    }
    assert mapping.templates == {"Character": "Person"}


def test_a_packs_own_subtype_is_placed_as_the_extraction_places_it() -> None:
    """``Core/subtype`` under a pack that offers the subtype is that core type, not unplaced."""
    written = {"entity_type": "Person/character", "properties": {}}
    placed = core_types.CoreTypeMapping(core_types.bundle_vocabulary(("literary",), None)).place(
        written
    )
    assert placed["entity_type"] == "Person"
    assert placed["properties"] == {"entity_subtype": "character"}
    # no pack offers it: its written core type, flagged
    floor = core_types.CoreTypeMapping(core_types.bundle_vocabulary((), None)).place(written)
    assert floor["entity_type"] == "Person"
    assert floor["properties"]["unplaced_type"] is True


# ---------------------------------------------------------------------------
# extracted_by_text (gap 15, 2026-10-20)
# ---------------------------------------------------------------------------


def test_extracted_by_accepts_the_string_and_the_object_form() -> None:
    """``extractedBy`` given as ``{name, version}`` failed the import with a database error:
    the importer copied it straight into the text column. Tsukumo writes ``tsukumo@<version>``;
    the object form is spelled the same way.
    """
    assert m.extracted_by_text("gemma4:31b") == "gemma4:31b"
    assert m.extracted_by_text({"name": "tsukumo", "version": "0.3.1"}) == "tsukumo@0.3.1"
    assert m.extracted_by_text({"name": "tsukumo"}) == "tsukumo"
    assert m.extracted_by_text({"tool": "tsukumo", "version": "2"}) == "tsukumo@2"
    assert m.extracted_by_text({"version": "2"}) == "2"
    assert m.extracted_by_text(None) is None
    assert m.extracted_by_text("") is None


def test_a_memory_scope_is_read_by_the_scope_name_rule() -> None:
    """``memoryScope`` keeps no outer spaces and a blank one is no scope, as ``remember`` files it
    (``models.scope_name``): an imported scope is recalled by the same name.
    """
    rec = {
        "sourceType": "memory",
        "memoryBy": "alice",
        "memoryScope": "  music ",
        "validFrom": "2026-12-01",
    }
    assert m.source_provenance(rec) == {
        "source_type": "memory",
        "memory_by": "alice",
        "memory_scope": "music",
        "valid_from": "2026-12-01",
    }
    for blank in ("", "   ", None, 3):
        assert "memory_scope" not in m.source_provenance({**rec, "memoryScope": blank})
