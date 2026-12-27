# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The core vocabulary every extraction gets, and the map from every old template name onto it.

One source (spec 2026-10-07 § 2-3): the floor plugin's node templates, the packs'
subtypes, the type rescue, the dedup type gate, the commit templates and the
ccx import of a bundle from before the core types (a database is not
migrated in place, 2026-10-08) all read these.

* :data:`CORE_TYPES` — the eight entity types of the floor (``generic.jsonld``).
  Every node's ``entity_type`` is one of them; anything more specific is a
  subtype, carried as ``properties.entity_subtype``.
* :data:`CORE_EDGES` — the floor's relationship templates, and :data:`CORE_LABELS`,
  their names: the floor's relationship vocabulary. A pack adds labels
  the core lacks and never re-declares one of these; ``related_to`` is the
  fallback and is never removed.
* :data:`FLOOR_LIMITS` — the floor's extraction limits. A pack may raise one,
  never lower it.
* :func:`core_type_of` — every node template name the 19 shipped plugins ever
  declared, mapped to ``(core type, subtype)``. The converter
  (``convert_packs``) refuses a name that is not here, so the table is complete
  by construction. A name that means different things in different packs has a
  pack-qualified row (``"news:publication"``) that wins over the plain one for
  that pack. Rows ending ``# review`` are judgement calls for Denis.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from chaoscypher_core.exceptions import OperationError


CORE_TYPES: Final[tuple[str, ...]] = (
    "Person", "Organization", "Location", "Event", "Work", "Concept", "Object", "Group",
)  # fmt: skip
"""The floor's entity types, in the order the floor plugin declares them."""

_P, _O, _L, _E, _W, _C, _J, _G = CORE_TYPES
_ALL = list(CORE_TYPES)
_AGENTS = [_P, _O, _G]


@dataclass(frozen=True)
class CoreEdge:
    """One core label's floor template: what it states and between which core types."""

    description: str
    source_types: list[str] = field(default_factory=list)
    target_types: list[str] = field(default_factory=list)
    symmetric: bool = False
    inverse: str | None = None
    icon: str = "Link"
    color: str = "#cc7e32"
    quality_score: int = 20
    reason: str | None = None
    """``two_endpoints_only_reason`` when the label is not stated by the universal vocabulary."""


