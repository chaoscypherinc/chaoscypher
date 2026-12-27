# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Memory packs: a scope exported as ``.ccx`` comes back as memories in an empty engine.

The pack carries each memory's ``by``, ``scope`` and ``valid_from``, the relations' citations and
the closures its memories made (spec 2026-10-20, slice 7 and § 8b): the imported memories answer
``recall``, ``list_memories`` and ``digest`` with the same text, can be forgotten, and supersede.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ccx
import pytest

from chaoscypher_core.mcp.memory import memory_handle, remove_source
from chaoscypher_core.mcp.memory_link import link_repository
from chaoscypher_core.mcp.memory_pack import export_memory_pack
from chaoscypher_core.models import MemoryLinkState
from chaoscypher_core.operations.importing.imported_source_handler import index_imported_package
from chaoscypher_core.services.export import CcxExporter
from chaoscypher_core.services.export.file_names import (
    file_named_documents,
    names_on_entities,
    without_file_names,
)
from chaoscypher_core.services.package.importer import CcxImporter, ImportOptions
from tests.unit.mcp.memory_world import build_world, call, memory_sources
from tests.unit.mcp.test_memory_supersession import LYON, PARIS, SCRIPT


WORK_PARIS = {**PARIS, "scope": "work"}
WORK_LYON = {**LYON, "scope": "work"}
HOME_BORIS = {
    "text": "Boris Drubetskoy walked through the garden",
    "by": "bob",
    "valid_from": "2026-10-01",
    "scope": "home",
}
QUESTION = {"query": "Where does Pierre live?"}
DIGEST = {"since": "2026-01-01"}


async def import_pack(world: SimpleNamespace, data: bytes) -> None:
    """``package load``'s two steps: the import, then the search indexing of what it brought."""
    database = world.engine.settings.current_database
    importer = CcxImporter(
        graph_repository=world.graph,
        sources_repository=world.storage,
        settings=world.engine.settings,
    )
    stats = await importer.import_from_bytes(data, ImportOptions(database_name=database))
    assert not stats.errors, stats.errors
    await index_imported_package(
        imported_source_ids=stats.imported_source_ids,
        imported_node_ids=stats.imported_node_ids,
        storage_adapter=world.storage,
        graph_repository=world.graph,
        indexing_service=world.engine.indexing_service,
        search_repository=world.search,
        database_name=database,
    )


@pytest.fixture
async def origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[SimpleNamespace]:
    w = build_world(tmp_path / "origin", monkeypatch, script=SCRIPT)
    await call(w.server, "remember", WORK_PARIS)
    await call(w.server, "remember", WORK_LYON)
    yield w
    w.engine.close()


@pytest.fixture
def target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[SimpleNamespace]:
    w = build_world(tmp_path / "target", monkeypatch, script=SCRIPT)
    yield w
    w.engine.close()


def handle_of(world: SimpleNamespace, text: str) -> str:
    rows = memory_sources(world.storage)
    ids = [r["id"] for r in rows]
    for r in rows:
        chunks, _ = world.storage.get_chunks_by_source(r["id"], page_size=1)
        if chunks and chunks[0]["content"] == text:
            return memory_handle(r["id"], ids)
    raise AssertionError(text)


