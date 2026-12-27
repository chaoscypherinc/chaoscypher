# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``recall``: plain search over the dated chats, with the documents' passages (spec 2026-12-15 § 10)."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from chaoscypher_core.services.workflows.tools.engine.handlers.graphrag_handlers import (
    GraphRAGToolHandlers,
)
from tests.unit.mcp.memory_world import (
    build_world,
    call,
    remember_three_and_a_document,
    store_pending,
)


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    w = build_world(tmp_path, monkeypatch)
    await remember_three_and_a_document(w)
    yield w
    w.engine.close()


@pytest.fixture
def empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    w = build_world(tmp_path, monkeypatch)
    yield w
    w.engine.close()


async def test_where_does_pierre_live_is_the_dated_chat_and_the_books_passage(
    world: SimpleNamespace,
) -> None:
    text = await call(world.server, "recall", {"query": "Where does Pierre live?"})
    assert "[alice 2026-10-20]\n  User: Pierre Bezukhov moved to Lyon." in text
    assert '  [doc book.txt] "Pierre Bezukhov was born in Moscow."' in text.splitlines()
    assert " located_in " not in text and "(since" not in text  # no fact line


async def test_recall_runs_no_graph_search_and_no_chat_call(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = AsyncMock(side_effect=RuntimeError("recall must not search the graph"))
    monkeypatch.setattr(GraphRAGToolHandlers, "retrieve_shaped", broken)
    chat = AsyncMock(side_effect=RuntimeError("the chat model must not be called"))
    monkeypatch.setattr(GraphRAGToolHandlers, "_router_chat", lambda self: chat)
    text = await call(world.server, "recall", {"query": "Where does Pierre live?"})
    assert "User: Pierre Bezukhov moved to Lyon." in text
    broken.assert_not_called()
    chat.assert_not_called()


async def test_recall_never_reads_the_wide_source_rows(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scope is read once and narrow: a page of whole rows at a time took 13 s at 40,000."""

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("recall read the whole source rows")

    monkeypatch.setattr(world.storage, "list_sources", refuse)
    narrow = Mock(wraps=world.storage.list_source_scopes)
    monkeypatch.setattr(world.storage, "list_source_scopes", narrow)
    text = await call(world.server, "recall", {"query": "Where does Pierre live?"})
    assert "User: Pierre Bezukhov moved to Lyon." in text
    assert "[doc book.txt]" in text
    assert narrow.call_count == 1


async def test_a_memory_not_linked_yet_is_recalled(empty: SimpleNamespace) -> None:
    """Recall reads the stored chats: a memory whose facts were never drawn still answers."""
    await store_pending(empty.engine, "Kai was born in August.", "2026-08-02")
    text = await call(empty.server, "recall", {"query": "When was Kai born?"})
    assert "[alice 2026-08-02]\n  User: Kai was born in August." in text


async def test_recall_on_an_empty_database_is_one_line(empty: SimpleNamespace) -> None:
    assert await call(empty.server, "recall", {"query": "anything"}) == (
        "Nothing remembered about that yet."
    )


async def test_a_manual_answers_with_its_passage(empty: SimpleNamespace) -> None:
    """A procedure becomes no fact; recall gives the agent the manual's own words."""
    await empty.engine.process_document(
        "To reset the router, hold the reset button on the back panel for ten seconds. "
        "Wait for the light to blink amber, then release the reset button.",
        filename="router-manual.txt",
    )
    text = await call(empty.server, "recall", {"query": "How do I reset the router?"})
    assert text.startswith("Passages:\n  [doc router-manual.txt] ")
    assert "release the reset button." in text


async def test_a_scope_narrows_the_memories_but_not_the_documents(world: SimpleNamespace) -> None:
    await call(
        world.server,
        "remember",
        {"text": "The weather was grey.", "scope": "diary", "by": "alice"},
    )
    text = await call(
        world.server, "recall", {"query": "What was the weather like?", "scope": ["diary"]}
    )
    assert "  User: The weather was grey." in text
    text = await call(
        world.server, "recall", {"query": "Where does Pierre live?", "scope": ["diary"]}
    )
    assert "moved to Lyon" not in text  # the Lyon memory is unscoped
    assert "book.txt" in text  # the document stays in scope


async def test_manuals_that_outrank_the_chats_never_crowd_them_out(
    empty: SimpleNamespace,
) -> None:
    """Memories and documents are two searches: the chats' share is never the documents'."""
    empty.engine.settings.mcp.memory.recall_chunks = 2
    await store_pending(empty.engine, "Kai was born in August.", "2026-08-02")
    for i in range(6):
        await empty.engine.process_document(
            f"Kai was born in August. Kai was born in August. Manual page {i}.",
            filename=f"manual-{i}.txt",
        )
    text = await call(empty.server, "recall", {"query": "When was Kai born?"})
    assert "[alice 2026-08-02]\n  User: Kai was born in August." in text
    assert "Passages:" in text


async def test_as_of_searches_only_the_chats_said_by_then(empty: SimpleNamespace) -> None:
    """Later chats never take the search's places: the filter comes before the cut."""
    empty.engine.settings.mcp.memory.recall_chunks = 2
    await store_pending(empty.engine, "Kai was born in August.", "2026-08-02")
    for day in range(10, 20):
        await store_pending(
            empty.engine, f"When was Kai born? When was Kai born? Day {day}.", f"2026-09-{day}"
        )
    text = await call(
        empty.server, "recall", {"query": "When was Kai born?", "as_of": "2026-08-05"}
    )
    assert text == "[alice 2026-08-02]\n  User: Kai was born in August."


async def test_recall_logs_withhold_the_question(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A degraded search logs the query: recall runs inside ``private_text()``."""
    from chaoscypher_core.utils.logging.privacy import text_is_private

    seen: list[bool] = []
    real = GraphRAGToolHandlers.hybrid_retrieval

    async def spy(self: GraphRAGToolHandlers, *args: object, **kwargs: object) -> object:
        seen.append(text_is_private())
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(GraphRAGToolHandlers, "hybrid_retrieval", spy)
    await call(world.server, "recall", {"query": "Where does Pierre live?"})
    assert seen and all(seen)
    assert not text_is_private()


async def test_as_of_hides_the_chats_said_after_it(world: SimpleNamespace) -> None:
    text = await call(
        world.server, "recall", {"query": "Where does Pierre live?", "as_of": "2026-10-19"}
    )
    assert "moved to Lyon" not in text
    assert "[alice 2026-10-19]" in text or "[bob 2026-10-18]" in text