# The floor's edge templates (descriptions taken from the plugins that defined the label,
# generalised over the core types). One source: the converter writes generic.jsonld's
# edge templates from this table and the conformance test pins the file to it.
CORE_EDGES: Final[Mapping[str, CoreEdge]] = {
    # family and personal
    "parent_of": CoreEdge("Person is the parent of another person", [_P], [_P],
                          inverse="child_of", icon="FamilyRestroom", color="#3281cc", quality_score=25),
    "child_of": CoreEdge("Person is the child of another person", [_P], [_P],
                         inverse="parent_of", icon="FamilyRestroom", color="#3281cc", quality_score=25),
    "sibling_of": CoreEdge("Person is the brother or sister of another person", [_P], [_P],
                           symmetric=True, icon="People", color="#3281cc", quality_score=25),
    "spouse_of": CoreEdge("Person is married to another person", [_P], [_P],
                          symmetric=True, icon="Favorite", color="#3295cc", quality_score=25),
    # every core type on both ends, declared: strict edge constraints drop a label with none
    "related_to": CoreEdge("Generic relationship when no specific type applies", _ALL, _ALL,
                           symmetric=True, icon="Link", color="#cc7e32", quality_score=5),
    "friend_of": CoreEdge("Person is a friend of another person", [_P], [_P],
                          symmetric=True, icon="Handshake", color="#32cc8a"),
    "rival_of": CoreEdge("Person, organization or group is a rival, enemy or competitor of another",
                         _AGENTS, _AGENTS, symmetric=True, icon="CompareArrows", color="#32ccb2"),
    "mentor_of": CoreEdge("Person teaches, mentors or guides another person", [_P], [_P],
                          inverse="student_of", icon="School", color="#53cc32"),
    "student_of": CoreEdge("Person is a student, pupil, apprentice or disciple of another person",
                           [_P], [_P], inverse="mentor_of", icon="School", color="#3282cc",
                           quality_score=25),
    # membership and work
    "member_of": CoreEdge("Person, organization or group is a member of an organization or group "
                          "(a family, household, party, regiment, alliance)", _AGENTS, [_O, _G],
                          icon="Groups", color="#cc7d32"),
    "leader_of": CoreEdge("Person leads, heads or rules an organization, group or place",
                          [_P], [_O, _G, _L], icon="Star", color="#3632cc", quality_score=25),
    "employee_of": CoreEdge("Person works at or for an organization", [_P], [_O],
                            icon="Work", color="#32cc43", quality_score=25),
    "founder_of": CoreEdge("Person, organization or group founded or established an organization, "
                           "group, place or work", _AGENTS, [_O, _G, _L, _W],
                           icon="AccountBalance", color="#9b32cc", quality_score=25),
    "owner_of": CoreEdge("Person, organization or group owns or possesses an object, work, place "
                         "or organization", _AGENTS, [_J, _W, _L, _O],
                         icon="Inventory2", color="#ccb932", quality_score=25),
    "part_of": CoreEdge("Entity is a component or subdivision of another", _ALL, _ALL,
                        icon="AccountTree", color="#32cc89", quality_score=15),
    # place and time
    "located_in": CoreEdge("Entity is located, based, situated, or geographically anchored in a "
                           "place", _ALL, [_L], icon="Place", color="#32cc66", quality_score=15),
    "born_in": CoreEdge("Person was born in a place or during a period", [_P], [_L, _E],
                        icon="Place", color="#32cc55", quality_score=15),
    "died_in": CoreEdge("Person died in a place or during a period", [_P], [_L, _E],
                        icon="Place", color="#cc3255", quality_score=15),
    "travelled_to": CoreEdge("Person, organization or group travelled, journeyed or went to a place",
                             _AGENTS, [_L], icon="Explore", color="#32a4cc", quality_score=15),
    "occurred_at": CoreEdge("Event occurred, took place, or unfolded at a location", [_E], [_L],
                            icon="Place", color="#cc3732", quality_score=15),
    "occurred_during": CoreEdge("Entity occurred, existed, or unfolded during an event or period",
                                _ALL, [_E], icon="CalendarMonth", color="#cc5a32",
                                quality_score=15),
    "preceded_by": CoreEdge("Entity came after another (the target came first): an event, a work, "
                            "an office holder", [_P, _O, _G, _E, _W, _C], [_P, _O, _G, _E, _W, _C],
                            inverse="followed_by", icon="Timeline", color="#b832cc",
                            quality_score=15),
    "followed_by": CoreEdge("Entity came before another (the target came next): an event, a work, "
                            "an office holder", [_P, _O, _G, _E, _W, _C], [_P, _O, _G, _E, _W, _C],
                            inverse="preceded_by", icon="Timeline", color="#b832cc",
                            quality_score=15),
    # participation and action
    "participates_in": CoreEdge("Person, organization or group takes part in an event, battle or "
                                "ceremony", _AGENTS, [_E], icon="EmojiEvents", color="#cc9132",
                                quality_score=25),
    "hosts": CoreEdge("Person, organization, group or place hosts an event (a reception, ball, "
                      "dinner, meeting or conference)", [_P, _O, _G, _L], [_E],
                      icon="Celebration", color="#41d67d"),
    "attends": CoreEdge("Person or group attends an event or an institution", [_P, _G], [_E, _O],
                        icon="Event", color="#41a6d6"),
    "commands": CoreEdge("Person or organization gives military or authority orders to a person, "
                         "unit or group", [_P, _O], [_P, _O, _G], icon="MilitaryTech",
                         color="#32cc8a"),
    "serves": CoreEdge("Person, organization or group serves, attends, or works for a person, "
                       "household, organization or place", _AGENTS, [*_AGENTS, _L], icon="Work",
                       color="#cc7d32", quality_score=25,
                       reason=("Replayed on the v3 corpus (audit wave 6) the role words as evidence "
                               "(valet, steward, footman) add two false edges: a servant named "
                               "beside someone he does not serve.")),
    "allied_with": CoreEdge("Person, organization, group or state is allied with another",
                            [*_AGENTS, _L], [*_AGENTS, _L], symmetric=True, icon="Handshake",
                            color="#61cc32", quality_score=25),
    "opposes": CoreEdge("Person, organization or group opposes another, or a policy, idea, law or "
                        "event", [*_AGENTS, _L], [*_AGENTS, _L, _C, _W, _E], icon="ThumbDown",
                        color="#8932cc", quality_score=25),
    "interacts_with": CoreEdge("Entity meets, talks to, deals with or acts on another (use a "
                               "specific label when one fits)", _ALL, _ALL, symmetric=True,
                               icon="SyncAlt", color="#bf32cc", quality_score=15),
    "influences": CoreEdge("Entity influences, affects, or impacts another", _ALL, _ALL,
                           icon="AutoAwesome", color="#32c7cc", quality_score=25),
    # works and ideas
    "author_of": CoreEdge("Person, organization or group wrote, composed or made a work", _AGENTS,
                          [_W], inverse="created_by", icon="Create", color="#32ccc6",
                          quality_score=25),
    "created_by": CoreEdge("Work, object, idea, event or organization was created, authored, "
                           "founded, or produced by a person, organization or group",
                           [_W, _J, _C, _E, _O], _AGENTS, inverse="author_of", icon="Create",
                           color="#32ccad", quality_score=25),
    "about": CoreEdge("Work is about, or has as its subject, an entity", [_W], _ALL,
                      icon="Article", color="#3270cc", quality_score=15),
    "references": CoreEdge("Work or person cites, alludes to, or invokes another entity, work or "
                           "idea", [_W, _P, _O], _ALL, icon="Link", color="#cacc32",
                           quality_score=15),
    "mentions": CoreEdge("Work or document mentions or refers to an entity in passing", [_W], _ALL,
                         icon="Article", color="#325dcc", quality_score=15),
    "describes": CoreEdge("Work, person or organization describes or depicts an entity",
                          [_W, _P, _O], _ALL, icon="Description", color="#3248cc",
                          quality_score=15),
    "belongs_to": CoreEdge("Entity belongs to, falls under or is classed in a group, organization, "
                           "category or topic", _ALL, [_O, _G, _C], icon="Category",
                           color="#3280cc", quality_score=15),
    "instance_of": CoreEdge("Entity is an instance, example, exemplar, or member of a category, "
                            "type, concept, or topic", _ALL, [_C], icon="Category",
                            color="#afcc32", quality_score=15),
    "associated_with": CoreEdge("Entity is associated or connected with another (use a specific "
                                "label when one fits)", _ALL, _ALL, symmetric=True,
                                icon="People", color="#32cc5b", quality_score=15),
}  # fmt: skip

