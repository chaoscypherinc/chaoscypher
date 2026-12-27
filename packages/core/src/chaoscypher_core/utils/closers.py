# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Close several things on shutdown, each whatever the others did."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

logger = structlog.get_logger(__name__)


async def run_closers(closers: Iterable[Callable[[], Awaitable[Any]]]) -> None:
    """Await each closer in order; one that raises is logged and the next still runs.

    A cancellation is no failure of a closer: it ends the shutdown and is passed on.
    """
    for close in closers:
        try:
            await close()
        except Exception as error:
            logger.warning(
                "closer_failed",
                closer=getattr(close, "__qualname__", type(close).__name__),
                error_type=type(error).__name__,
                error_message=str(error),
            )


__all__ = ["run_closers"]
