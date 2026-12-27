# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Handler-level tests for the Chats API routes.

FastAPI DI is bypassed — each async route function is called directly with
a MagicMock ``ChatService`` / ``ChatFeatureService`` and ``_="test-user"``.
The response_model is not applied (we call the coroutine directly), so the
assertions target delegation, the raw dict / response object returned, and
the 404 / 202 / enqueue branches.

Mirrors the handler-level pattern in
tests/unit/features/nodes/test_node_handlers.py.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from chaoscypher_cortex.features.chats.api import (
    add_message,
    clear_chat_scope,
    create_chat,
    delete_all_chats,
    delete_chat,
    generate_title,
    get_chat,
    get_chat_count,
    get_chat_messages,
    list_chats,
    send_message,
    update_chat,
    update_chat_scope,
    update_chat_status,
)
from chaoscypher_cortex.features.chats.models import (
    ChatCountResponse,
    ChatCreate,
    ChatMessageCreate,
    ChatScopeUpdate,
    ChatSendRequest,
    ChatStatusUpdate,
    ChatTitleUpdate,
    PaginatedChatsResponse,
)


_NOW = datetime.now(UTC)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _settings() -> MagicMock:
    """Return a minimal settings mock for chat handlers."""
    settings = MagicMock()
    settings.current_database = "default"
    settings.priorities.interactive = 10
    return settings


def _chat_dict(chat_id: str = "chat-1", status: str = "active") -> dict[str, Any]:
    """Return a chat dict resembling engine ChatService output."""
    return {
        "id": chat_id,
        "title": "My Chat",
        "status": status,
        "created_at": _NOW,
        "updated_at": _NOW,
        "message_count": 0,
        "source_ids": None,
        "messages": [],
    }


def _list_row(chat_id: str) -> dict[str, Any]:
    """Return a chat list-row dict (no messages)."""
    return {
        "id": chat_id,
        "title": "Row",
        "status": "active",
        "created_at": _NOW,
        "updated_at": _NOW,
        "message_count": 0,
        "source_ids": None,
    }


# ---------------------------------------------------------------------------
# list_chats — pagination metadata
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestListChatsHandler:
    """Tests for list_chats pagination-metadata assembly."""

    @pytest.mark.asyncio
    async def test_builds_pagination_metadata(self) -> None:
        """Handler translates (page, page_size) → (offset, limit) + metadata."""
        service = MagicMock()
        service.list_chats.return_value = [_list_row("c1"), _list_row("c2")]
        service.count_chats.return_value = 30

        result = await list_chats(
            chat_service=service,
            pagination=(2, 10),
            _="test-user",
            scoped=None,
        )

        kwargs = service.list_chats.call_args.kwargs
        assert kwargs["offset"] == 10
        assert kwargs["limit"] == 10
        assert isinstance(result, PaginatedChatsResponse)
        assert result.pagination.total == 30
        assert result.pagination.total_pages == 3
        assert result.pagination.has_next is True
        assert result.pagination.has_prev is True


# ---------------------------------------------------------------------------
# create_chat — delegates to feature service
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestCreateChatHandler:
    """Tests for create_chat delegation to the feature service."""

    @pytest.mark.asyncio
    async def test_delegates_to_feature_service(self) -> None:
        """Handler forwards the ChatCreate body to create_chat_with_scope."""
        feature_service = MagicMock()
        feature_service.create_chat_with_scope.return_value = _chat_dict("new-chat")
        body = ChatCreate(title="Hello", source_ids=["s1"])

        result = await create_chat(
            chat_create=body,
            feature_service=feature_service,
            _="test-user",
        )

        feature_service.create_chat_with_scope.assert_called_once_with(body)
        assert result["id"] == "new-chat"


# ---------------------------------------------------------------------------
# get_chat / delete_chat / delete_all_chats
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestGetDeleteChatHandlers:
    """Tests for get_chat (+404), delete_chat, and delete_all_chats."""

    @pytest.mark.asyncio
    async def test_get_chat_returns_chat(self) -> None:
        """get_chat returns the chat dict when present."""
        service = MagicMock()
        service.get_chat.return_value = _chat_dict("chat-1")

        result = await get_chat(chat_id="chat-1", chat_service=service, _="test-user")

        service.get_chat.assert_called_once_with("chat-1")
        assert result["id"] == "chat-1"

    @pytest.mark.asyncio
    async def test_get_chat_raises_404_when_missing(self) -> None:
        """get_chat raises 404 via raise_if_not_found when the chat is absent."""
        service = MagicMock()
        service.get_chat.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            await get_chat(chat_id="missing", chat_service=service, _="test-user")

        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_chat_delegates(self) -> None:
        """delete_chat forwards the id to the service and returns None."""
        service = MagicMock()

        result = await delete_chat(chat_id="chat-1", chat_service=service, _="test-user")

        service.delete_chat.assert_called_once_with("chat-1")
        assert result is None

    @pytest.mark.asyncio
    async def test_delete_all_chats_delegates(self) -> None:
        """delete_all_chats forwards to the service."""
        service = MagicMock()

        result = await delete_all_chats(_="test-user", service=service)

        service.delete_all_chats.assert_called_once_with()
        assert result is None