CORE_LABELS: Final[frozenset[str]] = frozenset(CORE_EDGES)
"""The floor's relationship labels (canonical form, ``canonical_edge_label``)."""

FLOOR_NAME: Final[str] = "generic"
"""The floor plugin's name: stored rows, manifests and ``--domain generic`` mean "floor only"."""

NOT_RESCUE_KEYWORDS: Final[frozenset[str]] = frozenset({
    "he", "she", "him", "her", "his", "hers", "they", "them", "it", "a man", "a woman",
})  # fmt: skip
"""Words no rescue keyword may be (lowercase): a pronoun or a bare "a man" says nothing of the type.

Until 2026-10-07 the floor's Person keywords held ``he``, ``she``, ``a man`` and
``a woman`` (and biographical's Person ``he``, ``she``), so an untyped entity
whose description said "she sang" or "a city he loved" was rescued to
Person. The converter drops them, the type rescue ignores them and the
conformance test refuses a shipped plugin carrying one."""

FALLBACK_LABEL: Final[str] = "related_to"
"""The label used when no specific one applies; always a core label."""

FLOOR_LIMITS: Final[Mapping[str, int]] = {"max_entity_degree": 80, "max_same_source_type": 20}
"""The floor's ``extraction_limits`` (``FilteringConfig`` fields): a pack may only raise them."""

