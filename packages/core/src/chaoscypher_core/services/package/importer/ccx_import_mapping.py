# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Pure CCX 3.0 -> Chaos Cypher domain mapping (no I/O, no backend).

This module is the inverse of ``services.export.ccx_mapping``: it consumes the
JSON-LD objects and ``sources.jsonl`` records that a CCX 3.0 package carries and
turns them into the plain kwargs/dicts the importer (Task 4.3) feeds into the
storage layer via ``NodeCreate`` / ``EdgeCreate`` and the source/chunk repos.

It is deliberately dependency-free (stdlib + the sibling ``ccx_identity``
helpers) so it stays import-linter clean (CC010/CC012): no adapters, no
SQLModel, no ``ccx`` package needed. All functions are pure — the importer owns
all I/O and template/IRI resolution.

Identity contract
-----------------
Each function returns the entity's CCX ``@id`` (its ``ccx_iri``) unchanged so
the importer can upsert by it. A foreign IRI (one we did not mint) is kept
verbatim as a cross-package merge key; for IRIs we minted, the recovered local
id is surfaced too (via :func:`ccx_identity.local_id_from_iri`) for callers
that want to reuse the original local id.

Template resolution (the ``@type`` term -> a ``template_id``) is intentionally
NOT done here — it needs the template registry, which is a Phase-4.3 concern.
:func:`jsonld_entity_to_node` therefore returns the raw ``@type`` term in
``type_term`` so the importer can map it to a ``template_id`` after it has
imported the ``chaoscypher.templates`` graph.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection
from datetime import date
from typing import Any

from chaoscypher_core.models import scope_name
from chaoscypher_core.services.export import ccx_identity, ccx_mapping


# The relationship-resource terms the exporter writes — stripped before the
# remaining terms are collected as edge ``properties``.
_RELATIONSHIP_KEYS = {
    "@id",
    "@type",
    "ccx:subject",
    "ccx:predicate",
    "ccx:object",
    "ccx:relationshipTemplate",
}

# The fallback type term the exporter emits when a node has no template/entity
# type. The importer should treat this as "no concrete type", not a real class.
_GENERIC_TYPE_TERM = "ccx:Entity"


def _is_object_ref(value: Any) -> bool:
    """True when ``value`` is a JSON-LD object reference: a dict with an ``@id`` IRI."""
    return isinstance(value, dict) and isinstance(value.get("@id"), str)


# Marks a term whose whole value was consumed as edges (no property left).
_CONSUMED = object()


def _split_term_value(value: Any, node_iris: Collection[str] | None) -> tuple[list[dict], Any]:
    """Split one term's value into the object refs read as edges and what stays a property.

    A simple relationship is a bare predicate whose value is an object reference
    (or a list of them, ccx-format §4). An object reference is read as an edge
    only when it is a pure ``{"@id": <iri>}`` and ``node_iris`` is ``None``
    (every such reference is an edge) or holds its ``@id``: the importer can
    only store an edge between two nodes, and an edge read from a reference has
    no place for other keys. A reference to an IRI no node in the package
    carries, or one with extra keys, stays on the node as the value it was, so
    nothing is lost. The literal items of a mixed list stay
    too, in their order.

    Returns:
        ``(edge_refs, rest)``: ``rest`` is :data:`_CONSUMED` when the whole
        value became edges, else the property value to keep.
    """

    def is_edge(item: Any) -> bool:
        return (
            _is_object_ref(item)
            and len(item) == 1
            and (node_iris is None or item["@id"] in node_iris)
        )

    if is_edge(value):
        return [value], _CONSUMED
    if isinstance(value, list):
        refs = [item for item in value if is_edge(item)]
        if refs:
            rest = [item for item in value if not is_edge(item)]
            return refs, rest if rest else _CONSUMED
    return [], value