# ---------------------------------------------------------------------------
# update_chat / update_chat_status
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestUpdateChatHandlers:
    """Tests for update_chat (title) and update_chat_status."""

    @pytest.mark.asyncio
    async def test_update_title_then_returns_refreshed_chat(self) -> None:
        """update_chat updates the title and returns the refreshed chat."""
        service = MagicMock()
        service.get_chat.return_value = _chat_dict("chat-1")

        result = await update_chat(
            chat_id="chat-1",
            title_update=ChatTitleUpdate(title="Renamed"),
            chat_service=service,
            _="test-user",
        )

        service.update_chat.assert_called_once_with(chat_id="chat-1", updates={"title": "Renamed"})
        service.get_chat.assert_called_once_with("chat-1")
        assert result["id"] == "chat-1"

    @pytest.mark.asyncio
    async def test_update_status_then_returns_refreshed_chat(self) -> None:
        """update_chat_status updates the status and returns the refreshed chat."""
        service = MagicMock()
        service.get_chat.return_value = _chat_dict("chat-1", status="completed")

        result = await update_chat_status(
            chat_id="chat-1",
            status_update=ChatStatusUpdate(status="completed"),
            chat_service=service,
            _="test-user",
        )

        service.update_chat_status.assert_called_once_with(chat_id="chat-1", status="completed")
        assert result["status"] == "completed"

    @pytest.mark.asyncio
    async def test_update_title_missing_chat_404(self) -> None:
        """A missing chat must 404, not 500 via response_model on None."""
        service = MagicMock()
        service.update_chat.return_value = False

        with pytest.raises(HTTPException) as exc:
            await update_chat(
                chat_id="nope",
                title_update=ChatTitleUpdate(title="x"),
                chat_service=service,
                _="test-user",
            )
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_update_status_missing_chat_404(self) -> None:
        """A missing chat must 404, not 500 via response_model on None."""
        service = MagicMock()
        service.update_chat_status.return_value = False

        with pytest.raises(HTTPException) as exc:
            await update_chat_status(
                chat_id="nope",
                status_update=ChatStatusUpdate(status="active"),
                chat_service=service,
                _="test-user",
            )
        assert exc.value.status_code == 404


@pytest.mark.unit
class TestMissingChat404s:
    """add_message / generate_title must 404 on a missing chat (audit P2)."""

    @pytest.mark.asyncio
    async def test_add_message_missing_chat_404(self) -> None:
        """No existence check previously meant an FK IntegrityError 500."""
        service = MagicMock()
        service.get_chat_summary.return_value = None

        with pytest.raises(HTTPException) as exc:
            await add_message(
                chat_id="nope",
                message_create=ChatMessageCreate(role="user", content="hi"),
                chat_service=service,
                _="test-user",
            )
        assert exc.value.status_code == 404
        service.add_message.assert_not_called()

    @pytest.mark.asyncio
    async def test_generate_title_missing_chat_404(self) -> None:
        """Previously returned None -> ResponseValidationError 500."""
        service = MagicMock()
        service.get_chat.return_value = None

        with pytest.raises(HTTPException) as exc:
            await generate_title(
                chat_id="nope",
                chat_service=service,
                settings=_settings(),
                _="test-user",
            )
        assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# scope handlers
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestScopeHandlers:
    """Tests for update_chat_scope and clear_chat_scope (delegation + 404)."""

    @pytest.mark.asyncio
    async def test_update_scope_returns_chat(self) -> None:
        """update_chat_scope returns the feature-service result when present."""
        feature_service = MagicMock()
        feature_service.update_scope_with_message.return_value = _chat_dict("chat-1")
        body = ChatScopeUpdate(source_ids=["s1", "s2"])

        result = await update_chat_scope(
            chat_id="chat-1",
            scope_update=body,
            feature_service=feature_service,
            _="test-user",
        )

        feature_service.update_scope_with_message.assert_called_once_with("chat-1", body)
        assert result["id"] == "chat-1"

    @pytest.mark.asyncio
    async def test_update_scope_raises_404_when_missing(self) -> None:
        """update_chat_scope raises 404 when the feature service returns None."""
        feature_service = MagicMock()
        feature_service.update_scope_with_message.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            await update_chat_scope(
                chat_id="missing",
                scope_update=ChatScopeUpdate(),
                feature_service=feature_service,
                _="test-user",
            )

        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_clear_scope_returns_chat(self) -> None:
        """clear_chat_scope returns the feature-service result when present."""
        feature_service = MagicMock()
        feature_service.clear_scope_with_message.return_value = _chat_dict("chat-1")

        result = await clear_chat_scope(
            chat_id="chat-1",
            feature_service=feature_service,
            _="test-user",
        )

        feature_service.clear_scope_with_message.assert_called_once_with("chat-1")
        assert result["id"] == "chat-1"

    @pytest.mark.asyncio
    async def test_clear_scope_raises_404_when_missing(self) -> None:
        """clear_chat_scope raises 404 when the feature service returns None."""
        feature_service = MagicMock()
        feature_service.clear_scope_with_message.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            await clear_chat_scope(
                chat_id="missing",
                feature_service=feature_service,
                _="test-user",
            )

        assert exc_info.value.status_code == 404