if FALLBACK_LABEL not in CORE_LABELS or len(CORE_LABELS) < 38:  # pragma: no cover - import guard
    msg = "CORE_LABELS must keep the fallback label and about 40 labels (spec decision 2)"
    raise OperationError(msg, operation="import_core_types")

CoreTypeMap = Mapping[str, tuple[str, str | None]]
"""Old template name (lowercase) -> ``(core type, subtype or None)``."""

_SYNONYMS: Final[frozenset[str]] = frozenset({"item"})
"""Old names that are the core type itself rather than a kind of it (no subtype)."""

# Old template name (as shipped in any plugin, compared case-insensitively) -> core type.
# The subtype is the name in snake_case (``military unit`` -> ``military_unit``), except a
# core type's own name and the _SYNONYMS, which have none. One row per distinct name the
# shipped plugins had as of 2026-10-07 (the conversion's input; a pack added since declares
# subtypes, not templates, so adds no row), plus a "<pack>:<name>" row where one pack means
# something else by a shared name (core_type_of(name, pack=...) reads it first).
_CORE_TYPE_OF: Final[Mapping[str, str]] = {
    "accessibility guideline": "Work",
    "achievement": "Event",  # review
    "agency": "Organization",
    "analyst": "Person",
    "anatomy": "Object",  # review
    "angelic being": "Person",  # review
    "anomalous object": "Object",
    "api reference": "Work",
    "argument": "Concept",
    "artifact": "Object",
    "assessment": "Work",
    "attack technique": "Concept",
    "author": "Person",
    "award": "Concept",  # review
    "benchmark": "Concept",  # review
    "bill": "Work",
    "biomarker": "Concept",  # review
    "cable": "Work",
    "campaign": "Event",
    "career": "Event",  # review
    "case": "Event",  # review
    "category": "Concept",
    "character": "Person",
    "charge": "Concept",  # review
    "chemical": "Object",  # review
    "class": "Object",  # review
    "classification marking": "Concept",  # review
    "clause": "Work",
    "clinical trial": "Event",
    "color": "Concept",  # review
    "color palette": "Work",  # review
    "commandment": "Concept",
    "communication": "Event",  # review
    "company": "Organization",
    "component": "Object",  # review
    "compound": "Object",  # review
    "concept": "Concept",
    "condition": "Concept",
    "configuration": "Object",  # review
    "configuration item": "Object",  # review
    "conflict": "Event",
    "constant": "Object",  # review
    "contract": "Work",
    "court": "Organization",
    "covenant": "Concept",  # review
    "creation": "Work",
    "crime scene": "Location",
    "cultural achievement": "Work",
    "cultural reference": "Concept",
    "currency": "Concept",  # review
    "dataset": "Work",
    "date": "Event",  # review
    "debate": "Event",
    "decorator": "Object",  # review
    "decree": "Work",
    "definition": "Concept",
    "deity": "Person",  # review
    "denomination": "Organization",  # review
    "design pattern": "Concept",
    "design principle": "Concept",
    "design system": "Work",
    "designer": "Person",
    "detection rule": "Object",  # review
    "diagnostic test": "Concept",  # review
    "diagram": "Work",
    "dialogue": "Work",
    "diplomatic relation": "Event",  # review
    "discipline": "Concept",
    "doctrine": "Concept",
    "dosage": "Concept",
    "drug": "Object",
    "dynasty": "Group",
    "earnings report": "Work",
    "economic event": "Event",
    "education": "Event",  # review
    "educator": "Person",
    "electoral district": "Location",
    "endpoint": "Concept",  # review
    "epistemological position": "Concept",
    "equation": "Concept",
    "equipment": "Object",
    "era": "Event",  # review
    "error code": "Concept",  # review
    "ethical theory": "Concept",
    "event": "Event",
    "evidence": "Object",  # review
    "example": "Concept",  # review
    "exception": "Object",  # review
    "exercise": "Work",
    "experiment": "Event",
    "exploit": "Object",
    "field": "Concept",
    "figure": "Work",
    "financial instrument": "Object",  # review
    "financial metric": "Concept",
    "financial record": "Work",
    "finding": "Concept",
    "foia case": "Work",  # review
    "forensic report": "Work",
    "formula": "Concept",
    "framework": "Concept",
    "function": "Object",  # review
    "fund": "Organization",  # review
    "gene": "Object",  # review
    "genre": "Concept",
    "glossary term": "Concept",
    "government agency": "Organization",
    "grid system": "Concept",
    "guideline": "Work",
    "heuristic": "Concept",
    "historical event": "Event",
    "historical figure": "Person",
    "human source": "Person",  # Denis 2026-10-08: informants, defectors, recruited assets (intelligence)
    "hypothesis": "Concept",
    "ideology": "Concept",
    "index": "Concept",  # review
    "indicator of compromise": "Object",  # review
    "industry": "Concept",
    "infrastructure": "Object",
    "innovation": "Concept",  # review
    "institution": "Organization",
    "instrument": "Object",
    "intelligence report": "Work",
    "interface": "Object",  # review
    "international organization": "Organization",
    "intrusion set": "Group",  # review
    "investigation": "Event",
    "investor": "Person",  # review
    "item": "Object",
    "judge": "Person",
    "jurisdiction": "Location",
    "law": "Work",
    "learning objective": "Concept",
    "learning path": "Work",  # review
    "legacy": "Concept",
    "legacy impact": "Concept",
    "legal action": "Event",
    "legal argument": "Concept",
    "legal doctrine": "Concept",
    "legal filing": "Work",
    "legal term": "Concept",
    "legislation": "Work",
    "lesson": "Work",
    "life event": "Event",
    "literary device": "Concept",
    "literary work": "Work",
    "location": "Location",
    "logical fallacy": "Concept",
    "malware": "Object",
    "manual": "Work",
    "market": "Organization",  # review
    "measure": "Concept",
    "measurement": "Concept",
    "mechanism of action": "Concept",
    "metaphysical claim": "Concept",
    "method": "Concept",
    "metric": "Concept",
    "military unit": "Organization",
    "miracle": "Event",
    "misconception": "Concept",
    "mitigation": "Concept",
    "mockup": "Work",
    "model": "Concept",
    "module": "Work",  # review (educational module; the technical sense is a code module)
    "movement": "Group",  # review
    "narrator": "Person",
    "news event": "Event",
    "note": "Concept",  # review
    "object": "Object",
    "obligation": "Concept",
    "operation": "Event",
    "organism": "Object",  # review
    "organization": "Organization",
    "outcome": "Concept",
    "package": "Object",  # review
    "parameter": "Object",  # review
    "party": "Person",  # review (a person or entity in legal proceedings)
    "pathogen": "Object",  # review
    "patient population": "Group",
    "person": "Person",
    "persona": "Person",  # review
    "personal relationship": "Concept",  # review
    "phenomenon": "Concept",
    "philosopher": "Person",
    "philosophical concept": "Concept",
    "philosophical era": "Event",  # review
    "philosophical problem": "Concept",
    "philosophical tradition": "Concept",
    "philosophical work": "Work",
    "philosophy": "Concept",
    "plot element": "Event",
    "policy": "Concept",  # review
    "political entity": "Organization",  # review (a state as an actor; countries as places are Location)
    "political event": "Event",
    "political figure": "Person",
    "political movement": "Group",  # review
    "political party": "Organization",
    "portfolio": "Object",  # review
    "practice": "Concept",
    "precedent": "Work",
    "prerequisite": "Concept",
    "primary source": "Work",
    "principle": "Concept",
    "procedure": "Concept",  # review (medical procedure and documented procedure)
    "process": "Concept",
    "product": "Object",
    "program": "Event",  # review
    "prophet": "Person",
    "protocol": "Concept",
    "provision": "Work",  # review
    "publication": "Work",  # review (news outlet in news; publication in scientific)
    "quote": "Work",
    "region": "Location",
    "regulation": "Work",
    "regulator": "Organization",
    "religion": "Concept",  # review
    "religious event": "Event",
    "religious figure": "Person",
    "religious law": "Work",  # review
    "religious tradition": "Concept",  # review
    "remedy": "Concept",
    "requirement": "Concept",
    "researcher": "Person",
    "residence": "Location",
    "resource": "Work",
    "right": "Concept",
    "risk": "Concept",
    "risk factor": "Concept",
    "route": "Object",  # review
    "rule": "Concept",
    "sacred place": "Location",
    "sacred text": "Work",
    "sanction": "Concept",  # review
    "school of thought": "Concept",
    "sect": "Group",  # review
    "section": "Work",
    "sector": "Concept",
    "security framework": "Work",  # review
    "security incident": "Event",
    "security researcher": "Person",
    "sensor": "Object",
    "service": "Object",
    "setting": "Location",
    "side effect": "Concept",
    "sighting": "Event",
    "skill": "Concept",
    "social group": "Group",
    "software": "Object",
    "source": "Person",  # review (an intelligence or news source; may be an asset)
    "species": "Concept",  # review
    "specification": "Work",
    "standard": "Work",
    "standards body": "Organization",
    "statement": "Work",  # review
    "statute": "Work",
    "step": "Concept",  # review
    "structural unit": "Work",
    "subject": "Concept",
    "symbol": "Concept",
    "symptom": "Concept",
    "target": "Organization",  # review
    "taxonomy": "Concept",
    "technology": "Object",  # review
    "territory": "Location",
    "testimony": "Work",
    "theme": "Concept",
    "theological concept": "Concept",
    "theological debate": "Event",
    "theory": "Concept",
    "thesis": "Concept",
    "thought experiment": "Concept",
    "threat actor": "Group",  # review (marked names_a_person; APT groups are collectives)
    "time period": "Event",  # review
    "tool": "Object",
    "topic": "Concept",
    "trade route": "Location",
    "transaction": "Event",
    "treatment": "Concept",
    "treaty": "Work",
    "type": "Concept",
    "typealias": "Object",  # review
    "typeface": "Work",  # review
    "user research method": "Concept",
    "variable": "Concept",
    "vehicle": "Object",
    "version": "Concept",  # review
    "vulnerability": "Concept",
    "weapon": "Object",
    "witness": "Person",
    "work": "Work",
    # pack-qualified rows: the same name, another meaning in that pack
    "news:publication": "Organization",  # review (a news outlet, not a published work)
    "technical:module": "Object",  # review (a code module, beside package and class)
    "technical:type": "Object",  # review (a struct, enum or generic type: a code construct)
    "intelligence:source": "Concept",  # Denis 2026-10-08: a collection source (a provenance); a person is human_source
    "political:political entity": "Location",  # Denis 2026-10-08: a state or nation; bodies are Organization subtypes
}

