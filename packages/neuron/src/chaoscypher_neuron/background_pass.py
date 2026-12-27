# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""One pass of a periodic loop's blocking work, in a thread with a session of its own.

The thread opens and closes the session. A loop that gave up on the thread and closed
the session itself stopped the event loop until the running statement ended, and rolled
back half of what the thread had done. So nothing here gives up on a running pass: past
its time limit it is asked to end, and waited for.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import threading
from collections import defaultdict
from collections.abc import Callable
from time import monotonic
from typing import Any

import structlog

from chaoscypher_core.app_config import get_settings


logger = structlog.get_logger(__name__)

# How often a pass that never ends is mentioned again: it must not go silent.
_SKIP_LOG_SECONDS = 3600


class _Turn:
    """Whose turn a pass is: the lock is held by the thread that runs it."""

    def __init__(self) -> None:
        """Start free, with no skip logged."""
        self.lock = threading.Lock()
        self.skip_logged_at: float | None = None


# By the pass's name, for the whole process: a worker started again in the same process
# meets the pass its forerunner left behind.
_turns: defaultdict[str, _Turn] = defaultdict(_Turn)


async def run_background_pass[T](
    adapter: Any,
    work: Callable[[Callable[[], bool]], T],
    *,
    name: str,
    timeout_seconds: float,
) -> T | None:
    """Run ``work`` in a thread, inside ``adapter.thread_session_scope()``; its result.

    One pass of a ``name`` runs at a time in the process. While one that was left behind
    still runs, a new one is skipped (None), with a line in the log at most once an hour.

    Past ``timeout_seconds`` one warning is logged and the pass is asked to stop, then
    waited for however long it takes: the caller's next pass never overlaps it, and the
    event loop is free meanwhile.

    A cancelled caller (the worker is stopping) waits at most
    ``timeouts.background_pass_shutdown``. The thread is a daemon, so one that hangs
    does not hold the process either.

    Args:
        adapter: The SqliteAdapter whose session the work uses.
        work: The blocking work. It is given a function that says whether it should
            stop, to ask between two units of work.
        name: The pass in the log lines and the thread's name.
        timeout_seconds: How long the pass may take before it is asked to stop.

    Raises:
        Exception: What ``work`` raised.
    """
    turn = _turns[name]
    if not turn.lock.acquire(blocking=False):
        now = monotonic()
        if turn.skip_logged_at is None or now - turn.skip_logged_at >= _SKIP_LOG_SECONDS:
            turn.skip_logged_at = now
            logger.warning("background_pass_skipped", pass_name=name, reason="still_running")
        return None
    turn.skip_logged_at = None

    loop = asyncio.get_running_loop()
    done: asyncio.Future[T] = loop.create_future()
    # read once here: a pass nobody waits for any more must not log "never retrieved"
    done.add_done_callback(lambda future: future.exception())
    stop = threading.Event()

    def run() -> None:
        """Do the work, give the turn back, hand the outcome to the event loop."""
        result: Any = None
        error: BaseException | None = None
        try:
            with adapter.thread_session_scope():
                result = work(stop.is_set)
        except BaseException as exc:  # handed to the loop, which raises it
            error = exc
        finally:
            turn.lock.release()
        with contextlib.suppress(RuntimeError):  # the event loop is closed: nobody waits
            if error is not None:
                loop.call_soon_threadsafe(done.set_exception, error)
            else:
                loop.call_soon_threadsafe(done.set_result, result)

    context = contextvars.copy_context()
    try:
        threading.Thread(target=context.run, args=(run,), name=name, daemon=True).start()
    except RuntimeError:  # no thread could be started: nobody else gives the turn back
        turn.lock.release()
        raise
    try:
        await asyncio.wait({done}, timeout=timeout_seconds)
        if not done.done():
            logger.warning(
                "background_pass_over_time", pass_name=name, timeout_seconds=timeout_seconds
            )
            stop.set()
            await asyncio.wait({done})
    except asyncio.CancelledError:
        stop.set()
        await asyncio.wait({done}, timeout=get_settings().timeouts.background_pass_shutdown)
        if not done.done():
            logger.warning("background_pass_left_running", pass_name=name)
        raise
    return done.result()