# ---------------------------------------------------------------------------
# message handlers
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestMessageHandlers:
    """Tests for add_message and get_chat_messages."""

    @pytest.mark.asyncio
    async def test_add_message_forwards_fields(self) -> None:
        """add_message forwards role/content/extra_metadata to the service."""
        service = MagicMock()
        service.add_message.return_value = {"id": "m1", "role": "user", "content": "hi"}
        body = ChatMessageCreate(role="user", content="hi", extra_metadata={"k": "v"})

        result = await add_message(
            chat_id="chat-1",
            message_create=body,
            chat_service=service,
            _="test-user",
        )

        service.add_message.assert_called_once_with(
            chat_id="chat-1",
            role="user",
            content="hi",
            extra_metadata={"k": "v"},
        )
        assert result["id"] == "m1"

    @pytest.mark.asyncio
    async def test_get_chat_messages_delegates(self) -> None:
        """get_chat_messages returns the service's message list."""
        service = MagicMock()
        service.get_chat_summary.return_value = _chat_dict("chat-1")
        service.get_chat_messages.return_value = [{"id": "m1"}, {"id": "m2"}]

        result = await get_chat_messages(
            chat_id="chat-1",
            chat_service=service,
            _="test-user",
        )

        service.get_chat_messages.assert_called_once_with("chat-1")
        assert len(result) == 2

    @pytest.mark.asyncio
    async def test_get_chat_messages_missing_chat_404(self) -> None:
        """GET messages 404s for a nonexistent chat instead of returning [].

        Regression: the endpoint returned ``200 []`` for a missing chat while
        POST on the same path 404s, so clients couldn't distinguish "empty
        chat" from "no chat" (2026-07-27 audit).
        """
        service = MagicMock()
        service.get_chat_summary.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            await get_chat_messages(
                chat_id="missing",
                chat_service=service,
                _="test-user",
            )

        assert exc_info.value.status_code == 404
        service.get_chat_messages.assert_not_called()


# ---------------------------------------------------------------------------
# count handler
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestChatCountHandler:
    """Tests for get_chat_count."""

    @pytest.mark.asyncio
    async def test_returns_count_response(self) -> None:
        """get_chat_count wraps the service count in ChatCountResponse."""
        service = MagicMock()
        service.count_chats.return_value = 7

        result = await get_chat_count(chat_service=service, _="test-user")

        assert isinstance(result, ChatCountResponse)
        assert result.count == 7


# ---------------------------------------------------------------------------
# send_message — background queue path
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestSendMessageHandler:
    """Tests for the send_message background-processing handler."""

    @pytest.mark.asyncio
    async def test_enqueues_and_returns_202_payload(self) -> None:
        """Handler saves the message, sets processing, enqueues, returns task id."""
        service = MagicMock()
        service.get_chat.return_value = _chat_dict("chat-1")
        settings = _settings()
        body = ChatSendRequest(content="hello there")

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(return_value="task-9"),
            ) as mock_enqueue,
        ):
            result = await send_message(
                chat_id="chat-1",
                message=body,
                chat_service=service,
                settings=settings,
                _="test-user",
            )

        service.add_message.assert_called_once_with("chat-1", role="user", content="hello there")
        # The plain-send claim is the atomic CAS, not a blind status write
        # (the blind write was the double-enqueue defect the three sibling
        # paths already fixed).
        service.try_begin_processing.assert_called_once_with("chat-1")
        service.update_chat_status.assert_not_called()
        # The ordinary send path must not hydrate the chat's message history:
        # it reads no message, and ``get_chat`` eager-loads up to 500 rows
        # with full content. Only edit-and-resend needs them.
        service.get_chat.assert_not_called()
        service.get_chat_summary.assert_called_once_with("chat-1")
        mock_enqueue.assert_awaited_once()
        assert result.task_id == "task-9"
        assert result.status == "processing"

    @pytest.mark.asyncio
    async def test_plain_send_raises_409_when_claim_lost(self) -> None:
        """Losing the CAS means a turn is in flight — 409, no row, no enqueue."""
        service = MagicMock()
        service.get_chat.return_value = _chat_dict("chat-1")
        service.try_begin_processing.return_value = False

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(),
            ) as mock_enqueue,
        ):
            with pytest.raises(HTTPException) as exc_info:
                await send_message(
                    chat_id="chat-1",
                    message=ChatSendRequest(content="hi"),
                    chat_service=service,
                    settings=_settings(),
                    _="test-user",
                )

        assert exc_info.value.status_code == 409
        service.add_message.assert_not_called()
        mock_enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_concurrent_plain_sends_one_wins_one_409_single_enqueue(self) -> None:
        """Two concurrent plain sends: exactly one 202 + one 409, one enqueue,
        ONE persisted user message. Mirrors the /retry concurrency test — the
        plain-send branch was the last turn-enqueue path without the claim.
        """
        import asyncio

        service = MagicMock()
        service.get_chat.return_value = _chat_dict("chat-1")
        claimed = False

        def _cas_claim(chat_id: str) -> bool:
            nonlocal claimed
            if claimed:
                return False
            claimed = True
            return True

        service.try_begin_processing.side_effect = _cas_claim

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(return_value="task-11"),
            ) as mock_enqueue,
        ):
            results = await asyncio.gather(
                send_message(
                    chat_id="chat-1",
                    message=ChatSendRequest(content="one"),
                    chat_service=service,
                    settings=_settings(),
                    _="test-user",
                ),
                send_message(
                    chat_id="chat-1",
                    message=ChatSendRequest(content="two"),
                    chat_service=service,
                    settings=_settings(),
                    _="test-user",
                ),
                return_exceptions=True,
            )

        winners = [r for r in results if not isinstance(r, BaseException)]
        losers = [r for r in results if isinstance(r, HTTPException)]
        assert len(winners) == 1
        assert winners[0].task_id == "task-11"
        assert len(losers) == 1
        assert losers[0].status_code == 409
        mock_enqueue.assert_awaited_once()
        service.add_message.assert_called_once()

    @pytest.mark.asyncio
    async def test_raises_404_when_chat_missing(self) -> None:
        """Handler raises 404 (no enqueue) when the chat does not exist.

        The existence check runs through ``get_chat_summary`` — the
        message-free sibling — so the plain send path no longer hydrates
        500 message rows it never reads.
        """
        service = MagicMock()
        service.get_chat_summary.return_value = None
        settings = _settings()

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(),
            ) as mock_enqueue,
        ):
            with pytest.raises(HTTPException) as exc_info:
                await send_message(
                    chat_id="missing",
                    message=ChatSendRequest(content="hi"),
                    chat_service=service,
                    settings=settings,
                    _="test-user",
                )

        assert exc_info.value.status_code == 404
        mock_enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_edit_resend_raises_409_while_processing(self) -> None:
        """replace_from_message_id 409s while a turn is in progress.

        The truncate is destructive: without the guard an in-flight worker
        turn later flushes its buffered messages against the edited history
        (2026-07-27 audit; mirrors the /retry and /regenerate guards).
        """
        service = MagicMock()
        chat = _chat_dict("chat-1", status="processing")
        chat["messages"] = [{"id": "m1", "role": "user", "content": "original"}]
        service.get_chat.return_value = chat
        # The atomic claim loses while a turn is in flight.
        service.try_begin_processing.return_value = False
        settings = _settings()
        body = ChatSendRequest(content="edited", replace_from_message_id="m1")

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(),
            ) as mock_enqueue,
        ):
            with pytest.raises(HTTPException) as exc_info:
                await send_message(
                    chat_id="chat-1",
                    message=body,
                    chat_service=service,
                    settings=settings,
                    _="test-user",
                )

        assert exc_info.value.status_code == 409
        service.truncate_from_message.assert_not_called()
        mock_enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_propagates_extraction_not_ready(self) -> None:
        """A require_extraction_ready failure propagates before any enqueue."""
        service = MagicMock()
        settings = _settings()

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(side_effect=HTTPException(status_code=409, detail="not verified")),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(),
            ) as mock_enqueue,
        ):
            with pytest.raises(HTTPException) as exc_info:
                await send_message(
                    chat_id="chat-1",
                    message=ChatSendRequest(content="hi"),
                    chat_service=service,
                    settings=settings,
                    _="test-user",
                )

        assert exc_info.value.status_code == 409
        service.get_chat.assert_not_called()
        mock_enqueue.assert_not_called()


