# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""After ``forget`` no file holds the memory's words: read off the bytes on disk, not the API.

The real engine, the fact extractor and the real completion cache (over a scripted model that
answers as a seeded Ollama one). Every file of the data directory is read raw, the caches'
compressed answers decompressed, after the forget and while the engine is still open.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
import sqlite3
from collections.abc import Generator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaoscypher_core.adapters.sqlite.engine import evict_engine, get_engine
from chaoscypher_core.adapters.sqlite.erasure import erase_free_space_once, owe
from chaoscypher_core.adapters.sqlite.models import GraphSnapshot
from chaoscypher_core.adapters.sqlite.repos import GraphSnapshotRepository
from chaoscypher_core.adapters.sqlite.repos.memory_link import MemoryLinkRepository
from chaoscypher_core.adapters.sqlite.repos.search import SearchRepository
from chaoscypher_core.cache.sqlite_store import read_entries
from chaoscypher_core.cache.store import CacheEntry, decode_value, encode_value
from chaoscypher_core.cache.wiring import open_store, wrap_chat, wrap_embedding
from chaoscypher_core.mcp.memory import remove_source
from chaoscypher_core.mcp.memory_erase import (
    CACHE_LEFT,
    COPIES_STAY,
    FREE_SPACE_LEFT,
    INDEX_LEFT,
    LOG_LEFT,
    OLD_PAGES_LEFT,
)
from chaoscypher_core.mcp.memory_seed import memory_rows
from chaoscypher_core.services.graph.management import release
from chaoscypher_core.services.graph.snapshot.build_service import BuildGraphSnapshotService
from chaoscypher_core.services.sources.engine.deduplication.embedding_generator import (
    node_embedding_text,
)
from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
    AIEntityExtractor,
)
from chaoscypher_core.testing.embedding import FakeEmbeddingProvider
from chaoscypher_core.utils.sqlite_erase import truncate_wal
from tests.unit.mcp.memory_facts_world import FactLLM, cleanup, facts_world
from tests.unit.mcp.memory_world import build_world, call


FORGOTTEN = "User: I live in Zubrowkagrad."
KEPT = "User: I love cycling."
WORD = "zubrowkagrad"  # as FTS5 stores it too: lower case, no ending the stemmer cuts


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    llm = FactLLM(
        extract={
            "Zubrowkagrad": "F|user|lives_in|Zubrowkagrad|1",
            "cycling": "F|user|likes|cycling|1",
        }
    )
    llm.config = {"chat_provider": "ollama", "seed": 42, "ai_temperature": 0.0}  # type: ignore[attr-defined]
    llm.chat_model = "gemma4:4b"  # type: ignore[attr-defined]
    w = facts_world(tmp_path, monkeypatch, llm)
    cached = wrap_chat(llm, w.engine.settings)
    monkeypatch.setattr(AIEntityExtractor, "_get_llm_provider", lambda self: cached)
    yield w
    w.engine.close()
    cleanup()


async def _remember(world: SimpleNamespace, text: str) -> str:
    """Remember ``text``; its handle."""
    answer = await call(world.server, "remember", {"text": text, "by": "alice"})
    found = re.search(r"\(memory ([0-9a-f]+)\)", answer)
    assert found is not None and "Facts:" in answer, answer
    return found.group(1)


async def _forget(world: SimpleNamespace, handle: str) -> list[str]:
    text = await call(world.server, "forget", {"handle": handle, "confirm": True})
    lines = text.splitlines()
    assert lines[0] == f"Forgotten {handle}: 1 facts removed, 0 kept."
    return lines[1:]


def _holding(word: str, *roots: Path) -> list[str]:
    """The files under ``roots`` whose bytes, or whose cached answers, hold ``word``."""
    found = []
    for path in sorted(p for root in roots for p in root.rglob("*") if p.is_file()):
        if word.encode() in path.read_bytes().lower():
            found.append(path.name)
        if path.name in ("completions.db", "embeddings.db"):
            answers = [str(decode_value(e.value)).lower() for _ns, _key, e in read_entries(path)]
            if any(word in a for a in answers):
                found.append(f"{path.name} (an answer)")
    return found


def _to_the_file(world: SimpleNamespace) -> None:
    """Move the write-ahead log into the database file, as SQLite does on its own over time."""
    raw = get_engine(world.storage.db_path).raw_connection()
    try:
        assert truncate_wal(raw.driver_connection)
    finally:
        raw.close()


