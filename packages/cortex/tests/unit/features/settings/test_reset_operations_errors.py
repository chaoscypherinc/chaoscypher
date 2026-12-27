# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Regression tests guarding reset helpers against swallowing failures.

Before the 2026-04-18 critical fix, each helper caught Exception, set
its counters to 0, and allowed the caller to return
``{"status": "success", ...}`` at HTTP 200 - hiding real DB / FS
failures from operators. These tests assert the helpers now re-raise.
"""

from __future__ import annotations

import pathlib
from unittest.mock import MagicMock, patch

import pytest

from chaoscypher_core.services.reset import operations as reset_operations


class _BoomError(RuntimeError):
    """Sentinel exception raised from mocked dependencies."""


def _make_failing_session(error: Exception) -> MagicMock:
    """Build a context-managed session whose query call raises ``error``."""
    session = MagicMock()
    session.__enter__.return_value = session
    session.__exit__.return_value = None
    session.exec.side_effect = error
    session.commit.return_value = None
    return session


@pytest.mark.asyncio
async def test_delete_import_files_propagates_when_rmtree_fails() -> None:
    class _Paths:
        data_dir = str(pathlib.Path("/tmp/does-not-exist-xyz"))
        databases_subdir = "databases"
        imports_subdir = "imports"

    class _Settings:
        paths = _Paths()

    stats: dict[str, object] = {}

    with (
        patch("pathlib.Path.exists", return_value=True),
        patch("shutil.rmtree", side_effect=_BoomError("rmtree blew up")),
        pytest.raises(_BoomError),
    ):
        await reset_operations._delete_import_files(_Settings(), "test_db", stats)


@pytest.mark.asyncio
async def test_reset_queue_stats_propagates_when_pipeline_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """reset_queue_stats must raise on pipeline.execute failure."""
    from chaoscypher_core.services.reset import ResetOperations

    failing_pipeline = MagicMock()
    failing_pipeline.unlink.return_value = None
    failing_pipeline.execute.side_effect = _BoomError("pipeline.execute failed")

    fake_client = MagicMock()

    async def _fake_keys(_pattern: str) -> list[str]:
        return ["queue:task:1"]

    fake_client.keys.side_effect = _fake_keys
    fake_client.pipeline.return_value = failing_pipeline

    fake_queue_client = MagicMock()
    fake_queue_client.client = fake_client
    fake_queue_client.monitor = None

    monkeypatch.setattr(
        "chaoscypher_core.queue.queue_client",
        fake_queue_client,
    )

    ops = ResetOperations(database_name="test_db", settings_manager=None)  # type: ignore[arg-type]
    with pytest.raises(_BoomError):
        await ops.reset_queue_stats()