def unresolved_object_refs(obj: dict, node_iris: Collection[str]) -> list[tuple[str, str]]:
    """The ``(term, iri)`` of each object reference on ``obj`` that is kept as a property.

    These are the references :func:`jsonld_entity_to_node` keeps as property
    values, because their ``@id`` is not in ``node_iris`` or because they carry
    keys an edge would lose, so the importer can say which terms it did not
    read as edges.
    """
    kept: list[tuple[str, str]] = []
    for key, value in obj.items():
        if key in ccx_mapping.RESERVED_KEYS:
            continue
        _refs, rest = _split_term_value(value, node_iris)
        if rest is _CONSUMED:
            continue
        items = rest if isinstance(rest, list) else [rest]
        kept.extend((key, item["@id"]) for item in items if _is_object_ref(item))
    return kept


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------


def extracted_by_text(value: Any) -> str | None:
    """``ccx:Source.extractedBy`` as the text the ``extraction_mode`` column stores.

    A string is kept as is; the object form (``{"name"|"tool": ..., "version": ...}``) is
    written ``name@version``, the way Tsukumo already spells it as a string. Until 2026-10-20
    the object was copied into the text column and the import failed with a database error.
    """
    if not value:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        name = str(value.get("name") or value.get("tool") or "").strip()
        version = str(value.get("version") or "").strip()
        text = f"{name}@{version}" if name and version else name or version
        return text or None
    return str(value)


def jsonld_entity_to_node(obj: dict, node_iris: Collection[str] | None = None) -> tuple[str, dict]:
    """Map a JSON-LD node object to ``(ccx_iri, node_create_kwargs)``.

    Inverse of :func:`ccx_mapping.node_to_jsonld`. The returned kwargs dict is
    NOT a ready ``NodeCreate`` — it omits ``template_id`` (a Phase-4.3 concern
    that needs the template registry). Instead it carries everything the
    importer needs to finish the mapping:

    * ``label`` — from the JSON-LD ``name`` term (``NodeCreate.label``).
    * ``entity_type`` — the ``@type`` term, except the generic ``ccx:Entity``
      sentinel maps to ``None`` (``NodeCreate.entity_type``).
    * ``type_term`` — the raw ``@type`` term verbatim, so the importer can
      resolve it to a ``template_id`` via the imported template registry.
    * ``properties`` — every remaining term that is neither reserved nor read
      as an edge (object refs are simple edges, handled by
      :func:`plain_triples_to_edges`). The literal items of a list that also
      holds edge refs are kept, and with ``node_iris`` given, a reference to
      an IRI outside it is kept as the value it was (see
      :func:`_split_term_value`).
    * ``local_id`` — the recovered local id when ``@id`` is one we minted,
      else ``None`` (a foreign IRI kept only as a merge key).

    Args:
        obj: A JSON-LD node object from the ``knowledge`` default graph.
        node_iris: The IRIs of the nodes an edge can point at. ``None`` reads
            every object reference as an edge.

    Returns:
        ``(ccx_iri, kwargs)`` where ``ccx_iri`` is the object's ``@id``.
    """
    ccx_iri = obj["@id"]
    type_term = obj.get("@type")
    entity_type = None if type_term in (None, _GENERIC_TYPE_TERM) else type_term

    properties: dict[str, Any] = {}
    for key, value in obj.items():
        if key in ccx_mapping.RESERVED_KEYS:
            continue
        # Object references read as edges are simple edges, not properties;
        # whatever else the term holds stays a property.
        _refs, rest = _split_term_value(value, node_iris)
        if rest is not _CONSUMED:
            properties[key] = rest

    template_ref = obj.get(ccx_mapping.TEMPLATE_REF_KEY)
    template_iri = template_ref.get("@id") if isinstance(template_ref, dict) else None

    kwargs: dict[str, Any] = {
        "label": obj.get("name"),
        "entity_type": entity_type,
        "type_term": type_term,
        # The template IRI when the exporter recorded one; resolved ahead of
        # the ``type_term`` name match so a node keeps BOTH its template and
        # its specific entity_type across the round-trip.
        "template_iri": template_iri,
        "properties": properties,
        "local_id": ccx_identity.local_id_from_iri(ccx_iri),
    }
    return ccx_iri, kwargs


# ---------------------------------------------------------------------------
# Edges — reified ccx:Relationship resources
# ---------------------------------------------------------------------------


