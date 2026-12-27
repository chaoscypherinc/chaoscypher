# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The worker is ready for its first task without the libraries only some tasks use."""

from __future__ import annotations

from typing import TYPE_CHECKING

from chaoscypher_core.testing.entry_points import HEAVY_LIBRARIES, loaded_after


if TYPE_CHECKING:
    from pathlib import Path


START = """
import asyncio
from chaoscypher_neuron import worker

async def start():
    ctx = {}
    await worker.setup_shared(ctx)
    await worker.setup_llm_handlers(ctx)
    await worker.setup_operations_handlers(ctx)
    await worker.install_task_databases(ctx)
    await worker._run_startup_recovery(ctx)
    print("ready", len(worker.queue_client.handlers))

asyncio.run(start())
"""


def test_the_worker_starts_without_a_heavy_library(tmp_path: Path) -> None:
    loaded, output = loaded_after(START, (*HEAVY_LIBRARIES, "fastapi", "mcp"), home=tmp_path)
    assert loaded == []
    assert "ready 2" in output