async def test_no_file_holds_a_forgotten_memorys_words(
    world: SimpleNamespace, tmp_path: Path, llm_cache_in_tmp: Path
) -> None:
    handle = await _remember(world, FORGOTTEN)
    await _remember(world, KEPT)
    _to_the_file(world)  # the words are in the database file: its free pages count too
    assert _holding(WORD, tmp_path) == ["app.db"]

    assert await _forget(world, handle) == [COPIES_STAY]

    assert _holding(WORD, tmp_path, llm_cache_in_tmp) == []
    # the other memory lost nothing
    assert "app.db" in " ".join(_holding("cycling", tmp_path))
    assert "I love cycling." in await call(world.server, "recall", {"query": "cycling"})
    assert "likes cycling" in await call(world.server, "facts", {"about": "alice"})


async def test_a_memorys_answers_never_reach_the_cache(
    world: SimpleNamespace, llm_cache_in_tmp: Path
) -> None:
    await _remember(world, FORGOTTEN)
    assert world.llm.calls  # the model was asked, through the cache's wrapper
    stats = open_store(world.engine.settings, "completions").stats("completions", 1)
    assert (stats.entries, stats.bypasses) == (0, len(world.llm.calls))
    assert _holding(WORD, llm_cache_in_tmp) == []


async def test_forget_erases_the_answers_an_older_build_cached(
    world: SimpleNamespace, llm_cache_in_tmp: Path
) -> None:
    """The entries a build that cached a memory's link left; what ran at another time stays."""

    def put(key: str, text: str) -> None:
        value = encode_value({"content": text})
        store.put("completions", key, CacheEntry(value, "b", "other", True, 1, len(value)))

    store = open_store(world.engine.settings, "completions")
    put("before", "E|A document's entity")
    handle = await _remember(world, FORGOTTEN)
    put("link", "F|user|lives_in|Zubrowkagrad|1")
    with closing(sqlite3.connect(llm_cache_in_tmp / "completions.db")) as con, con:
        # as the older build left the file: no mark, and the answer stored during the link
        con.execute("DELETE FROM meta WHERE k != 'schema_version'")
        con.execute("UPDATE entries SET created_at = 1, last_hit_at = 1 WHERE key = 'before'")
        [linked] = (
            sqlite3.connect(world.storage.db_path)
            .execute("SELECT unixepoch(memory_linked_at, 'subsec') FROM sources")
            .fetchone()
        )
        con.execute(
            "UPDATE entries SET created_at = ?, last_hit_at = ? WHERE key = 'link'",
            (linked - 0.001, linked - 0.001),
        )
    assert _holding(WORD, llm_cache_in_tmp) != []

    assert await _forget(world, handle) == [COPIES_STAY]

    assert _holding(WORD, llm_cache_in_tmp) == []
    assert store.get("completions", "before") is not None


async def test_forget_erases_the_vectors_made_outside_the_memorys_own_calls(
    world: SimpleNamespace,
) -> None:
    """A re-embed of the whole database caches a memory's chunks and names like any other."""
    handle = await _remember(world, FORGOTTEN)
    [row] = memory_rows(world.engine)
    chunks, _ = world.storage.get_chunks_by_source(row["id"])
    nodes = [world.graph.get_node(i) for i in world.graph.member_node_ids(row["id"])]
    texts = {chunk["content"] for chunk in chunks} | {node_embedding_text(n) for n in nodes}
    assert len([t for t in texts if WORD in t.lower()]) >= 2  # the chunk and the place's node
    inner = FakeEmbeddingProvider(dimensions=8)
    provider = wrap_embedding(inner, world.engine.settings)
    await provider.batch_embed([*texts, "a document's chunk"])
    store = open_store(world.engine.settings, "embeddings")
    assert store.stats("embeddings", 1).entries == len(texts) + 1

    assert await _forget(world, handle) == [COPIES_STAY]

    assert store.stats("embeddings", 1).entries == 1
    calls = inner.call_count
    await provider.batch_embed(["a document's chunk"])
    assert inner.call_count == calls  # the document's vector is still served