def relationship_to_edge(resource: dict) -> dict:
    """Map a ``ccx:Relationship`` resource to an edge dict.

    Inverse of :func:`ccx_mapping._relationship_resource`. Object references
    are unwrapped to bare IRIs; the relationship template ref (if any) becomes
    ``template_iri``; every non-reserved term becomes an edge ``property``.

    Args:
        resource: A ``{"@type": "ccx:Relationship", ...}`` JSON-LD resource.

    Returns:
        ``{ccx_iri, subject_iri, object_iri, predicate, template_iri, properties}``
        where ``template_iri`` is ``None`` when the resource carried none.
    """
    subject = resource.get("ccx:subject") or {}
    obj = resource.get("ccx:object") or {}
    template_ref = resource.get("ccx:relationshipTemplate")
    template_iri = template_ref.get("@id") if isinstance(template_ref, dict) else None

    properties = {key: value for key, value in resource.items() if key not in _RELATIONSHIP_KEYS}

    return {
        "ccx_iri": resource["@id"],
        "subject_iri": subject.get("@id"),
        "object_iri": obj.get("@id"),
        "predicate": resource.get("ccx:predicate"),
        "template_iri": template_iri,
        "properties": properties,
    }


# ---------------------------------------------------------------------------
# Edges — plain triples attached to a node object
# ---------------------------------------------------------------------------


def _deterministic_triple_iri(subject_iri: str, predicate: str, object_iri: str) -> str:
    """Stable ``rel`` IRI for a plain triple, for idempotent upsert.

    The IRI is a pure function of ``(subject, predicate, object)`` so importing
    the same package twice (a triple has no own ``@id`` in JSON-LD) upserts the
    same edge row rather than duplicating it.
    """
    # sha1 here is a non-cryptographic stable id (idempotency key), not a
    # security control — collision resistance is not required.
    digest = hashlib.sha1(f"{subject_iri}|{predicate}|{object_iri}".encode()).hexdigest()
    return ccx_identity.mint_iri("rel", digest)


def plain_triples_to_edges(obj: dict, node_iris: Collection[str] | None = None) -> list[dict]:
    """Extract simple-edge triples from a node object.

    Inverse of :func:`ccx_mapping._attach_predicate`. For each non-reserved
    predicate whose value is an object reference ``{"@id": ...}`` (or a list
    containing object references), yield an edge dict. Literal-valued terms and
    reserved keys are skipped (those are node properties / structural keys).
    With ``node_iris`` given, only a reference whose ``@id`` is in it is an
    edge; the rest are node properties (:func:`jsonld_entity_to_node`).

    Each edge gets a DETERMINISTIC ``ccx_iri`` derived from
    ``(subject, predicate, object)`` so re-import is idempotent.

    Args:
        obj: A JSON-LD node object (the subject of the triples).
        node_iris: The IRIs of the nodes an edge can point at. ``None`` reads
            every object reference as an edge.

    Returns:
        A list of ``{ccx_iri, subject_iri, predicate, object_iri}`` dicts; one
        per object reference, in document order.
    """
    subject_iri = obj["@id"]
    edges: list[dict] = []
    for predicate, value in obj.items():
        if predicate in ccx_mapping.RESERVED_KEYS:
            continue
        refs, _rest = _split_term_value(value, node_iris)
        for ref in refs:
            object_iri = ref["@id"]
            edges.append(
                {
                    "ccx_iri": _deterministic_triple_iri(subject_iri, predicate, object_iri),
                    "subject_iri": subject_iri,
                    "predicate": predicate,
                    "object_iri": object_iri,
                }
            )
    return edges


# ---------------------------------------------------------------------------
# Sources / chunks
# ---------------------------------------------------------------------------


