# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Behavioural tests for chat source-scope orchestration.

Runs ``ChatFeatureService`` + ``ChatScopeRepository`` over a real,
file-backed ``SqliteAdapter`` and the real engine ``ChatService`` (the same
wiring as ``get_chat_feature_service``) so tag-to-source resolution, scope
persistence and the "scope changed" system message are all executed rather
than mocked.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.services.chat import ChatService
from chaoscypher_core.streaming.chat.messages import build_messages_for_llm
from chaoscypher_core.testing.prompt_attacks import HOSTILE_NAMES, MARKER
from chaoscypher_cortex.features.chats.models import ChatCreate, ChatScopeUpdate
from chaoscypher_cortex.features.chats.repository import (
    NO_DOCUMENT_CARRIES_THE_TAGS,
    ChatScopeRepository,
)
from chaoscypher_cortex.features.chats.service import ChatFeatureService


DB_NAME = "test"


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    db_path = tmp_path / "test.db"
    engine = get_engine(db_path)
    SQLModel.metadata.create_all(engine, checkfirst=True)
    a = SqliteAdapter(str(db_path), database_name=DB_NAME)
    a.connect()
    yield a
    a.disconnect()


@pytest.fixture
def service(adapter: SqliteAdapter) -> ChatFeatureService:
    return ChatFeatureService(
        ChatService(storage=adapter, database_name=DB_NAME),
        ChatScopeRepository(adapter, DB_NAME),
    )


def _seed_source(adapter: SqliteAdapter, source_id: str, title: str | None = None) -> None:
    adapter.create_source(
        {
            "id": source_id,
            "database_name": DB_NAME,
            "filename": f"{source_id}.pdf",
            "title": title,
            "filepath": f"/tmp/{source_id}.pdf",
            "file_type": "pdf",
            "file_size": 100,
            "content_hash": f"hash-{source_id}",
            "status": "indexed",
        }
    )


def _seed_tag(adapter: SqliteAdapter, tag_id: str, source_ids: list[str]) -> None:
    adapter.create_tag({"id": tag_id, "database_name": DB_NAME, "name": f"name-{tag_id}"})
    for sid in source_ids:
        adapter.assign_tag(sid, tag_id, DB_NAME)


def _new_chat(service: ChatFeatureService) -> str:
    chat = service.engine_chat_service.create_chat(chat_id="chat-1", title="Scoped")
    return str(chat["id"])


def _system_messages(chat: dict[str, Any]) -> list[str]:
    return [m["content"] for m in chat["messages"] if m["role"] == "system"]


def test_update_scope_unions_tag_sources_persists_and_announces(
    adapter: SqliteAdapter, service: ChatFeatureService
) -> None:
    for sid in ("s1", "s2", "s3"):
        _seed_source(adapter, sid)
    # t1 covers s1 (also given explicitly -> must dedupe) and s2; s3 is out of scope.
    _seed_tag(adapter, "t1", ["s1", "s2"])
    chat_id = _new_chat(service)

    result = service.update_scope_with_message(
        chat_id, ChatScopeUpdate(source_ids=["s1"], tag_ids=["t1"])
    )

    assert result is not None
    assert sorted(result["source_ids"]) == ["s1", "s2"]

    # Read back through a fresh lookup: the scope is persisted, not just echoed.
    persisted = service.engine_chat_service.get_chat(chat_id)
    assert persisted is not None
    assert sorted(persisted["source_ids"]) == ["s1", "s2"]

    (msg,) = _system_messages(persisted)
    assert msg.startswith("Source scope updated. Now scoped to: ")
    assert "s1.pdf" in msg and "s2.pdf" in msg
    assert "s3.pdf" not in msg


@pytest.mark.parametrize("title", HOSTILE_NAMES.values(), ids=HOSTILE_NAMES.keys())
def test_the_model_never_reads_a_title_from_the_stored_scope_note(
    adapter: SqliteAdapter, service: ChatFeatureService, title: str
) -> None:
    """The note names the documents to the person; its replay to the model does not."""
    _seed_source(adapter, "s1", title=title)
    chat = service.update_scope_with_message(_new_chat(service), ChatScopeUpdate(source_ids=["s1"]))
    assert chat is not None
    assert MARKER in str(_system_messages(chat))

    sent = build_messages_for_llm(chat, "chat-1").messages_for_llm
    assert len(sent) == 2
    assert MARKER not in str(sent)