async def test_vectors_that_cannot_be_erased_never_keep_the_answers(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> bool:
        msg = "locked"
        raise sqlite3.OperationalError(msg)

    asked: list[object] = []

    def answers(*args: object) -> bool:
        asked.append(args)
        return True

    monkeypatch.setattr("chaoscypher_core.cache.wiring.erase_vectors", broken)
    monkeypatch.setattr("chaoscypher_core.cache.wiring.erase_between", answers)
    handle = await _remember(world, FORGOTTEN)
    assert await _forget(world, handle) == [CACHE_LEFT, COPIES_STAY]
    assert len(asked) == 1


async def test_forget_drops_the_stored_graph_snapshot(world: SimpleNamespace) -> None:
    """It lists node names; the dashboard builds it again when it finds none."""
    handle = await _remember(world, FORGOTTEN)
    session = world.storage.session
    session.add(
        GraphSnapshot(database_name=world.engine.database_name, payload_json='{"n":"Zubrowkagrad"}')
    )
    session.commit()
    await _forget(world, handle)
    session.expire_all()
    assert session.get(GraphSnapshot, world.engine.database_name) is None


async def test_a_log_another_reader_holds_is_told_and_erased_later(
    world: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("chaoscypher_core.utils.sqlite_erase.TRUNCATE_WAIT_MS", 50)
    handle = await _remember(world, FORGOTTEN)
    with closing(sqlite3.connect(world.storage.db_path)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM sources").fetchone()  # holds its view of the log
        assert await _forget(world, handle) == [LOG_LEFT, COPIES_STAY]
        assert world.search.erase_owed
    await call(world.server, "list_memories", {})  # any memory call pays what is owed
    assert not world.search.erase_owed
    assert _holding(WORD, tmp_path) == []


async def test_a_step_that_fails_is_told_and_the_memory_is_still_forgotten(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> None:
        msg = "locked"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr(type(world.search), "_sync_node_fulltext", broken)
    monkeypatch.setattr("chaoscypher_core.cache.wiring.erase_between", broken)
    handle = await _remember(world, FORGOTTEN)
    assert await _forget(world, handle) == [CACHE_LEFT, INDEX_LEFT, COPIES_STAY]
    assert "Nothing remembered yet." in await call(world.server, "list_memories", {})


async def test_a_forget_stopped_after_the_delete_commits_leaves_no_words(
    world: SimpleNamespace,
    tmp_path: Path,
    llm_cache_in_tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The client goes away while the released graph is refreshed: the first await after it."""
    handle = await _remember(world, FORGOTTEN)
    reached = asyncio.Event()

    async def never(*_args: object, **_kwargs: object) -> None:
        reached.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(release, "refresh_released_graph", never)
    forget = asyncio.ensure_future(
        call(world.server, "forget", {"handle": handle, "confirm": True})
    )
    await asyncio.wait_for(reached.wait(), 30)
    forget.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await forget
    assert _holding(WORD, tmp_path, llm_cache_in_tmp) == []


async def test_a_process_killed_after_the_delete_commits_is_finished_on_the_next_open(
    world: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Killed(BaseException):
        pass

    def killed(*_args: object, **_kwargs: object) -> None:
        raise Killed

    handle = await _remember(world, FORGOTTEN)
    _to_the_file(world)
    row_id = next(r["id"] for r in memory_rows(world.engine) if r["id"].startswith(handle))
    with monkeypatch.context() as patch:
        patch.setattr(type(world.search), "erase_deleted_text", killed)
        with pytest.raises(Killed):
            await remove_source(world.engine, row_id)
    assert _holding(WORD, tmp_path) != []

    world.engine.close()
    evict_engine(world.storage.db_path)
    reopened = SearchRepository(
        get_engine(world.storage.db_path), vector_dim=world.search.vector_dim
    )

    assert not reopened.erase_owed
    assert _holding(WORD, tmp_path) == []


async def test_deleting_a_memory_as_a_source_clears_its_words_too(
    world: SimpleNamespace, tmp_path: Path
) -> None:
    handle = await _remember(world, FORGOTTEN)
    row_id = next(r["id"] for r in memory_rows(world.engine) if r["id"].startswith(handle))
    await remove_source(world.engine, row_id)
    assert _holding(WORD, tmp_path) == []


async def test_a_memory_whose_link_row_cannot_be_read_is_still_cleared(
    world: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handle = await _remember(world, FORGOTTEN)
    monkeypatch.setattr(MemoryLinkRepository, "read_link_row", lambda _self, _id: None)
    assert await _forget(world, handle) == [CACHE_LEFT, COPIES_STAY]
    assert _holding(WORD, tmp_path) == []


async def test_until_the_file_was_compacted_the_answer_says_so(
    world: SimpleNamespace, tmp_path: Path
) -> None:
    """A build without ``secure_delete`` left the memory's words in the file's free space."""
    handle = await _remember(world, FORGOTTEN)
    with closing(sqlite3.connect(world.storage.db_path)) as con, con:
        con.execute("PRAGMA secure_delete = OFF")  # some SQLite builds have it on by default
        con.execute("DELETE FROM search_metadata WHERE key = 'free_space_erased'")
        con.execute("CREATE TABLE old (t TEXT)")
        con.executemany("INSERT INTO old VALUES (?)", [(f"{FORGOTTEN} {n}",) for n in range(500)])
        con.commit()
        con.execute("DROP TABLE old")
    _to_the_file(world)

    assert await _forget(world, handle) == [FREE_SPACE_LEFT, COPIES_STAY]
    assert _holding(WORD, tmp_path) == ["app.db"]

    await _remember(world, KEPT)
    erase_free_space_once(world.storage.db_path)  # the next open

    assert _holding(WORD, tmp_path) == []
    assert await _forget(world, await _remember(world, FORGOTTEN)) == [COPIES_STAY]
    assert "I love cycling." in await call(world.server, "recall", {"query": "cycling"})


async def test_a_rewritten_file_another_reader_holds_asks_to_close_that_program(
    world: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compacting again would not help: only the log is left to empty."""
    monkeypatch.setattr("chaoscypher_core.utils.sqlite_erase.TRUNCATE_WAIT_MS", 50)
    handle = await _remember(world, FORGOTTEN)
    with closing(sqlite3.connect(world.storage.db_path)) as con, con:
        con.execute(
            "UPDATE search_metadata SET value = 'rewritten' WHERE key = 'free_space_erased'"
        )
    with closing(sqlite3.connect(world.storage.db_path)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM sources").fetchone()
        assert await _forget(world, handle) == [LOG_LEFT, OLD_PAGES_LEFT, COPIES_STAY]
    assert "db compact" not in OLD_PAGES_LEFT
    await call(world.server, "list_memories", {})  # as the answer says
    assert _holding(WORD, tmp_path) == []
    assert await _forget(world, await _remember(world, FORGOTTEN)) == [COPIES_STAY]


def test_a_snapshot_read_before_a_delete_is_not_stored_after_it(world: SimpleNamespace) -> None:
    engine = get_engine(world.storage.db_path)
    snapshots = GraphSnapshotRepository(engine)
    seen = snapshots.last_delete()
    built = BuildGraphSnapshotService.from_adapter(world.storage).build(
        world.engine.database_name, None, None
    )
    with engine.begin() as conn:
        owe(conn)  # what a memory's delete records
    assert not snapshots.upsert(built, seen_delete=seen)
    assert snapshots.get_current(world.engine.database_name) is None
    assert snapshots.upsert(built, seen_delete=snapshots.last_delete())


def test_names_go_from_the_stale_cells_of_ordinary_indexes(
    world: SimpleNamespace, tmp_path: Path
) -> None:
    """A page split leaves cells ``secure_delete`` does not zero (rare: a few in thousands)."""
    order = random.Random(1)
    with closing(sqlite3.connect(world.storage.db_path)) as con:
        con.execute("PRAGMA secure_delete = ON")
        rows = [
            (f"{order.getrandbits(32):08x} {WORD if n % 10 == 0 else 'kept'} {n}", n)
            for n in range(6000)
        ]
        order.shuffle(rows)
        for name, n in rows:
            con.execute(
                "INSERT INTO source_tags (id, database_name, name, created_at)"
                " VALUES (?, 'test', ?, '2026-12-01')",
                (f"t{n}", name),
            )
        con.commit()
        for n in range(0, 6000, 10):
            con.execute("DELETE FROM source_tags WHERE id = ?", (f"t{n}",))
            con.commit()
    _to_the_file(world)
    assert _holding(WORD, tmp_path) == ["app.db"]
    assert world.search.erase_deleted_text() == ()
    assert _holding(WORD, tmp_path) == []


async def test_what_a_shared_name_took_from_the_memory_goes_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, llm_cache_in_tmp: Path
) -> None:
    """The name stays for the other memory; the alias and words only this one gave it do not."""
    first, second = "Boris went to town.", "Boris came back."
    script = {
        first: (f"E|Boris Drubetskoy|Person|{WORD} Boris|0.9|S1|Baker of {WORD}\n", ""),
        second: ("E|Boris Drubetskoy|Person|Boris|0.9|S1|An officer\n", ""),
    }
    w = build_world(tmp_path, monkeypatch, script=script)
    try:
        answer = await call(w.server, "remember", {"text": first, "by": "alice"})
        await call(w.server, "remember", {"text": second, "by": "alice"})
        _to_the_file(w)
        assert _holding(WORD, tmp_path) == ["app.db"]
        found = re.search(r"\(memory ([0-9a-f]+)\)", answer)
        assert found is not None
        await call(w.server, "forget", {"handle": found.group(1), "confirm": True})
        assert _holding(WORD, tmp_path) == []
        assert [n.label for n in w.graph.list_nodes()] == ["Boris Drubetskoy"]
    finally:
        w.engine.close()
