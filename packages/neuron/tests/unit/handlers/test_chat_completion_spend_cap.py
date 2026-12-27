# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The background chat handler must enforce the LLM daily spend cap.

Regression: ``_run_chat_completion`` calls the chat provider directly — it
bypasses ``LLMQueueService._chat_handler_wrapper`` (the queued chat path that
enforces the cap), so a configured ``max_tokens_per_day`` was silently ignored
on the primary chat surface. A tool-calling loop could run unbounded hosted-LLM
spend and the daily total was never recorded.

The fix mirrors the interactive ``stream_chat_response`` path: ``_spend_check``
before the first LLM call (raising the permanent ``LLMSpendCapExceededError``
when a cap is reached) and ``_spend_record`` after a successful turn. Both open a
short-lived adapter on the active database's ``app.db`` — the same pattern the
LLM-queue worker already uses in ``_chat_handler_wrapper``.

The helper tests mirror ``core .../streaming/chat/test_spend_enforcement.py``;
the wiring tests drive ``_run_chat_completion`` against the idempotency module's
real-SQLite harness to prove the gate blocks before, and records after, the call.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.exceptions import LLMSpendCapExceededError
from chaoscypher_core.services.chat.management.service import ChatService
from chaoscypher_core.services.llm.spend import _reset_tracker_for_tests
from chaoscypher_neuron.handlers import chat_completion as cc

# Reuse the idempotency harness verbatim — same seams, same scripted async stream.
from .test_chat_completion_idempotency import (
    _patch_streaming_seams,
    _run_kwargs,
    _stream,
)


if TYPE_CHECKING:
    from collections.abc import Iterator


_ADAPTER_FACTORY = "chaoscypher_core.database.adapter_factory.get_sqlite_adapter"


@pytest.fixture
def chat_service(tmp_path: Path) -> Iterator[ChatService]:
    """A real SQLite-backed ChatService with one chat already created.

    A local copy of the idempotency module's fixture — kept here (rather than
    imported) so the test parameter name does not shadow the imported fixture
    symbol, which the linter flags as a redefinition.
    """
    db_path = tmp_path / "app.db"
    engine = get_engine(str(db_path))
    SQLModel.metadata.create_all(engine, checkfirst=True)
    adapter = SqliteAdapter(str(db_path), database_name="default")
    adapter.connect()
    service = ChatService(storage=adapter, database_name="default")
    service.create_chat(chat_id="chat-1", title="Test")
    yield service
    adapter.disconnect()


@pytest.fixture(autouse=True)
def _fresh_tracker() -> Iterator[None]:
    """Each test starts with a clean process-wide spend tracker."""
    _reset_tracker_for_tests()
    yield
    _reset_tracker_for_tests()


def _settings(per_day: int | None = None) -> MagicMock:
    settings = MagicMock()
    settings.current_database = "test_db"
    settings.llm.max_tokens_per_day = per_day
    settings.llm.max_tokens_per_source = None
    return settings


# ===========================================================================
# _spend_check / _spend_record helpers (mirror the streaming-path unit tests)
# ===========================================================================


@patch(_ADAPTER_FACTORY)
def test_spend_check_raises_when_daily_cap_reached(mock_get_adapter: MagicMock) -> None:
    """The pre-call gate raises (and disconnects its adapter) once the cap is hit."""
    adapter = MagicMock()
    adapter.get_daily_token_spend.return_value = 10_000
    mock_get_adapter.return_value = adapter

    with pytest.raises(LLMSpendCapExceededError):
        cc._spend_check(_settings(per_day=5_000), "default")

    adapter.disconnect.assert_called_once()


@patch(_ADAPTER_FACTORY)
def test_spend_check_passes_when_under_cap(mock_get_adapter: MagicMock) -> None:
    """Under the cap, the gate does not raise but still disconnects its adapter."""
    adapter = MagicMock()
    adapter.get_daily_token_spend.return_value = 100
    mock_get_adapter.return_value = adapter

    cc._spend_check(_settings(per_day=5_000), "default")  # no raise

    adapter.disconnect.assert_called_once()


@patch(_ADAPTER_FACTORY)
def test_spend_check_cap_error_survives_disconnect_failure(mock_get_adapter: MagicMock) -> None:
    """A close failure in the ``finally`` must not mask the spend-cap error.

    An exception raised from a ``finally`` REPLACES the in-flight one, so an
    unguarded ``disconnect()`` turned the permanent ``LLMSpendCapExceededError``
    (is_retryable=False) into an unclassified error the queue retries against a
    still-exceeded cap.
    """
    adapter = MagicMock()
    adapter.get_daily_token_spend.return_value = 10_000
    adapter.disconnect.side_effect = RuntimeError("session close failed")
    mock_get_adapter.return_value = adapter

    with pytest.raises(LLMSpendCapExceededError):
        cc._spend_check(_settings(per_day=5_000), "default")