# ---------------------------------------------------------------------------
# cancel_chat_turn — stop an in-flight background turn (Phase 2)
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestCancelChatTurnHandler:
    """Tests for POST /chats/{chat_id}/cancel."""

    @pytest.mark.asyncio
    async def test_sets_flag_and_returns_cancelling(self) -> None:
        """A processing chat gets its cancel flag set; handler returns 202 body."""
        from chaoscypher_cortex.features.chats.api import cancel_chat_turn

        service = MagicMock()
        service.get_chat_summary.return_value = _chat_dict("chat-1", status="processing")

        with patch(
            "chaoscypher_core.streaming.chat.cancellation.request_cancel",
            new=AsyncMock(return_value=True),
        ) as mock_request:
            result = await cancel_chat_turn(chat_id="chat-1", chat_service=service, _="test-user")

        mock_request.assert_awaited_once_with("chat-1")
        assert result == {"status": "cancelling"}

    @pytest.mark.asyncio
    async def test_raises_404_when_chat_missing(self) -> None:
        """An unknown chat 404s without touching the cancel transport."""
        from chaoscypher_cortex.features.chats.api import cancel_chat_turn

        service = MagicMock()
        service.get_chat_summary.return_value = None

        with patch(
            "chaoscypher_core.streaming.chat.cancellation.request_cancel",
            new=AsyncMock(),
        ) as mock_request:
            with pytest.raises(HTTPException) as exc_info:
                await cancel_chat_turn(chat_id="missing", chat_service=service, _="test-user")

        assert exc_info.value.status_code == 404
        mock_request.assert_not_called()

    @pytest.mark.asyncio
    async def test_raises_409_when_no_turn_in_progress(self) -> None:
        """Cancelling an idle chat is a 409 — there is nothing to stop."""
        from chaoscypher_cortex.features.chats.api import cancel_chat_turn

        service = MagicMock()
        service.get_chat_summary.return_value = _chat_dict("chat-1", status="active")

        with pytest.raises(HTTPException) as exc_info:
            await cancel_chat_turn(chat_id="chat-1", chat_service=service, _="test-user")

        assert exc_info.value.status_code == 409

    @pytest.mark.asyncio
    async def test_raises_503_when_transport_unavailable(self) -> None:
        """A failed flag write surfaces as 503 so the UI can tell the user."""
        from chaoscypher_cortex.features.chats.api import cancel_chat_turn

        service = MagicMock()
        service.get_chat_summary.return_value = _chat_dict("chat-1", status="processing")

        with patch(
            "chaoscypher_core.streaming.chat.cancellation.request_cancel",
            new=AsyncMock(return_value=False),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await cancel_chat_turn(chat_id="chat-1", chat_service=service, _="test-user")

        assert exc_info.value.status_code == 503


# ---------------------------------------------------------------------------
# retry_chat_turn — re-run a failed turn without duplicating the message
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestRetryChatTurnHandler:
    """Tests for POST /chats/{chat_id}/retry."""

    @staticmethod
    def _chat_with_history(status: str = "error") -> dict[str, Any]:
        chat = _chat_dict("chat-1", status=status)
        chat["messages"] = [{"role": "user", "content": "the question"}]
        return chat

    @pytest.mark.asyncio
    async def test_reenqueues_without_adding_a_message(self) -> None:
        """Retry flips to processing and enqueues — but never add_message."""
        from chaoscypher_cortex.features.chats.api import retry_chat_turn

        service = MagicMock()
        service.get_chat.return_value = self._chat_with_history()
        settings = _settings()

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(return_value="task-7"),
            ) as mock_enqueue,
        ):
            result = await retry_chat_turn(
                chat_id="chat-1", chat_service=service, settings=settings, _="test-user"
            )

        service.add_message.assert_not_called()
        service.try_begin_processing.assert_called_once_with("chat-1")
        mock_enqueue.assert_awaited_once()
        assert result.task_id == "task-7"
        assert result.status == "processing"

    @pytest.mark.asyncio
    async def test_raises_404_when_chat_missing(self) -> None:
        from chaoscypher_cortex.features.chats.api import retry_chat_turn

        service = MagicMock()
        service.get_chat.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            await retry_chat_turn(
                chat_id="missing", chat_service=service, settings=_settings(), _="test-user"
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_raises_409_when_already_processing(self) -> None:
        """The atomic claim losing means a turn is in flight — 409, no enqueue."""
        from chaoscypher_cortex.features.chats.api import retry_chat_turn

        service = MagicMock()
        service.get_chat.return_value = self._chat_with_history(status="processing")
        service.try_begin_processing.return_value = False

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(),
            ) as mock_enqueue,
        ):
            with pytest.raises(HTTPException) as exc_info:
                await retry_chat_turn(
                    chat_id="chat-1", chat_service=service, settings=_settings(), _="test-user"
                )
        assert exc_info.value.status_code == 409
        mock_enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_concurrent_retries_one_wins_one_409_single_enqueue(self) -> None:
        """Two concurrent retries: exactly one 202 + one 409, one enqueue.

        The claim is the only guard — a stateful fake models the CAS: the
        first caller wins, every later caller loses (2026-07-27 audit).
        """
        import asyncio

        from chaoscypher_cortex.features.chats.api import retry_chat_turn

        service = MagicMock()
        service.get_chat.return_value = self._chat_with_history()
        claimed = False

        def _cas_claim(chat_id: str) -> bool:
            nonlocal claimed
            if claimed:
                return False
            claimed = True
            return True

        service.try_begin_processing.side_effect = _cas_claim

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(return_value="task-7"),
            ) as mock_enqueue,
        ):
            results = await asyncio.gather(
                retry_chat_turn(
                    chat_id="chat-1", chat_service=service, settings=_settings(), _="test-user"
                ),
                retry_chat_turn(
                    chat_id="chat-1", chat_service=service, settings=_settings(), _="test-user"
                ),
                return_exceptions=True,
            )

        winners = [r for r in results if not isinstance(r, BaseException)]
        losers = [r for r in results if isinstance(r, HTTPException)]
        assert len(winners) == 1
        assert winners[0].task_id == "task-7"
        assert len(losers) == 1
        assert losers[0].status_code == 409
        mock_enqueue.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_raises_409_when_no_user_message(self) -> None:
        """Nothing to answer: an empty history cannot be retried."""
        from chaoscypher_cortex.features.chats.api import retry_chat_turn

        service = MagicMock()
        chat = _chat_dict("chat-1", status="error")
        chat["messages"] = []
        service.get_chat.return_value = chat

        with pytest.raises(HTTPException) as exc_info:
            await retry_chat_turn(
                chat_id="chat-1", chat_service=service, settings=_settings(), _="test-user"
            )
        assert exc_info.value.status_code == 409

    @pytest.mark.asyncio
    async def test_raises_409_when_the_last_question_is_already_answered(self) -> None:
        """Retrying an answered turn would append a second answer to it."""
        from chaoscypher_cortex.features.chats.api import retry_chat_turn

        service = MagicMock()
        chat = _chat_dict("chat-1")
        chat["messages"] = [
            {"role": "user", "content": "the question"},
            {"role": "assistant", "content": "the answer"},
            {"role": "system", "content": "Scope changed"},
        ]
        service.get_chat.return_value = chat

        with (
            patch("chaoscypher_core.services.llm.require_extraction_ready", new=AsyncMock()),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(return_value="task-7"),
            ) as mock_enqueue,
            pytest.raises(HTTPException) as exc_info,
        ):
            await retry_chat_turn(
                chat_id="chat-1", chat_service=service, settings=_settings(), _="test-user"
            )
        assert exc_info.value.status_code == 409
        service.try_begin_processing.assert_not_called()
        mock_enqueue.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_scope_note_after_the_question_does_not_block_a_retry(self) -> None:
        """A scope change writes a system row; the question is still unanswered."""
        from chaoscypher_cortex.features.chats.api import retry_chat_turn

        service = MagicMock()
        chat = self._chat_with_history()
        chat["messages"].append({"role": "system", "content": "Scope changed"})
        service.get_chat.return_value = chat

        with (
            patch("chaoscypher_core.services.llm.require_extraction_ready", new=AsyncMock()),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(return_value="task-7"),
            ),
        ):
            result = await retry_chat_turn(
                chat_id="chat-1", chat_service=service, settings=_settings(), _="test-user"
            )
        assert result.task_id == "task-7"


