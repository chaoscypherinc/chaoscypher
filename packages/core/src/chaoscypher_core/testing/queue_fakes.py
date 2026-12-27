# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Helpers for mock-Valkey queue-client tests.

``QueueClient`` loads ``queue:task:*`` hashes through a pipelined HGETALL
(``_load_task_records``). The mock-based suites stub ``valkey.hgetall`` per
key; :func:`serve_pipeline_hgetall` makes their pipeline mock answer queued
``hgetall`` calls from that same stub, so a test keeps one source of task
hashes whichever path reads them. Test infrastructure only.
"""

from __future__ import annotations

import inspect
from typing import Any
from unittest.mock import AsyncMock, MagicMock


async def _resolve(value: Any) -> Any:
    """Await *value* when a stub returned an awaitable, else pass it through."""
    return await value if inspect.isawaitable(value) else value


def serve_pipeline_hgetall(valkey: MagicMock, pipeline: MagicMock | None = None) -> MagicMock:
    """Route ``pipeline.hgetall(key)`` + ``execute()`` to ``valkey.hgetall(key)``.

    Args:
        valkey: The mock Valkey client whose ``hgetall`` stub holds the hashes.
            Read at execute time, so a test may replace the stub afterwards.
        pipeline: The pipeline mock ``valkey.pipeline()`` returns. Defaults to
            ``valkey.pipeline.return_value``.

    Returns:
        The pipeline mock. ``execute()`` returns the HGETALL results in queue
        order when any were queued, and the pipeline's previous
        ``execute`` result otherwise (so hset/zadd recorders keep working).
    """
    pipe = pipeline if pipeline is not None else valkey.pipeline.return_value
    queued: list[Any] = []
    fallback = pipe.execute

    def _hgetall(key: Any) -> MagicMock:
        queued.append(key)
        return pipe

    async def _execute(*args: Any, **kwargs: Any) -> Any:
        """Answer the queued reads, or run the pipeline as it was."""
        if not queued:
            return await _resolve(fallback(*args, **kwargs))
        keys = list(queued)
        queued.clear()
        return [await _resolve(valkey.hgetall(key)) for key in keys]

    pipe.hgetall = MagicMock(side_effect=_hgetall)
    pipe.execute = AsyncMock(side_effect=_execute)
    return pipe