@patch(_ADAPTER_FACTORY)
def test_spend_record_adds_turn_tokens_to_daily_total(mock_get_adapter: MagicMock) -> None:
    """A completed turn's tokens are written to the persisted daily total."""
    adapter = MagicMock()
    mock_get_adapter.return_value = adapter

    cc._spend_record("default", 1234)

    adapter.add_daily_token_spend.assert_called_once()
    assert adapter.add_daily_token_spend.call_args.kwargs["tokens"] == 1234
    adapter.disconnect.assert_called_once()


@patch(_ADAPTER_FACTORY, side_effect=OSError("disk gone"))
def test_a_database_that_does_not_open(mock_get_adapter: MagicMock) -> None:
    """With a cap the call is refused and spent tokens stay counted; without one neither matters."""
    from chaoscypher_core.exceptions import LLMSpendCheckError

    cc._spend_check(_settings(per_day=None), "default")
    mock_get_adapter.assert_not_called()
    with pytest.raises(LLMSpendCheckError):
        cc._spend_check(_settings(per_day=5_000), "default")
    cc._spend_record("default", 5_000)

    adapter = MagicMock()
    adapter.get_daily_token_spend.return_value = 0
    adapter.add_daily_token_spend.side_effect = OSError("disk gone")
    mock_get_adapter.side_effect = None
    mock_get_adapter.return_value = adapter
    with pytest.raises(LLMSpendCapExceededError):
        cc._spend_check(_settings(per_day=5_000), "default")


# ===========================================================================
# _run_chat_completion wiring: gate blocks before, records after
# ===========================================================================