# ---------------------------------------------------------------------------
# A turn the queue does not take must not leave the chat "processing"
# ---------------------------------------------------------------------------


async def _call_turn_endpoint(endpoint: str, service: MagicMock) -> Any:
    """Call /send, /retry or /regenerate with the same chat and settings."""
    from chaoscypher_cortex.features.chats.api import regenerate_chat_turn, retry_chat_turn

    common: dict[str, Any] = {
        "chat_id": "chat-1",
        "chat_service": service,
        "settings": _settings(),
        "_": "test-user",
    }
    if endpoint == "send":
        return await send_message(message=ChatSendRequest(content="hi"), **common)
    if endpoint == "retry":
        return await retry_chat_turn(**common)
    return await regenerate_chat_turn(**common)


@pytest.mark.unit
@pytest.mark.parametrize("endpoint", ["send", "retry", "regenerate"])
class TestTurnNotQueued:
    """The status is claimed before the enqueue, so a failed enqueue gives it back."""

    @staticmethod
    def _service() -> MagicMock:
        service = MagicMock()
        chat = _chat_dict("chat-1", status="error")
        chat["messages"] = [{"id": "m1", "role": "user", "content": "the question"}]
        service.get_chat.return_value = chat
        return service

    @pytest.mark.asyncio
    async def test_unreachable_queue_marks_the_chat_failed_and_answers_503(
        self, endpoint: str
    ) -> None:
        """The chat ends in ``error`` (Retry works at once), not in ``processing``."""
        service = self._service()
        with (
            patch("chaoscypher_core.services.llm.require_extraction_ready", new=AsyncMock()),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(side_effect=ConnectionError("valkey down")),
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            await _call_turn_endpoint(endpoint, service)

        assert exc_info.value.status_code == 503
        assert exc_info.value.detail["code"] == "CHAT_NOT_QUEUED"
        service.update_chat_status.assert_called_once_with("chat-1", "error")

    @pytest.mark.asyncio
    async def test_full_queue_keeps_its_own_answer(self, endpoint: str) -> None:
        """``QueueFullError`` still maps to 429, and the status is given back too."""
        from chaoscypher_core.exceptions import QueueFullError

        service = self._service()
        with (
            patch("chaoscypher_core.services.llm.require_extraction_ready", new=AsyncMock()),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(side_effect=QueueFullError("llm", current_depth=5, max_depth=5)),
            ),
            pytest.raises(QueueFullError),
        ):
            await _call_turn_endpoint(endpoint, service)

        service.update_chat_status.assert_called_once_with("chat-1", "error")

    @pytest.mark.asyncio
    async def test_a_cancelled_request_marks_the_chat_failed_and_stays_cancelled(
        self, endpoint: str
    ) -> None:
        """A client that leaves during the enqueue does not leave the chat ``processing``."""
        service = self._service()
        with (
            patch("chaoscypher_core.services.llm.require_extraction_ready", new=AsyncMock()),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(side_effect=asyncio.CancelledError),
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            await _call_turn_endpoint(endpoint, service)

        service.update_chat_status.assert_called_once_with("chat-1", "error")

    @pytest.mark.asyncio
    async def test_a_failing_status_write_does_not_hide_the_queue_failure(
        self, endpoint: str
    ) -> None:
        """The caller still hears that the turn was not queued."""
        service = self._service()
        service.update_chat_status.side_effect = RuntimeError("database is locked")
        with (
            patch("chaoscypher_core.services.llm.require_extraction_ready", new=AsyncMock()),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(side_effect=ConnectionError("valkey down")),
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            await _call_turn_endpoint(endpoint, service)
        assert exc_info.value.status_code == 503


# ---------------------------------------------------------------------------
# generate_title — an unusable reply keeps the title the chat has
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestGenerateTitle:
    """The model's reply becomes the title only when it is one."""

    @staticmethod
    async def _generate(reply: str) -> MagicMock:
        service = MagicMock()
        chat = _chat_dict("chat-1")
        chat["messages"] = [{"role": "user", "content": "how do I parse JSON"}]
        service.get_chat.return_value = chat
        settings = _settings()
        settings.chat_context.title_generation_max_chars = 500
        settings.chat_context.auto_generated_title_max_words = 10
        llm_queue = MagicMock()
        llm_queue.queue_operation = AsyncMock(return_value="task-1")
        llm_queue.wait_for_result = AsyncMock(return_value={"content": reply})
        with patch(
            "chaoscypher_core.llm_queue.queue_factory.get_llm_queue_service",
            return_value=llm_queue,
        ):
            await generate_title(
                chat_id="chat-1", chat_service=service, settings=settings, _="test-user"
            )
        return service

    @pytest.mark.asyncio
    async def test_a_usable_reply_is_saved(self) -> None:
        """A short reply is stored without its quotes and full stop."""
        service = await self._generate('"Parsing JSON in Python."')
        service.update_chat.assert_called_once_with(
            chat_id="chat-1", updates={"title": "Parsing JSON in Python"}
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reply", ["", '""', "word " * 40])
    async def test_an_unusable_reply_keeps_the_existing_title(self, reply: str) -> None:
        """Empty or over-long replies must not overwrite a good title."""
        service = await self._generate(reply)
        service.update_chat.assert_not_called()


# ---------------------------------------------------------------------------
# export_chat — JSON + Markdown export
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestExportChatHandler:
    """Tests for GET /chats/{chat_id}/export."""

    @staticmethod
    def _chat_with_marked_history() -> dict[str, Any]:
        chat = _chat_dict("chat-1")
        chat["title"] = "War & Peace Q&A"
        # Internal storage columns the API surface must not leak.
        chat["database_name"] = "default"
        chat["user_id"] = "local"
        chat["messages"] = [
            {
                "id": "m1",
                "role": "user",
                "content": "Who is Pierre?",
                "timestamp": _NOW,
                "extra_metadata": None,
            },
            {
                "id": "m2",
                "role": "tool",
                "content": "{}",
                "timestamp": _NOW,
                "extra_metadata": None,
            },
            {
                "id": "m3",
                "role": "assistant",
                "content": (
                    "Pierre is [[node:node_abc|Pierre Bezukhov]]. "
                    "He inherits a fortune [[cite:C0:S1|war.txt]]."
                ),
                "timestamp": _NOW,
                "extra_metadata": {
                    "chunk_citations": {
                        "C0:S1": {
                            "filename": "war.txt",
                            "sentence_text": "Pierre inherited his father's fortune.",
                        }
                    }
                },
            },
        ]
        return chat

    @pytest.mark.asyncio
    async def test_json_export_wraps_chat_in_data(self) -> None:
        from chaoscypher_cortex.features.chats.api import export_chat

        service = MagicMock()
        service.get_chat.return_value = self._chat_with_marked_history()

        result = await export_chat(
            chat_id="chat-1", chat_service=service, _="test-user", export_format="json"
        )
        # The frontend unwraps response.data.data — body must be {"data": chat}.
        import json as _json

        body = _json.loads(result.body)
        assert body["data"]["id"] == "chat-1"
        assert len(body["data"]["messages"]) == 3
        # An export is the whole conversation, not the window a view loads.
        service.get_chat.assert_called_once_with("chat-1", full_history=True)
        # The export rides the ChatResponse surface: raw storage columns
        # (database_name, user_id) must not leak (2026-07-27 audit).
        assert "database_name" not in body["data"]
        assert "user_id" not in body["data"]

    @pytest.mark.asyncio
    async def test_markdown_export_renders_footnotes_and_strips_markers(self) -> None:
        from chaoscypher_cortex.features.chats.api import export_chat

        service = MagicMock()
        service.get_chat.return_value = self._chat_with_marked_history()

        result = await export_chat(
            chat_id="chat-1", chat_service=service, _="test-user", export_format="markdown"
        )
        text = result.body.decode("utf-8")
        assert "# War & Peace Q&A" in text
        assert "### You" in text
        assert "### Assistant" in text
        assert "**Pierre Bezukhov**" in text
        assert "[^1]" in text
        assert "war.txt" in text
        assert "Pierre inherited his father's fortune." in text
        # No raw markers, no tool rows.
        assert "[[cite:" not in text
        assert "[[node:" not in text
        assert "{}" not in text
        assert result.media_type == "text/markdown"
        assert "attachment" in result.headers["content-disposition"]

    @pytest.mark.asyncio
    async def test_export_unknown_chat_404s(self) -> None:
        from chaoscypher_cortex.features.chats.api import export_chat

        service = MagicMock()
        service.get_chat.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            await export_chat(
                chat_id="missing", chat_service=service, _="test-user", export_format="json"
            )
        assert exc_info.value.status_code == 404


# ---------------------------------------------------------------------------
# regenerate_chat_turn + /send replace_from_message_id (edit-and-resend)
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestRegenerateChatTurnHandler:
    """Tests for POST /chats/{chat_id}/regenerate."""

    @staticmethod
    def _chat(status: str = "active") -> dict[str, Any]:
        chat = _chat_dict("chat-1", status=status)
        chat["messages"] = [
            {"id": "m1", "role": "user", "content": "q1"},
            {"id": "m2", "role": "assistant", "content": "a1"},
            {"id": "m3", "role": "user", "content": "q2"},
            {"id": "m4", "role": "assistant", "content": "a2"},
        ]
        return chat

    @pytest.mark.asyncio
    async def test_truncates_after_last_user_message_and_enqueues(self) -> None:
        from chaoscypher_cortex.features.chats.api import regenerate_chat_turn

        service = MagicMock()
        service.get_chat.return_value = self._chat()

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(return_value="task-r"),
            ) as mock_enqueue,
        ):
            result = await regenerate_chat_turn(
                chat_id="chat-1", chat_service=service, settings=_settings(), _="test-user"
            )

        # Trailing answer dropped, last user message kept — and only after
        # the atomic claim succeeded.
        service.try_begin_processing.assert_called_once_with("chat-1")
        service.truncate_from_message.assert_called_once_with("chat-1", "m3", inclusive=False)
        service.add_message.assert_not_called()
        mock_enqueue.assert_awaited_once()
        assert result.task_id == "task-r"
        # the dropped answer recorded no decoding: this is the first re-ask (audit wave 5)
        assert mock_enqueue.await_args.kwargs["data"]["decoding_attempt"] == 1

    @pytest.mark.asyncio
    async def test_each_regenerate_asks_with_the_next_seed(self) -> None:
        """Under pinned decoding the same history gave the same answer (audit wave 5).

        The answer being dropped recorded its attempt; the turn is enqueued one
        past it, and the shared loop asks with ``resample_decoding``'s seed for it.
        """
        from chaoscypher_cortex.features.chats.api import regenerate_chat_turn

        chat = self._chat()
        chat["messages"][-1]["extra_metadata"] = {"decoding": {"seed": 44, "attempt": 2}}
        service = MagicMock()
        service.get_chat.return_value = chat
        with (
            patch("chaoscypher_core.services.llm.require_extraction_ready", new=AsyncMock()),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(return_value="task-r"),
            ) as mock_enqueue,
        ):
            await regenerate_chat_turn(
                chat_id="chat-1", chat_service=service, settings=_settings(), _="test-user"
            )
        assert mock_enqueue.await_args.kwargs["data"]["decoding_attempt"] == 3

    @pytest.mark.asyncio
    async def test_409_when_processing_or_no_user_message(self) -> None:
        from chaoscypher_cortex.features.chats.api import regenerate_chat_turn

        # Claim lost — a turn is already in flight; the destructive truncate
        # must not run.
        service = MagicMock()
        service.get_chat.return_value = self._chat(status="processing")
        service.try_begin_processing.return_value = False
        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            await regenerate_chat_turn(
                chat_id="chat-1", chat_service=service, settings=_settings(), _="test-user"
            )
        assert exc_info.value.status_code == 409
        service.truncate_from_message.assert_not_called()

        empty = _chat_dict("chat-1")
        empty["messages"] = []
        service.get_chat.return_value = empty
        with pytest.raises(HTTPException) as exc_info:
            await regenerate_chat_turn(
                chat_id="chat-1", chat_service=service, settings=_settings(), _="test-user"
            )
        assert exc_info.value.status_code == 409