PACK_ALIASES: Final[Mapping[str, Mapping[str, str]]] = {
    "intelligence": {
        "Asset": "Human Source",
        "Informant": "Human Source",
        "Defector": "Human Source",
    },
    "political": {
        "Parliament": "Institution",
        "Legislature": "Institution",
        "Bloc": "International Organization",
        "Political Bloc": "International Organization",
        "Party": "Political Party",
    },
}
"""Written names a pack reads as one of its subtypes (Denis, 2026-10-08), beside its own aliases.

The mapping splits of the table review: intelligence's informants, defectors
and recruited assets are people (``Person``/``human_source``) while its
``Source`` stays a collection source (``Concept``); political bodies
(parliaments, blocs, parties) are ``Organization`` subtypes while a
``Political Entity`` is a state (``Location``). The converter
(``convert_packs``) writes these into each pack's ``type_aliases``, so the
rescue's alias step reads them; a pack's own alias of the same name is
replaced."""

_CORE_BY_LOWER: Final[Mapping[str, str]] = {t.lower(): t for t in CORE_TYPES}


def subtype_key(name: str) -> str:
    """A subtype name as stored in ``entity_subtype``: lowercase, spaces as ``_``."""
    return "_".join(name.strip().lower().split())


SUBTYPE_SEPARATOR: Final[str] = "/"
"""What joins a core type and a subtype in the type column the model writes (``Person/character``)."""