def ccx_chunk_to_chunk(rec: dict, full_text: str | None) -> dict:
    """Map a ``ccx:Chunk`` record to a chunk dict for the importer.

    Inverse of the chunk branch of :func:`ccx_mapping.source_records`. A chunk
    carries EITHER an offset ``selector`` into the source's full text OR inline
    ``content`` — never both:

    * ``selector`` present: ``content`` is resolved as ``full_text[start:end]``
      when ``full_text`` is available, else an empty string (the importer has
      the offsets but no text asset to slice). ``char_start`` / ``char_end``
      carry the selector offsets.
    * inline ``content``: passed through verbatim; offsets are ``None``.

    Args:
        rec: A ``{"@type": "ccx:Chunk", ...}`` record.
        full_text: The source's full text (from the ``text`` asset), or
            ``None`` when the package only carried inline chunk content.

    Returns:
        ``{content, char_start, char_end, source_iri, ccx_iri, citations}``.
        ``citations`` is the raw ``ccx:citation`` list (empty when absent).
    """
    source_ref = rec.get("source") or {}
    selector = rec.get("selector")

    if isinstance(selector, dict):
        char_start = selector.get("start")
        char_end = selector.get("end")
        if full_text is not None and char_start is not None and char_end is not None:
            content = full_text[char_start:char_end]
        else:
            content = ""
    else:
        char_start = None
        char_end = None
        content = rec.get("content", "")

    return {
        "ccx_iri": rec.get("@id"),
        "source_iri": source_ref.get("@id"),
        "content": content,
        "char_start": char_start,
        "char_end": char_end,
        "citations": rec.get("ccx:citation") or [],
    }


# ---------------------------------------------------------------------------
# Source provenance, relationship citations, closures
# ---------------------------------------------------------------------------


def source_provenance(rec: dict) -> dict[str, str]:
    """The provenance columns a ``ccx:Source`` record carries: inverse of the exporter's terms.

    Reads :data:`ccx_mapping.SOURCE_PROVENANCE_TERMS` (``sourceType``, and a
    memory's ``memoryBy`` / ``memoryScope`` / ``validFrom``) back to their
    ``sources`` columns; an absent or empty term is left out. ``memoryScope`` is read by
    the scope-name rule every memory path files by (:func:`~chaoscypher_core.models.scope_name`:
    outer spaces dropped, a blank one no scope), so an imported scope is recalled by the
    same name as one remembered on the spot.
    """
    out: dict[str, str] = {}
    for column, term in ccx_mapping.SOURCE_PROVENANCE_TERMS:
        value = rec.get(term)
        if column == "memory_scope":
            value = scope_name(value)
        if isinstance(value, str) and value:
            out[column] = value
    return out


def edge_reference_key(ref: Any) -> tuple[str, str, str] | None:
    """``(subject IRI, predicate, object IRI)`` of an ``edge_reference``; None when malformed.

    Inverse of :func:`ccx_mapping.edge_reference`: the key the importer files
    each written edge under, so a relationship citation or a closure finds it.
    """
    if not isinstance(ref, dict):
        return None
    subject = ref.get("ccx:subject")
    obj = ref.get("ccx:object")
    predicate = ref.get("ccx:predicate")
    subject_iri = subject.get("@id") if isinstance(subject, dict) else None
    object_iri = obj.get("@id") if isinstance(obj, dict) else None
    if not (isinstance(subject_iri, str) and isinstance(object_iri, str)):
        return None
    if not (isinstance(predicate, str) and predicate):
        return None
    return subject_iri, predicate, object_iri


def cited_sentences(
    citation: dict, chunk_iri_to_id: dict[str, str], chunk_id: str
) -> list[dict[str, Any]]:
    """A relationship citation's sentences as ``citation_metadata`` stores them.

    Each ``{"text", "localIndex", "chunk"?}`` becomes ``{"text", "chunk_id",
    "local_index"}``; the chunk is the one the sentence names when this import
    wrote it, else the citation's own (``chunk_id``). A sentence that is not
    an object is left out.
    """
    out: list[dict[str, Any]] = []
    for sentence in citation.get("cc:sentences") or []:
        if not isinstance(sentence, dict):
            continue
        ref = sentence.get("chunk")
        named = ref.get("@id") if isinstance(ref, dict) else None
        out.append(
            {
                "text": sentence.get("text"),
                "chunk_id": chunk_iri_to_id.get(named, chunk_id) if named else chunk_id,
                "local_index": sentence.get("localIndex"),
            }
        )
    return out


def iso_date(value: Any) -> date | None:
    """A ``YYYY-MM-DD`` term as a date; None when absent or unreadable."""
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None
