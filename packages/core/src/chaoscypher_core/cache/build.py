# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The model build a wrapper keys on, resolved lazily and read again after a while.

Wrapping a provider must not touch the network, so a build that needs the
server (an Ollama digest) is resolved on the first call through it. It is
kept for :attr:`LazyModelBuild.REFRESH_SECONDS` only: a wrapper lives as long
as its process, and an ``ollama pull`` under it changes the weights, so a
build kept for good would serve the old weights' answers as the new ones'.
A resolver that returns None (the server could not say) leaves the wrapper
without a build, and a wrapper without a build bypasses: keying on a name
alone, or on the last build seen, could serve a stale answer. Resolution is
retried on the next calls, :attr:`LazyModelBuild.MAX_ATTEMPTS` times in a
row, then again after the same while.

Between two reads the weights can change unseen. A served answer is then at
most that old, but a stored one would stay under the wrong build for good, so
an answer is stored only when a read begun after it arrived still names the
build it was asked under (:meth:`LazyModelBuild.confirm`).

A replay pins the builds it serves (:func:`pinned_builds`, the build each
model was recorded under, from a reference pack's manifest): a pinned build
wins over any resolver, so a replay keys exactly as the record run did and
never asks a server for a digest. It pins the batch size of those answers too
(:func:`pinned_num_batches`): a pack made before the size was keyed records none.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType

import structlog


logger = structlog.get_logger(__name__)

BuildResolver = Callable[[], Awaitable[str | None]]
"""An async callable answering the model build id, or None when it cannot be known."""


class LazyModelBuild:
    """A model build id given up front, or resolved on first use and read again after a while."""

    MAX_ATTEMPTS = 3
    """How many calls in a row may fail to resolve a build before the wrapper bypasses for a while."""

    REFRESH_SECONDS = 60.0
    """How long a resolved build, or a run of failures, stands before the server is asked again."""

    def __init__(
        self,
        static: str | None = None,
        resolve: BuildResolver | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Hold ``static`` when known, else resolve with ``resolve`` on the first :meth:`get`."""
        self._value = static
        self._resolve = resolve
        self._clock = clock
        self._attempts = 0
        self._asked_at: float | None = None
        self._read_began: float | None = None
        self._lock = asyncio.Lock()

    def _stands(self) -> bool:
        """Whether the last answer (a build, or that the server cannot say) is still used."""
        if self._resolve is None:
            return True
        if self._asked_at is None or self._clock() - self._asked_at >= self.REFRESH_SECONDS:
            return False
        return self._value is not None or self._attempts >= self.MAX_ATTEMPTS

    async def get(self) -> str | None:
        """The build id, or None when it is unknown (the caller bypasses)."""
        if self._stands():
            return self._value
        async with self._lock:
            if not self._stands() and self._resolve is not None:
                if self._attempts >= self.MAX_ATTEMPTS:  # a new run of attempts
                    self._attempts = 0
                self._attempts += 1  # counted first: a resolver that raises is an attempt too
                self._value = None
                try:
                    await self._read(self._resolve)
                finally:
                    self._asked_at = self._clock()
            return self._value

    async def _read(self, resolve: BuildResolver) -> str | None:
        """Ask the server now; a build it names becomes the current one (under the lock)."""
        began = self._clock()
        build = await resolve()
        if build is not None:
            self._value, self._attempts = build, 0
            self._asked_at, self._read_began = self._clock(), began
        return build

    async def confirm(self, build: str) -> bool:
        """Whether an answer that just arrived may be stored under ``build``.

        Asks the server again (a few milliseconds beside the call that was just
        paid for); answers that arrive while another's read waits its turn share
        that read. False when the build changed or the server cannot say.
        """
        if self._resolve is None:
            return build == self._value
        arrived = self._clock()
        async with self._lock:
            if self._read_began is not None and self._read_began > arrived:
                return build == self._value
            try:
                return await self._read(self._resolve) == build
            except Exception:  # the answer is good; it is just not stored
                logger.warning("model_build_confirm_failed", exc_info=True)
                return False


ModelRef = tuple[str, str]
"""``(provider type, model name)``: what a pinned build is looked up by."""

_PINNED: ContextVar[Mapping[ModelRef, str]] = ContextVar(
    "llm_cache_pinned_builds", default=MappingProxyType({})
)


def pinned_build(provider: str, model: str) -> str | None:
    """The build the innermost :func:`pinned_builds` block pins for ``provider``/``model``, or None."""
    return _PINNED.get().get((provider, model))


@contextmanager
def pinned_builds(builds: Mapping[ModelRef, str]) -> Iterator[None]:
    """Key every call to the given models on the given builds inside the block (a replay).

    ``builds`` maps ``(provider type, model name)`` to a build id
    (:func:`~chaoscypher_core.cache.keys.model_build_id`). A ContextVar, so
    the event loop's tasks and ``asyncio.to_thread`` workers started inside
    the block see the pins, and an outer block's pins return on exit.
    """
    token = _PINNED.set(MappingProxyType({**_PINNED.get(), **builds}))
    try:
        yield
    finally:
        _PINNED.reset(token)


_PINNED_NUM_BATCHES: ContextVar[Mapping[ModelRef, int | None]] = ContextVar(
    "llm_cache_pinned_num_batches", default=MappingProxyType({})
)


def pinned_num_batch(provider: str, model: str, *, configured: int | None) -> int | None:
    """The batch size a replay keys ``provider``/``model`` on: the pinned one, else ``configured``.

    None is a pinned value too: those answers were recorded without a size in their key.
    """
    return _PINNED_NUM_BATCHES.get().get((provider, model), configured)


@contextmanager
def pinned_num_batches(sizes: Mapping[ModelRef, int | None]) -> Iterator[None]:
    """Key a replay's calls to the given models on the given batch sizes inside the block.

    Read under ``require_hit`` only: outside a replay, an answer from an unknown batch
    size is never served, and a new one is never stored as if its size were unknown.
    """
    token = _PINNED_NUM_BATCHES.set(MappingProxyType({**_PINNED_NUM_BATCHES.get(), **sizes}))
    try:
        yield
    finally:
        _PINNED_NUM_BATCHES.reset(token)


__all__ = [
    "BuildResolver",
    "LazyModelBuild",
    "ModelRef",
    "pinned_build",
    "pinned_builds",
    "pinned_num_batch",
    "pinned_num_batches",
]