def qualified_type(core: str, subtype: str) -> str:
    """A subtype as the model writes it in the type column: ``Person/character``.

    The one writer of the form (the prompt's node lines and format example);
    :func:`split_qualified_type` is its reader.
    """
    return f"{core}{SUBTYPE_SEPARATOR}{subtype_key(subtype)}"


def split_qualified_type(written: str | None) -> tuple[str, str] | None:
    """``(core type, subtype key)`` of a written ``Core/subtype``; None for any other written type.

    The left side is read as a core type in any case (``person/Character`` is
    ``("Person", "character")``); a left side that is no core type, or an
    empty subtype, is not this form. Whether the subtype is one the packs
    offer, and under which core type, is the type rescue's one decision
    (``type_rescue.TypeVocabulary.decide``).
    """
    left, separator, right = (written or "").partition(SUBTYPE_SEPARATOR)
    if not separator:
        return None
    core = _CORE_BY_LOWER.get(name_key(left))
    subtype = subtype_key(right)
    if core is None or not subtype:
        return None
    return core, subtype


def _row(key: str, core: str) -> tuple[str, str | None]:
    """``(core type, subtype)`` for a table key: no subtype when the name is the core type or a synonym."""
    name = key.split(":", 1)[-1]
    if name in _CORE_BY_LOWER or name in _SYNONYMS:
        return core, None
    return core, subtype_key(name)