@pytest.mark.asyncio
async def test_run_chat_completion_blocks_llm_when_cap_reached(
    chat_service: ChatService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the daily cap is reached, the turn never calls the provider.

    ``_spend_check`` raises the permanent ``LLMSpendCapExceededError`` before the
    first LLM call, so no tokens are spent and the error propagates to the outer
    handler (which marks the chat failed without retry).
    """
    provider = MagicMock()
    provider.chat = AsyncMock()  # must NOT be awaited — the cap blocks first
    tool_executor = MagicMock()

    _patch_streaming_seams(
        monkeypatch,
        setup_chat_providers=lambda *a, **k: (provider, tool_executor, []),
    )

    def _raise(*_args: Any) -> None:
        raise LLMSpendCapExceededError(scope="day", cap_tokens=5_000, consumed_tokens=10_000)

    monkeypatch.setattr(cc, "_spend_check", _raise)

    with pytest.raises(LLMSpendCapExceededError):
        await cc._run_chat_completion(**_run_kwargs(chat_service))

    provider.chat.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_run_chat_completion_records_spend_on_success(
    chat_service: ChatService, monkeypatch: pytest.MonkeyPatch, cached: bool
) -> None:
    """A successful turn records its estimated tokens against the daily cap; a replayed one none."""
    provider = MagicMock()
    provider.chat = AsyncMock(
        side_effect=[
            _stream(
                {"type": "done", "content": "Final answer", "tool_calls": None, "cached": cached}
            )
        ]
    )
    tool_executor = MagicMock()

    _patch_streaming_seams(
        monkeypatch,
        setup_chat_providers=lambda *a, **k: (provider, tool_executor, []),
    )
    # Neutralise the pre-call gate so it doesn't touch a real adapter; the
    # recording seam is what this test asserts.
    monkeypatch.setattr(cc, "_spend_check", lambda *_args: None)
    record = MagicMock()
    monkeypatch.setattr(cc, "_spend_record", record)

    result = await cc._run_chat_completion(**_run_kwargs(chat_service))

    assert result["success"] is True
    if cached:
        record.assert_not_called()
        return
    record.assert_called_once()
    # Second positional arg is the estimated input+output token total.
    assert record.call_args.args[1] > 0


@pytest.mark.asyncio
async def test_run_chat_completion_records_spend_when_the_loop_errors(
    chat_service: ChatService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed turn records what it burned — the error arm used to return first.

    The handler's only record call sat AFTER the ``error_occurred`` bail-out,
    which returns, so a turn that ran tool iterations and then hit a stream
    error recorded zero tokens and the next turn's cap guard read a counter
    that had not moved. The CLI turn on this same shared loop records before
    its error check (``cli/commands/chat.py``), pinned there by
    ``test_run_chat_turn_raises_chat_turn_error_on_loop_error``.
    """
    tool_call = {"function": {"name": "search", "arguments": "{}"}, "id": "tc-1"}
    provider = MagicMock()
    provider.chat = AsyncMock(
        side_effect=[
            # A first call that spends tokens and asks for a tool…
            _stream({"type": "done", "content": "Looking that up.", "tool_calls": [tool_call]}),
            # …then the follow-up call fails. Everything above was still billed.
            _stream({"type": "error", "error": "transient LLM outage"}),
        ]
    )
    tool_executor = MagicMock()
    tool_executor.execute_tool = AsyncMock(return_value={"hits": ["a result the LLM was sent"]})

    _patch_streaming_seams(
        monkeypatch,
        setup_chat_providers=lambda *a, **k: (provider, tool_executor, [tool_call]),
    )
    monkeypatch.setattr(cc, "_spend_check", lambda *_args: None)
    record = MagicMock()
    monkeypatch.setattr(cc, "_spend_record", record)

    result = await cc._run_chat_completion(**_run_kwargs(chat_service))

    # Spend is recorded even for a failed turn: each call, as it ended.
    assert result["success"] is False
    assert provider.chat.await_count == 2
    first, second = (call.args[1] for call in record.call_args_list)
    # The tool result the second call was sent is part of what was billed.
    assert second > first > 0


@pytest.mark.asyncio
async def test_a_turn_that_raises_has_recorded_its_calls(
    chat_service: ChatService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queue runs a dropped turn again, up to five times: each attempt counts.

    The old record sat after the loop returned, so a call that raised left the
    counter where it was and every retry was free as far as the limit knew.
    """

    async def _dropped() -> Any:
        yield {"type": "content", "delta": "Half", "accumulated": "Half"}
        raise ConnectionError("connection dropped")

    provider = MagicMock()
    provider.chat = AsyncMock(side_effect=[_dropped()])
    _patch_streaming_seams(
        monkeypatch,
        setup_chat_providers=lambda *a, **k: (provider, MagicMock(), []),
    )
    monkeypatch.setattr(cc, "_spend_check", lambda *_args: None)
    record = MagicMock()
    monkeypatch.setattr(cc, "_spend_record", record)

    with pytest.raises(ConnectionError):
        await cc._run_chat_completion(**_run_kwargs(chat_service))

    record.assert_called_once()
    assert record.call_args.args[1] > 0


@pytest.mark.asyncio
async def test_a_chat_is_checked_and_counted_in_its_own_database(
    chat_service: ChatService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user can have switched databases while the turn waited in the queue."""
    provider = MagicMock()
    provider.chat = AsyncMock(side_effect=[_stream({"type": "done", "content": "Answer"})])
    _patch_streaming_seams(
        monkeypatch, setup_chat_providers=lambda *a, **k: (provider, MagicMock(), [])
    )
    check, record = MagicMock(), MagicMock()
    monkeypatch.setattr(cc, "_spend_check", check)
    monkeypatch.setattr(cc, "_spend_record", record)
    kwargs = _run_kwargs(chat_service)
    kwargs["settings"] = kwargs["settings"].model_copy(update={"current_database": "elsewhere"})
    await cc._run_chat_completion(**kwargs)

    assert chat_service.database_name != "elsewhere"
    assert check.call_args.args[1] == chat_service.database_name
    assert record.call_args.args[0] == chat_service.database_name


@pytest.mark.asyncio
async def test_a_tools_own_model_call_is_checked_and_recorded(
    chat_service: ChatService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The callback the tools get (summarize, the question router) is metered too."""
    provider = MagicMock()
    provider.chat = AsyncMock(
        side_effect=[_stream({"type": "done", "content": "Final answer", "tool_calls": None})]
    )
    given: dict[str, Any] = {}

    def _setup(*_args: Any, **kwargs: Any) -> tuple[Any, Any, list[Any]]:
        given.update(kwargs)
        return provider, MagicMock(), []

    _patch_streaming_seams(monkeypatch, setup_chat_providers=_setup)
    tool_provider = MagicMock()
    tool_provider.chat = AsyncMock(return_value={"content": "A summary."})
    factory = MagicMock()
    factory.get_chat_provider.return_value = tool_provider
    monkeypatch.setattr("chaoscypher_core.llm_queue.factory.get_provider_factory", lambda: factory)
    check, record = MagicMock(), MagicMock()
    monkeypatch.setattr(cc, "_spend_check", check)
    monkeypatch.setattr(cc, "_spend_record", record)
    await cc._run_chat_completion(**_run_kwargs(chat_service))
    check.reset_mock()
    record.reset_mock()

    callback = given["llm_chat_callback_override"]
    assert await callback([{"role": "user", "content": "Sum it up"}]) == {"content": "A summary."}
    check.assert_called_once()
    assert record.call_args.args[1] > 0

    check.side_effect = LLMSpendCapExceededError(scope="day", cap_tokens=1, consumed_tokens=2)
    with pytest.raises(LLMSpendCapExceededError):
        await callback([{"role": "user", "content": "Again"}])
    assert tool_provider.chat.await_count == 1