def test_clear_scope_after_set_removes_scope_and_announces(
    adapter: SqliteAdapter, service: ChatFeatureService
) -> None:
    _seed_source(adapter, "s1")
    chat_id = _new_chat(service)
    service.update_scope_with_message(chat_id, ChatScopeUpdate(source_ids=["s1"]))

    result = service.clear_scope_with_message(chat_id)

    assert result is not None
    persisted = service.engine_chat_service.get_chat(chat_id)
    assert persisted is not None
    assert not persisted["source_ids"]
    messages = _system_messages(persisted)
    assert len(messages) == 2
    assert messages[-1] == "Source scope removed. All sources are now accessible."


def test_scope_operations_on_missing_chat_return_none(service: ChatFeatureService) -> None:
    assert service.update_scope_with_message("nope", ChatScopeUpdate(source_ids=["s1"])) is None
    assert service.clear_scope_with_message("nope") is None


# ------------------------------------------------------------------ #
#  A tag scope never widens to every document
# ------------------------------------------------------------------ #


def _tags_matching_nothing(adapter: SqliteAdapter) -> list[str]:
    """Two tags: one no document carries, and one id that names no tag at all."""
    _seed_source(adapter, "s1")
    _seed_tag(adapter, "t-empty", [])
    return ["t-empty", "t-missing"]


def test_creating_a_chat_with_tags_matching_nothing_is_refused(
    adapter: SqliteAdapter, service: ChatFeatureService
) -> None:
    tags = _tags_matching_nothing(adapter)
    with pytest.raises(ValidationError) as refused:
        service.create_chat_with_scope(ChatCreate(title="Harbour", tag_ids=tags))
    assert refused.value.message == NO_DOCUMENT_CARRIES_THE_TAGS
    assert refused.value.field == "tag_ids"
    assert service.engine_chat_service.list_chats() == []  # no unscoped chat was made


def test_rescoping_to_tags_matching_nothing_is_refused_and_keeps_the_scope(
    adapter: SqliteAdapter, service: ChatFeatureService
) -> None:
    tags = _tags_matching_nothing(adapter)
    chat_id = _new_chat(service)
    service.update_scope_with_message(chat_id, ChatScopeUpdate(source_ids=["s1"]))

    with pytest.raises(ValidationError, match="No document carries the chosen tags"):
        service.update_scope_with_message(chat_id, ChatScopeUpdate(tag_ids=tags))

    persisted = service.engine_chat_service.get_chat(chat_id)
    assert persisted is not None
    assert persisted["source_ids"] == ["s1"]  # unchanged, not cleared to "every document"
    assert len(_system_messages(persisted)) == 1


def test_tags_matching_nothing_beside_sources_scope_to_the_sources(
    adapter: SqliteAdapter, service: ChatFeatureService
) -> None:
    tags = _tags_matching_nothing(adapter)
    chat = service.create_chat_with_scope(
        ChatCreate(title="Harbour", source_ids=["s1"], tag_ids=tags)
    )
    assert chat["source_ids"] == ["s1"]


def test_resolve_scope_never_answers_an_empty_list(adapter: SqliteAdapter) -> None:
    """``[]`` would read as "no scope" downstream (``setup_chat_providers``), so it never leaves."""
    _seed_source(adapter, "s1")
    _seed_tag(adapter, "t1", ["s1"])
    repo = ChatScopeRepository(adapter, DB_NAME)
    no_scope: list[tuple[list[str] | None, list[str] | None]] = [
        (None, None),
        ([], None),
        ([], []),
        (None, []),
    ]
    for source_ids, tag_ids in no_scope:
        assert repo.resolve_scope(source_ids, tag_ids) is None  # no scope asked for
    assert repo.resolve_scope([], ["t1"]) == ["s1"]


def test_a_tag_scoped_chat_whose_documents_are_deleted_stays_scoped(
    adapter: SqliteAdapter, service: ChatFeatureService
) -> None:
    """The tags resolve once, to source ids; deleting those documents leaves the ids
    stored, so the chat searches nothing rather than becoming unscoped.
    """
    for sid in ("s1", "s2"):
        _seed_source(adapter, sid)
    _seed_tag(adapter, "t1", ["s1"])
    chat = service.create_chat_with_scope(ChatCreate(title="Harbour", tag_ids=["t1"]))

    assert adapter.delete_source_db("s1", DB_NAME)

    persisted = service.engine_chat_service.get_chat(chat["id"])
    assert persisted is not None
    assert persisted["source_ids"] == ["s1"]
