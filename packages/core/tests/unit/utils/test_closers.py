# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``run_closers``: every closer runs, whatever an earlier one did."""

from __future__ import annotations

import asyncio

import pytest
import structlog

from chaoscypher_core.utils.closers import run_closers


@pytest.mark.asyncio
async def test_a_closer_that_raises_is_logged_and_the_next_ones_run() -> None:
    ran: list[str] = []

    async def fails() -> None:
        ran.append("fails")
        raise RuntimeError("made up")

    async def works() -> None:
        ran.append("works")

    with structlog.testing.capture_logs() as events:
        await run_closers([fails, works, fails, works])

    assert ran == ["fails", "works", "fails", "works"]
    assert [(e["event"], e["error_type"], e["error_message"]) for e in events] == [
        ("closer_failed", "RuntimeError", "made up")
    ] * 2
    assert events[0]["closer"].endswith("fails")


@pytest.mark.asyncio
async def test_a_cancellation_is_passed_on() -> None:
    async def cancelled() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await run_closers([cancelled])