def name_key(name: str) -> str:
    """A name as the table keys it: lowercase, ``_`` read as a space (``military_unit``), spaces collapsed."""
    return " ".join(name.replace("_", " ").strip().lower().split())


_SUBTYPE_OF: Final[CoreTypeMap] = {name: _row(name, core) for name, core in _CORE_TYPE_OF.items()}
"""The mapping table: old template name (lowercase) -> ``(core type, subtype or None)``."""


def core_type_of(name: str, pack: str | Sequence[str] | None = None) -> tuple[str, str | None]:
    """The core type and subtype an old template name maps to; KeyError for a name not in the table.

    The one precedence of the table: a core type's own name is itself; with
    ``pack`` (one pack name, or a stack's pack names in stack order), the
    first pack-qualified row (``"<pack>:<name>"``) wins over the plain one.
    The name is read case-insensitively, ``_`` as a space, so the subtype
    key form (``military_unit``) is the name too. Unknown names are refused
    rather than guessed: the type rescue decides what to do with a type the
    table does not know.
    """
    key = name_key(name)
    if key in _CORE_BY_LOWER:
        return _CORE_BY_LOWER[key], None
    packs = (pack,) if isinstance(pack, str) else tuple(pack or ())
    for each in packs:
        qualified = _SUBTYPE_OF.get(f"{name_key(each)}:{key}")
        if qualified is not None:
            return qualified
    return _SUBTYPE_OF[key]


def is_core_type(name: str) -> bool:
    """Whether ``name`` is exactly one of the :data:`CORE_TYPES`."""
    return name in CORE_TYPES


def mapping_table() -> CoreTypeMap:
    """The whole mapping table (old name, lowercase -> ``(core type, subtype)``), read-only.

    Pack-qualified keys are ``"<pack>:<name>"``.
    """
    return _SUBTYPE_OF


__all__ = [
    "CORE_EDGES",
    "CORE_LABELS",
    "CORE_TYPES",
    "FALLBACK_LABEL",
    "FLOOR_LIMITS",
    "FLOOR_NAME",
    "NOT_RESCUE_KEYWORDS",
    "PACK_ALIASES",
    "SUBTYPE_SEPARATOR",
    "CoreEdge",
    "CoreTypeMap",
    "core_type_of",
    "is_core_type",
    "mapping_table",
    "name_key",
    "qualified_type",
    "split_qualified_type",
    "subtype_key",
]
