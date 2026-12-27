# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Waiting for something to happen, never for a time to pass.

A fixed sleep before an assertion passes on a quiet machine and fails on a busy one. A test
waits for the thing itself: an ``asyncio.Event`` where the code offers a place to set one, a
condition with :func:`until` where it does not. ``WAIT_SECONDS`` is only how long a test
that is already broken takes to say so, so it is long.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any


WAIT_SECONDS = 30.0


async def until(check: Callable[[], bool], seconds: float = WAIT_SECONDS) -> None:
    """Let the event loop run until ``check()`` holds; fail the test after ``seconds``."""
    deadline = asyncio.get_running_loop().time() + seconds
    while not check():
        assert asyncio.get_running_loop().time() < deadline, "timed out waiting"
        await asyncio.sleep(0.005)


class SlowSyncCall:
    """A synchronous call that ends when the test says so: it must not run on the event loop.

    Called on a thread, it waits for ``release``, which the test sets from the loop. Called on
    the loop itself, nobody can set it: the wait runs out and ``released`` holds ``False``.
    """

    def __init__(self, returns: Any = None, *, seconds: float = WAIT_SECONDS) -> None:
        """A call that answers ``returns`` once released, or after ``seconds``."""
        self.entered = threading.Event()
        self.release = threading.Event()
        self.released: list[bool] = []
        self._returns = returns
        self._seconds = seconds

    def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
        """Wait to be released, note whether that happened, and answer."""
        self.entered.set()
        self.released.append(self.release.wait(self._seconds))
        return self._returns
