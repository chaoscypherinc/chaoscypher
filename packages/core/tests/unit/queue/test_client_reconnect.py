# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A Cortex that started without Valkey finds it later, without a restart."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from valkey.exceptions import AuthenticationError
from valkey.exceptions import ConnectionError as ValkeyConnectionError

from chaoscypher_core.app_config import Settings
from chaoscypher_core.queue import client as client_module
from chaoscypher_core.queue.client import QueueClient, QueueUnavailableError


pytestmark = pytest.mark.asyncio


@pytest.fixture
def ping(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Valkey's answer to the client; it is away until a test says otherwise."""
    answer = AsyncMock(side_effect=ValkeyConnectionError("refused"))
    monkeypatch.setattr(client_module, "Valkey", MagicMock(return_value=MagicMock(ping=answer)))
    return answer


async def _started_without_valkey() -> QueueClient:
    client = QueueClient()
    settings = Settings()
    settings.queue.connection_max_retries = 1
    assert await client.connect_with_retry(settings) is False
    return client


async def _attempt_ends(client: QueueClient) -> None:
    assert client._reconnect_task is not None
    async with asyncio.timeout(5):
        await client._reconnect_task


async def test_a_call_fails_at_once_and_a_later_one_finds_the_queue(ping: AsyncMock) -> None:
    client = await _started_without_valkey()
    ping.side_effect = None

    with pytest.raises(QueueUnavailableError):
        await client.enqueue("operations", "cleanup_orphans", {})
    await _attempt_ends(client)

    assert client.is_available
    client.reconnect_soon()
    assert client._reconnect_task is None  # nothing left to do


async def test_attempts_are_seconds_apart_and_never_two_at_once(
    ping: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = await _started_without_valkey()
    before = ping.await_count

    for _ in range(20):
        client.reconnect_soon()
    await _attempt_ends(client)
    for _ in range(20):
        client.reconnect_soon()
    assert client._reconnect_task is None
    assert ping.await_count == before + 1

    monkeypatch.setattr(client, "_reconnect_not_before", 0.0)
    client.reconnect_soon()
    await _attempt_ends(client)
    assert ping.await_count == before + 2


async def test_nobody_gets_a_client_that_has_not_answered(ping: AsyncMock) -> None:
    client = await _started_without_valkey()
    answer = asyncio.Event()
    ping.side_effect = answer.wait

    client.reconnect_soon()
    await asyncio.sleep(0.01)
    assert client.client is None
    answer.set()
    await _attempt_ends(client)
    assert client.is_available


async def test_a_stop_ends_the_attempt(ping: AsyncMock) -> None:
    client = await _started_without_valkey()
    ping.side_effect = asyncio.Event().wait
    client.reconnect_soon()
    await asyncio.sleep(0.01)

    async with asyncio.timeout(5):
        await client.disconnect()

    client.reconnect_soon()
    assert client._reconnect_task is None


async def test_no_attempt_without_a_start_that_gave_up(ping: AsyncMock) -> None:
    """The CLI and the worker never ask for one: no queue there means no queue."""
    client = QueueClient()
    client.reconnect_soon()
    assert client._reconnect_task is None
    ping.assert_not_awaited()


async def test_a_corrected_address_is_used_without_a_restart(
    ping: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = await _started_without_valkey()
    corrected = Settings()
    corrected.queue.queue_host = "queue.example"
    monkeypatch.setattr("chaoscypher_core.app_config.get_settings", lambda: corrected)
    ping.side_effect = None

    client.reconnect_soon()
    await _attempt_ends(client)

    assert client_module.Valkey.call_args.kwargs["host"] == "queue.example"


async def test_a_refused_password_is_not_tried_every_few_seconds(ping: AsyncMock) -> None:
    client = await _started_without_valkey()
    loop = asyncio.get_running_loop()

    client.reconnect_soon()
    await _attempt_ends(client)
    assert client._reconnect_not_before - loop.time() <= 5

    client._reconnect_not_before = 0.0
    ping.side_effect = AuthenticationError("invalid username-password pair")
    client.reconnect_soon()
    await _attempt_ends(client)
    assert client._reconnect_not_before - loop.time() > 50


async def test_the_same_failure_is_a_warning_only_once(
    ping: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = MagicMock()
    monkeypatch.setattr(client_module, "logger", log)
    client = QueueClient()
    settings = Settings()

    for _ in range(3):
        await client.connect(settings)
    assert log.warning.call_count == 1

    ping.side_effect = ValkeyConnectionError("another reason")
    await client.connect(settings)
    assert log.warning.call_count == 2
