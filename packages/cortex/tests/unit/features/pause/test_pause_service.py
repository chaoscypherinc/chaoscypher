# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for PauseService.

Focuses on service-level orchestration: repository delegation on
pause, repository delegation PLUS immediate recovery on resume
(so the user doesn't wait for the next periodic pass), and the
system-state shape returned to the API layer.
"""

import contextlib
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import pytest

from chaoscypher_core.exceptions import ConflictError, NotFoundError
from chaoscypher_cortex.features.pause.service import PauseService


def _adapter_stub() -> MagicMock:
    """Adapter stand-in whose session_scope is a working async CM."""
    adapter = MagicMock()

    @contextlib.asynccontextmanager
    async def _scope() -> AsyncIterator[MagicMock]:
        yield MagicMock()

    adapter.session_scope = _scope
    adapter.get_oldest_waiting_extraction.return_value = None
    return adapter


def _settings() -> MagicMock:
    return MagicMock(current_database="default")


@pytest.mark.asyncio
async def test_pause_source_delegates() -> None:
    repo = MagicMock()
    repo.pause_source = MagicMock(return_value=1)
    recovery = AsyncMock()

    service = PauseService(
        repository=repo, source_recovery=recovery, adapter=_adapter_stub(), settings=_settings()
    )
    await service.pause_source(source_id="s-1", database_name="default", reason="x")

    repo.pause_source.assert_called_once_with(source_id="s-1", database_name="default", reason="x")
    recovery.recover_source.assert_not_awaited()


@pytest.mark.asyncio
async def test_pause_source_missing_raises_not_found() -> None:
    """Pausing a nonexistent source 404s instead of reporting success."""
    repo = MagicMock()
    repo.pause_source = MagicMock(return_value=0)
    repo.source_exists = MagicMock(return_value=False)
    recovery = AsyncMock()

    service = PauseService(
        repository=repo, source_recovery=recovery, adapter=_adapter_stub(), settings=_settings()
    )
    with pytest.raises(NotFoundError):
        await service.pause_source(source_id="nope", database_name="default", reason=None)


@pytest.mark.asyncio
async def test_pausing_a_source_an_mcp_client_extracts_is_a_conflict() -> None:
    """The source is there, so "not found" would send the caller looking for it."""
    repo = MagicMock()
    repo.pause_source = MagicMock(return_value=0)
    repo.source_exists = MagicMock(return_value=True)

    service = PauseService(
        repository=repo, source_recovery=AsyncMock(), adapter=_adapter_stub(), settings=_settings()
    )
    with pytest.raises(ConflictError, match="MCP client"):
        await service.pause_source(source_id="s-1", database_name="default", reason=None)


@pytest.mark.asyncio
async def test_resume_source_triggers_recovery() -> None:
    """Resuming calls recover_source so the user gets instant feedback."""
    repo = MagicMock()
    repo.resume_source = MagicMock(return_value=1)
    recovery = AsyncMock()
    recovery.recover_source = AsyncMock(return_value=True)

    service = PauseService(
        repository=repo, source_recovery=recovery, adapter=_adapter_stub(), settings=_settings()
    )
    await service.resume_source(source_id="s-1", database_name="default")

    repo.resume_source.assert_called_once_with(source_id="s-1", database_name="default")
    recovery.recover_source.assert_awaited_once_with(source_id="s-1", database_name="default")


@pytest.mark.asyncio
async def test_resume_source_missing_raises_not_found_without_recovery() -> None:
    """Resuming a nonexistent source 404s and does NOT fire recovery."""
    repo = MagicMock()
    repo.resume_source = MagicMock(return_value=0)
    recovery = AsyncMock()

    service = PauseService(
        repository=repo, source_recovery=recovery, adapter=_adapter_stub(), settings=_settings()
    )
    with pytest.raises(NotFoundError):
        await service.resume_source(source_id="nope", database_name="default")
    recovery.recover_source.assert_not_awaited()


@pytest.mark.asyncio
async def test_pause_sources_bulk_returns_count() -> None:
    repo = MagicMock()
    repo.pause_sources = MagicMock(return_value=5)
    recovery = AsyncMock()

    service = PauseService(
        repository=repo, source_recovery=recovery, adapter=_adapter_stub(), settings=_settings()
    )
    count = await service.pause_sources(
        source_ids=["a", "b", "c", "d", "e"],
        database_name="default",
        reason="test",
    )
    assert count == 5


@pytest.mark.asyncio
async def test_resume_sources_triggers_recovery_per_source() -> None:
    repo = MagicMock()
    repo.resume_sources = MagicMock(return_value=3)
    recovery = AsyncMock()
    recovery.recover_source = AsyncMock(return_value=True)

    service = PauseService(
        repository=repo, source_recovery=recovery, adapter=_adapter_stub(), settings=_settings()
    )
    count = await service.resume_sources(source_ids=["a", "b", "c"], database_name="default")

    assert count == 3
    assert recovery.recover_source.await_count == 3


@pytest.mark.asyncio
async def test_resume_sources_continues_on_per_source_error() -> None:
    """One failing recover_source call shouldn't abort the bulk resume."""
    repo = MagicMock()
    repo.resume_sources = MagicMock(return_value=3)
    recovery = AsyncMock()
    recovery.recover_source = AsyncMock(side_effect=[True, RuntimeError("boom"), True])

    service = PauseService(
        repository=repo, source_recovery=recovery, adapter=_adapter_stub(), settings=_settings()
    )
    count = await service.resume_sources(source_ids=["a", "b", "c"], database_name="default")

    assert count == 3
    assert recovery.recover_source.await_count == 3


@pytest.mark.asyncio
async def test_pause_system() -> None:
    repo = MagicMock()
    recovery = AsyncMock()

    service = PauseService(
        repository=repo, source_recovery=recovery, adapter=_adapter_stub(), settings=_settings()
    )
    await service.pause_system(reason="deploy")

    repo.pause_system.assert_called_once_with(reason="deploy", paused_by="user")


@pytest.mark.asyncio
async def test_resume_system_does_not_trigger_per_source_recovery() -> None:
    """Resuming the global flag leaves per-source recovery to the next reconciler pass.

    A global resume shouldn't walk the whole source table from the API handler.
    """
    repo = MagicMock()
    recovery = AsyncMock()

    service = PauseService(
        repository=repo, source_recovery=recovery, adapter=_adapter_stub(), settings=_settings()
    )
    await service.resume_system()

    repo.resume_system.assert_called_once()
    recovery.recover_source.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_system_status_shape() -> None:
    repo = MagicMock()
    repo.get_system_state = MagicMock(
        return_value={
            "processing_paused": True,
            "processing_paused_at": "2026-04-11T12:00:00",
            "processing_paused_reason": "test",
        }
    )
    recovery = AsyncMock()

    service = PauseService(
        repository=repo, source_recovery=recovery, adapter=_adapter_stub(), settings=_settings()
    )
    status = await service.get_system_status()

    assert status == {
        "paused": True,
        "paused_at": "2026-04-11T12:00:00",
        "reason": "test",
        "paused_by": None,
    }