async def test_an_imported_scope_answers_with_the_same_text(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    before = [
        await call(origin.server, "recall", QUESTION),
        await call(origin.server, "list_memories", {}),
        await call(origin.server, "digest", DIGEST),
    ]
    await import_pack(target, export_memory_pack(origin.engine, scope="work"))
    after = [
        await call(target.server, "recall", QUESTION),
        await call(target.server, "list_memories", {}),
        await call(target.server, "digest", DIGEST),
    ]
    assert "[alice 2026-10-20]\n  User: Pierre Bezukhov moved to Lyon." in before[0]
    assert "replaced" in before[2]
    # the same chats with the same lines; two chats the search scores equal come in the
    # order of their new ids (internal/TODO.md, recall's tie order)
    assert _chats(after[0]) == _chats(before[0])
    assert after[1:] == before[1:]


def _chats(text: str) -> list[str]:
    """Recall's text as its blocks, each from a ``[`` header to the next, sorted."""
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if line.startswith("[") or not blocks:
            blocks.append([])
        blocks[-1].append(line)
    return sorted("\n".join(b) for b in blocks)


async def test_an_imported_memory_keeps_its_provenance(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    await import_pack(target, export_memory_pack(origin.engine, scope="work"))
    rows = sorted(memory_sources(target.storage), key=lambda r: r["valid_from"])
    assert [
        (r["source_type"], r["memory_by"], r["memory_scope"], r["valid_from"]) for r in rows
    ] == [("memory", "alice", "work", "2026-03-02"), ("memory", "alice", "work", "2026-10-20")]


async def test_only_the_scope_travels(origin: SimpleNamespace, target: SimpleNamespace) -> None:
    await call(origin.server, "remember", HOME_BORIS)
    await import_pack(target, export_memory_pack(origin.engine, scope="work"))
    assert {r["memory_scope"] for r in memory_sources(target.storage)} == {"work"}
    listed = await call(target.server, "list_memories", {})
    assert "Boris" not in listed


async def test_no_scope_exports_every_memory(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    await call(origin.server, "remember", HOME_BORIS)
    await import_pack(target, export_memory_pack(origin.engine, scope=None))
    assert {r["memory_scope"] for r in memory_sources(target.storage)} == {"work", "home"}


async def test_forgetting_the_imported_lyon_memory_reopens_paris(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    await import_pack(target, export_memory_pack(origin.engine, scope="work"))
    handle = handle_of(target, LYON["text"])
    text = await call(target.server, "forget", {"handle": handle, "confirm": True})
    assert text.splitlines()[0] == f"Forgotten {handle}: 1 facts removed, 0 kept."
    (paris,) = [e for e in target.graph.list_edges() if e.label == "located_in"]
    assert paris.valid_to is None  # open again
    answer = await call(target.server, "recall", QUESTION)
    assert "moved to Paris." in answer and "Lyon" not in answer


async def test_an_imported_memory_is_superseded_by_a_later_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: SimpleNamespace
) -> None:
    paris_only = build_world(tmp_path / "paris", monkeypatch, script=SCRIPT)
    try:
        await call(paris_only.server, "remember", WORK_PARIS)
        data = export_memory_pack(paris_only.engine, scope="work")
    finally:
        paris_only.engine.close()
    await import_pack(target, data)
    text = await call(target.server, "remember", WORK_LYON)
    assert (
        "Changed: Pierre Bezukhov located_in Paris [alice 2026-03-02] -> Lyon [alice 2026-10-20]. "
        "Both kept." in text.splitlines()
    )


async def test_the_pack_is_titled_by_its_scope(origin: SimpleNamespace) -> None:
    assert ccx.open_package(export_memory_pack(origin.engine, scope="work")).manifest.title == (
        "memory:work"
    )
    assert ccx.open_package(export_memory_pack(origin.engine, scope=None)).manifest.title == (
        "memory:all"
    )
    titled = export_memory_pack(origin.engine, scope="work", title="Pierre's moves")
    assert ccx.open_package(titled).manifest.title == "Pierre's moves"


async def test_an_imported_document_stays_an_imported_source(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    """A document is no memory: it comes back as an ``imported`` source, its relations attested."""
    await origin.engine.process_document("Pierre Bezukhov was born in Moscow.", filename="book.txt")
    (book,) = [
        r for r in origin.storage.list_sources(page_size=10)[0] if r["source_type"] != "memory"
    ]
    exporter = CcxExporter(
        graph_repository=origin.graph,
        sources_repository=origin.storage,
        settings=origin.engine.settings,
    )
    await import_pack(target, exporter.export(source_ids=[book["id"]], include_embeddings=False))
    (row,) = target.storage.list_sources(page_size=10)[0]
    assert (row["source_type"], row["memory_by"], row["valid_from"]) == ("imported", None, None)
    (born_in,) = [e for e in target.graph.list_edges() if e.label == "born_in"]
    assert list(target.graph.edge_members(born_in.id)) == [row["id"]]
    assert born_in.valid_from is None
    answer = await call(target.server, "recall", {"query": "Where was Pierre born?"})
    # the pack's name is the source's title; a titleless upload goes by its file name
    assert answer == 'Passages:\n  [pack book.txt] "Pierre Bezukhov was born in Moscow."'


async def test_an_imported_memory_reads_as_linked(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    grey = "The weather was grey."
    await call(origin.server, "remember", {"text": grey, "scope": "work"})
    await import_pack(target, export_memory_pack(origin.engine, scope="work"))
    repo = link_repository(target.engine)
    states = {}
    for row in memory_sources(target.storage):
        link = repo.read_link_row(row["id"])
        assert link is not None
        states[link.full_text] = link.state
    assert states == {
        PARIS["text"]: MemoryLinkState.LINKED,
        LYON["text"]: MemoryLinkState.LINKED,
        grey: MemoryLinkState.LINKED_EMPTY,  # attests no node, as at its origin
    }
    listed = await call(target.server, "list_memories", {})
    assert [line for line in listed.splitlines() if not line.endswith('"')] == [
        next(line for line in listed.splitlines() if grey in line)
    ]


async def test_imported_edges_have_a_home_and_their_memorys_date_without_a_rebuild(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    """The importer homes each edge it writes and dates it itself: no release keys on a home
    the rebuild may or may not write (an edge with no home is no person's).
    """
    from chaoscypher_core.services.graph.management import release

    def no_rebuild(*_args: object, **_kwargs: object) -> release.Rebuilt:
        return release.Rebuilt(changed_node_ids=frozenset(), endpoint_ids=frozenset())

    with patch.object(release, "rebuild_from_members", no_rebuild):
        await import_pack(target, export_memory_pack(origin.engine, scope="work"))

    edges = target.graph.list_edges()
    members = {e.id: set(target.graph.edge_members(e.id)) for e in edges}
    assert edges and all(e.source_id in members[e.id] for e in edges)
    assert {str(e.valid_from) for e in edges if e.label == "located_in"} == {
        PARIS["valid_from"],
        LYON["valid_from"],
    }
    assert not any(e.person_made for e in edges)


async def test_forgetting_an_imported_memory_removes_its_edges(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    await import_pack(target, export_memory_pack(origin.engine, scope="work"))
    lyon = [e for e in target.graph.list_edges() if e.label == "located_in"]
    assert len(lyon) == 2

    await call(
        target.server, "forget", {"handle": handle_of(target, LYON["text"]), "confirm": True}
    )

    labels = {
        target.graph.get_node(e.target_node_id, include_embedding=False).label
        for e in target.graph.list_edges()
    }
    assert "Lyon" not in labels and "Paris" in labels


async def test_deleting_an_imported_document_removes_its_edges_when_their_ends_survive(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    born = "Pierre Bezukhov was born in Moscow."
    await origin.engine.process_document(born, filename="book.txt")
    (book,) = [
        r for r in origin.storage.list_sources(page_size=10)[0] if r["source_type"] != "memory"
    ]
    exporter = CcxExporter(
        graph_repository=origin.graph,
        sources_repository=origin.storage,
        settings=origin.engine.settings,
    )
    await import_pack(target, exporter.export(source_ids=[book["id"]], include_embeddings=False))
    (imported,) = target.storage.list_sources(page_size=10)[0]
    visit = "Pierre Bezukhov visited Moscow."
    target.llm.script[visit] = (
        "E|Pierre Bezukhov|Person|Pierre|0.9|S1|A count\nE|Moscow|Location||0.9|S1|A city\n",
        "R|0|1|travelled_to|0.9|S1|Pierre Bezukhov visited Moscow\n",
    )
    await call(target.server, "remember", {"text": visit, "by": "alice"})

    await remove_source(target.engine, imported["id"])

    labels = {e.label for e in target.graph.list_edges()}
    assert "born_in" not in labels and "travelled_to" in labels
    nodes = {n.label for n in target.graph.list_nodes(limit=100, include_embedding=False)}
    assert {"Pierre Bezukhov", "Moscow"} <= nodes


async def test_a_second_package_citing_an_edge_keeps_its_first_home(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    """The importer homes an edge only when it has none: a second package whose source
    cites the same edge attests it, and its first home stays (as nodes are homed).
    """
    born = "Pierre Bezukhov was born in Moscow."
    for name in ("first.txt", "second.txt"):  # two documents, one merged fact
        await origin.engine.process_document(born, filename=name)
    books = [
        r for r in origin.storage.list_sources(page_size=10)[0] if r["source_type"] != "memory"
    ]
    exporter = CcxExporter(
        graph_repository=origin.graph,
        sources_repository=origin.storage,
        settings=origin.engine.settings,
    )
    first, second = (exporter.export(source_ids=[b["id"]], include_embeddings=False) for b in books)
    await import_pack(target, first)
    (born_in,) = [e for e in target.graph.list_edges() if e.label == "born_in"]
    home = born_in.source_id
    assert home is not None

    await import_pack(target, second)

    (after,) = [e for e in target.graph.list_edges() if e.label == "born_in"]
    assert after.id == born_in.id and after.source_id == home
    assert len(target.graph.edge_members(after.id)) == 2


async def test_a_full_export_never_carries_a_memorys_made_up_file_name(
    origin: SimpleNamespace,
) -> None:
    """The document's own file name goes out; the ones ``remember`` makes up do not."""
    await origin.engine.process_document("Pierre Bezukhov was born in Moscow.", filename="book.txt")
    made_up = [r["filename"] for r in memory_sources(origin.storage)]
    assert len(made_up) == 2 and all(made_up)
    exporter = CcxExporter(
        graph_repository=origin.graph,
        sources_repository=origin.storage,
        settings=origin.engine.settings,
    )
    package = ccx.open_package(exporter.export())
    everything = b"\n".join(package.container.read(name) for name in package.container.names())
    assert b"book.txt" in everything
    assert [name for name in made_up if name.encode() in everything] == []
    assert exporter.file_named == file_named_documents(package) == ["book.txt"]


async def test_file_names_can_be_left_out_at_export_and_later(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    await origin.engine.process_document("Pierre Bezukhov was born in Moscow.", filename="book.txt")
    exporter = CcxExporter(
        graph_repository=origin.graph,
        sources_repository=origin.storage,
        settings=origin.engine.settings,
    )
    named = exporter.export()
    without = ccx.open_package(exporter.export(include_file_names=False))
    assert (exporter.file_named, file_named_documents(without)) == ([], [])
    stripped = ccx.open_package(without_file_names(ccx.open_package(named)))
    assert stripped.validate().ok
    for package in (without, stripped):
        assert b"book.txt" not in package.container.read("sources.jsonl")
    assert len(stripped.sources()) == len(ccx.open_package(named).sources())
    # an import keeps it a file name, so the next export lists it again
    await import_pack(target, named)
    again = CcxExporter(
        graph_repository=target.graph,
        sources_repository=target.storage,
        settings=target.engine.settings,
    )
    again.export()
    assert again.file_named == ["book.txt"]


async def test_an_imported_documents_own_title_outlives_the_file_names(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    """The next export leaves out the file name of the one, and keeps the title of the other."""
    for name in ("named.txt", "layoffs.txt"):
        await origin.engine.process_document("Pierre Bezukhov was born in Moscow.", filename=name)
    (named,) = [
        r for r in origin.storage.list_sources(page_size=10)[0] if r["filename"] == "named.txt"
    ]
    origin.storage.update_source(named["id"], {"title": "The Book"})
    exporter = CcxExporter(
        graph_repository=origin.graph,
        sources_repository=origin.storage,
        settings=origin.engine.settings,
    )
    await import_pack(target, exporter.export())

    again = CcxExporter(
        graph_repository=target.graph,
        sources_repository=target.storage,
        settings=target.engine.settings,
    )
    package = ccx.open_package(again.export(include_file_names=False))
    assert [r["title"] for r in package.sources() if r.get("title")] == ["The Book"]
    again.export()
    assert again.file_named == ["layoffs.txt"]


async def test_an_older_packages_file_names_on_entities_are_found_and_left_out(
    origin: SimpleNamespace,
) -> None:
    """Up to 0.8 the name was on every entity, whatever the document's title.

    An upload's title was its file name there too, with nothing to mark it.
    """
    exporter = CcxExporter(
        graph_repository=origin.graph,
        sources_repository=origin.storage,
        settings=origin.engine.settings,
    )
    package = ccx.open_package(exporter.export())
    graphs = package.graph_documents()
    for graph in graphs:
        for entity in graph.doc["@graph"]:
            entity["source_document_name"] = "private.txt"
    package.graph_documents = lambda: graphs
    builder = ccx.PackageBuilder.from_package(package)
    for n, title in enumerate(("private.txt", "A title of its own")):
        builder.add_source({"@id": f"ccx:source/{n}", "@type": "ccx:Source", "title": title})
    old = ccx.open_package(builder.build())
    assert names_on_entities(old) == file_named_documents(old) == ["private.txt"]

    kept = ccx.open_package(without_file_names(old, keep_titles=True))
    assert (names_on_entities(kept), file_named_documents(kept)) == ([], ["private.txt"])

    clean = ccx.open_package(without_file_names(old))
    assert (names_on_entities(clean), file_named_documents(clean)) == ([], [])
    assert not any(b"private.txt" in clean.container.read(n) for n in clean.container.names())
    assert [r.get("title") for r in clean.sources()] == [None, "A title of its own"]


async def test_an_imported_entity_names_its_local_document(
    origin: SimpleNamespace, target: SimpleNamespace
) -> None:
    await origin.engine.process_document("Pierre Bezukhov was born in Moscow.", filename="book.txt")
    exporter = CcxExporter(
        graph_repository=origin.graph,
        sources_repository=origin.storage,
        settings=origin.engine.settings,
    )
    await import_pack(target, exporter.export())
    (moscow,) = [n for n in target.graph.list_nodes(limit=100) if n.label == "Moscow"]
    assert moscow.properties["source_document_name"] == "book.txt"