@pytest.mark.unit
class TestSendReplaceFromMessage:
    """Edit-and-resend: /send with replace_from_message_id truncates first."""

    @staticmethod
    def _chat() -> dict[str, Any]:
        chat = _chat_dict("chat-1")
        chat["messages"] = [
            {"id": "m1", "role": "user", "content": "original question"},
            {"id": "m2", "role": "assistant", "content": "old answer"},
        ]
        return chat

    @pytest.mark.asyncio
    async def test_truncates_inclusively_then_adds_new_message(self) -> None:
        service = MagicMock()
        service.get_chat.return_value = self._chat()
        body = ChatSendRequest(content="edited question", replace_from_message_id="m1")

        with (
            patch(
                "chaoscypher_core.services.llm.require_extraction_ready",
                new=AsyncMock(),
            ),
            patch(
                "chaoscypher_cortex.features.chats.api.queue_client.enqueue_task",
                new=AsyncMock(return_value="task-e"),
            ),
        ):
            result = await send_message(
                chat_id="chat-1",
                message=body,
                chat_service=service,
                settings=_settings(),
                _="test-user",
            )

        service.try_begin_processing.assert_called_once_with("chat-1")
        service.truncate_from_message.assert_called_once_with("chat-1", "m1", inclusive=True)
        service.add_message.assert_called_once_with(
            "chat-1", role="user", content="edited question"
        )
        assert result.task_id == "task-e"

    @pytest.mark.asyncio
    async def test_409_when_anchor_is_not_a_user_message(self) -> None:
        service = MagicMock()
        service.get_chat.return_value = self._chat()
        body = ChatSendRequest(content="x", replace_from_message_id="m2")  # assistant row

        with patch(
            "chaoscypher_core.services.llm.require_extraction_ready",
            new=AsyncMock(),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await send_message(
                    chat_id="chat-1",
                    message=body,
                    chat_service=service,
                    settings=_settings(),
                    _="test-user",
                )
        assert exc_info.value.status_code == 409
        service.truncate_from_message.assert_not_called()
        service.add_message.assert_not_called()


# ---------------------------------------------------------------------------
# chat_events — SSE pre-subscribe terminal-status window
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestChatEventsSentinel:
    """The __subscribed__ sentinel closes the pre-subscribe lost-done window."""

    @pytest.mark.asyncio
    async def test_terminal_flip_between_precheck_and_subscribe_emits_done(self) -> None:
        """Status flips terminal in the window → stream emits done, not a hang.

        The fake subscription yields only the sentinel and then blocks
        forever — exactly what happens when the worker's ``done`` was
        published before SUBSCRIBE landed. The generator must reconcile on
        the sentinel and finish instead of waiting on a dead channel.
        """
        import asyncio
        import json as _json

        from chaoscypher_cortex.features.chats.api import chat_events

        processing = _chat_dict("chat-1", status="processing")
        completed = _chat_dict("chat-1", status="completed")

        service = MagicMock()
        # First read: pre-subscribe check (processing → falls through to
        # subscribe). Second read: sentinel reconciliation (completed).
        service.get_chat_summary.side_effect = [processing, completed]

        request = MagicMock()
        request.is_disconnected = AsyncMock(return_value=False)

        async def fake_subscribe(chat_id: str) -> Any:
            yield {"type": "__subscribed__", "data": {}}
            # Simulate a channel that will never carry another message.
            await asyncio.Event().wait()

        async def _collect(iterator: Any) -> list[bytes]:
            return [frame async for frame in iterator]

        with patch(
            "chaoscypher_cortex.features.chats.api.subscribe_chat_events",
            new=fake_subscribe,
        ):
            response = await chat_events(
                chat_id="chat-1", request=request, chat_service=service, _="test-user"
            )
            # A hang here means the sentinel reconciliation is broken.
            frames = await asyncio.wait_for(_collect(response.body_iterator), timeout=5)

        assert len(frames) == 1
        payload = _json.loads(frames[0].decode().removeprefix("data: ").strip())
        assert payload["type"] == "done"
        assert payload["status"] == "completed"
        # The sentinel itself was never forwarded to the client.
        assert all(b"__subscribed__" not in frame for frame in frames)
        assert service.get_chat_summary.call_count == 2


# ---------------------------------------------------------------------------
# list_chats — server-side title search
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestListChatsSearch:
    """The q param reaches the service as a title-substring filter."""

    @pytest.mark.asyncio
    async def test_q_forwarded_to_service(self) -> None:
        service = MagicMock()
        service.list_chats.return_value = []
        service.count_chats.return_value = 0

        await list_chats(
            chat_service=service, pagination=(1, 50), _="test-user", scoped=None, q="peace"
        )

        assert service.list_chats.call_args.kwargs["search"] == "peace"
        assert service.count_chats.call_args.kwargs["search"] == "peace"
