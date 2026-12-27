# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``cancelled_by_signal``: SIGTERM or Ctrl-C cancels the block once, and its cleanup runs whole.

The signals are sent to this process; the block's handlers take them (on the main thread's
loop, where pytest runs the test), so the test runner itself is never stopped.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
from collections.abc import Iterator

import pytest

from chaoscypher_cli.utils.signals import STOP_SIGNALS, cancelled_by_signal


@pytest.fixture(autouse=True)
def _signal_dispositions_restored() -> Iterator[None]:
    """A stopped block leaves the stop signals ignored for the exit; give pytest its own back."""
    before = {signum: signal.getsignal(signum) for signum in STOP_SIGNALS}
    yield
    for signum, handler in before.items():
        signal.signal(signum, handler)


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
async def test_a_signal_cancels_the_block_and_the_block_ends_quietly(signum: int) -> None:
    async with cancelled_by_signal() as stop:
        os.kill(os.getpid(), signum)
        await asyncio.sleep(5)
        pytest.fail("the signal did not cancel the block")
    assert stop.signal == signum
    assert stop.exit_code == 128 + signum
    task = asyncio.current_task()
    assert task is not None and task.cancelling() == 0


async def test_a_second_sigterm_during_cleanup_does_not_cut_it_short() -> None:
    released: list[bool] = []
    async with cancelled_by_signal() as stop:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(5)
        finally:
            os.kill(os.getpid(), signal.SIGTERM)  # the impatient second press
            await asyncio.sleep(0.2)  # the linker giving its claims back
            released.append(True)
    assert released == [True]
    assert stop.signal == signal.SIGTERM
    task = asyncio.current_task()
    assert task is not None and task.cancelling() == 0


async def test_a_block_with_no_signal_reports_none() -> None:
    async with cancelled_by_signal() as stop:
        await asyncio.sleep(0)
    assert stop.signal is None
    assert stop.exit_code is None


async def test_after_a_stop_the_signals_stay_ignored_until_the_exit() -> None:
    async with cancelled_by_signal() as stop:
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(5)
    assert stop.signal == signal.SIGTERM
    for signum in STOP_SIGNALS:
        assert signal.getsignal(signum) is signal.SIG_IGN
    os.kill(os.getpid(), signal.SIGTERM)  # a further SIGTERM before the exit: no effect
    await asyncio.sleep(0.05)


async def test_with_no_stop_the_defaults_come_back() -> None:
    async with cancelled_by_signal() as stop:
        await asyncio.sleep(0)
    assert stop.signal is None
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


_STOPPED_THEN_SIGNALLED_AGAIN = textwrap.dedent(
    """
    import asyncio, os, signal, sys, time

    from chaoscypher_cli.utils.signals import Termination, cancelled_by_signal

    async def main(stopped: Termination) -> None:
        async with cancelled_by_signal() as stop:
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(5)
        stopped.signal = stop.signal
        os.kill(os.getpid(), signal.SIGTERM)  # lands after the block, before the exit

    stopped = Termination()
    asyncio.run(main(stopped))
    os.kill(os.getpid(), signal.SIGTERM)  # and after the loop has closed
    time.sleep(0.2)
    sys.exit(stopped.exit_code)
    """
)


def test_a_signal_after_the_block_does_not_kill_the_process_before_it_exits() -> None:
    """Issue #953: the second SIGTERM used to hit the restored default and end it with -15."""
    child = subprocess.run(  # noqa: S603 - this interpreter running the fixed script above
        [sys.executable, "-c", _STOPPED_THEN_SIGNALLED_AGAIN],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert child.returncode == 128 + signal.SIGTERM, child.stderr
