# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""LLM token-spend tracking with per-source and per-day caps.

The :class:`LLMSpendTracker` backs the spend-cap contract:

- ``check_and_raise(source_id, settings, adapter, database_name)`` is called
  BEFORE every LLM call. If either the per-source or per-day cap is reached, it
  raises :class:`LLMSpendCapExceededError` (a permanent, non-retryable error)
  so the queue does NOT retry and the source is marked failed.
- ``record(source_id, tokens, adapter, database_name)`` is called AFTER each
  LLM call with the combined input + output token count.

**Per-source** totals are process-local (in-memory): a source's extraction
runs within one worker lifetime, so resetting on restart only loosens a
finer-grained guard. The **daily** total is persisted per-database in the
``llm_daily_spend`` table (keyed by UTC date) so a worker crash-loop cannot
re-arm a *set* daily budget on restart — the cap holds across restarts and the
window rolls automatically at UTC midnight (a new date reads a fresh row).
Persistence is per-database; with one active database (the common case) that is
equivalent to a worker-wide daily budget, and it works anywhere a storage
adapter is available (worker, Cortex, CLI, MCP) without depending on the queue.

Both caps are opt-in (settings default ``None``). With a daily cap set, a total
that cannot be read stops the call (:class:`LLMSpendCheckError`, which the queue
retries): an unread total is not a free day. A write that fails never breaks the
call it belongs to; its tokens are kept in memory, count towards the cap, and are
written with the next call. Only a process that ends before that loses them.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Lock
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import LLMSpendCapExceededError, LLMSpendCheckError
from chaoscypher_core.utils.retry import retry_on_db_lock_sync


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings
    from chaoscypher_core.settings import EngineSettings


logger = structlog.get_logger(__name__)


def _utc_today() -> str:
    """Return today's UTC date as an ISO ``YYYY-MM-DD`` string (the daily key)."""
    return datetime.now(UTC).date().isoformat()


def _why(error: Exception) -> str:
    """The error in one line; a database error without its SQL statement."""
    cause = getattr(error, "orig", None) or error
    return str(cause) or type(cause).__name__


@contextmanager
def _spend_adapter(database_name: str) -> Iterator[Any | None]:
    """A short-lived adapter for one check or record.

    None when the database cannot be opened: the tracker then refuses a call that
    has a daily cap, and keeps a finished call's tokens in memory. A failing close is
    only logged, so it never replaces the cap error on its way out.
    """
    from chaoscypher_core.database.adapter_factory import get_sqlite_adapter

    adapter = None
    failures = get_llm_spend_tracker().failures
    try:
        adapter = get_sqlite_adapter(database_name)
    except Exception as exc:
        failures.log("spend_adapter_open_failed", database_name, exc)
    else:
        failures.over("spend_adapter_open_failed", database_name)
    try:
        yield adapter
    finally:
        if adapter is not None:
            try:
                adapter.disconnect()
            except Exception:
                logger.warning("spend_adapter_disconnect_failed", exc_info=True)


class _FailureLog:
    """Logs a failure that repeats with one traceback, then in a line each time."""

    def __init__(self) -> None:
        """Start with nothing failing."""
        self._failing: set[tuple[str, str]] = set()
        self._lock = Lock()

    def log(self, event: str, database_name: str, error: Exception, *, tokens: int = 0) -> None:
        """Log ``error``; with its traceback when ``event`` was not failing already."""
        key = (event, database_name)
        with self._lock:
            first = key not in self._failing
            self._failing.add(key)
        logger.warning(
            event,
            database_name=database_name,
            error_type=type(error).__name__,
            error_message=_why(error),
            exc_info=error if first else None,
            token_count=tokens,
        )

    def over(self, event: str, database_name: str) -> None:
        """``event`` worked again: its next failure is logged in full."""
        with self._lock:
            self._failing.discard((event, database_name))


class LLMSpendTracker:
    """Tracks LLM token consumption for the per-source and per-day caps.

    Per-source totals live in ``_source_tokens`` (in-memory, process-local).
    The daily total is read/written through the storage adapter
    (``llm_daily_spend``), so it is authoritative and survives worker restarts.
    ``_unwritten`` holds what is not written yet, by database and UTC date.
    ``_books`` is held while an amount moves from there to the database and while
    the two are added up, so no check misses it or counts it twice. A check can
    wait on it as long as another thread's write waits for a locked database.

    The lock serialises reads and writes of the in-memory per-source map, so
    the map itself stays consistent under concurrent handlers. It does NOT
    make check + record one critical section: two handlers can both observe
    headroom and both record, overshooting a cap by up to one call each —
    acceptable for a best-effort backstop.
    """

    def __init__(self) -> None:
        """Initialize the tracker with nothing counted."""
        self._source_tokens: dict[str, int] = {}
        self._unwritten: dict[tuple[str, str], int] = {}
        self._lock = Lock()
        self._books = Lock()
        self.failures = _FailureLog()

    # ------------------------------------------------------------------
    # Read helpers (used by tests / observability)
    # ------------------------------------------------------------------
    def tokens_for_source(self, source_id: str) -> int:
        """Return tokens consumed by a given source in the lifetime of the worker."""
        with self._lock:
            return self._source_tokens.get(source_id, 0)

    def tokens_today(self, *, adapter: Any, database_name: str) -> int:
        """Return tokens consumed in the current UTC-day window; 0 when it cannot be read."""
        try:
            return self._daily_spent(adapter, database_name)
        except Exception:
            logger.warning(
                "llm_spend_daily_read_failed", database_name=database_name, exc_info=True
            )
            return 0

    def reset_source(self, source_id: str) -> None:
        """Forget the running count for a source (called on force re-extract)."""
        with self._lock:
            self._source_tokens.pop(source_id, None)

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _daily_spent(self, adapter: Any, database_name: str) -> int:
        """Today's total: the persisted one plus what could not be written yet.

        A passing lock is waited out; any other failure is raised.
        """
        with self._books:
            self._write_kept(adapter, database_name)
            today = _utc_today()
            persisted = retry_on_db_lock_sync(
                adapter.get_daily_token_spend,
                database_name=database_name,
                spend_date=today,
                max_retries=3,
                operation_name="llm_daily_spend_read",
            )
            with self._lock:
                return int(persisted) + self._unwritten.get((database_name, today), 0)

    def _write_kept(self, adapter: Any, database_name: str) -> None:
        """Write this database's kept amounts; what fails stays kept (hold ``_books``)."""
        with self._lock:
            due = {key: n for key, n in self._unwritten.items() if key[0] == database_name}
        for key, tokens in due.items():
            try:
                adapter.add_daily_token_spend(
                    database_name=database_name, spend_date=key[1], tokens=tokens
                )
            except Exception as exc:
                self.failures.log("llm_spend_daily_write_failed", database_name, exc, tokens=tokens)
                return
            self.failures.over("llm_spend_daily_write_failed", database_name)
            with self._lock:
                self._unwritten[key] -= tokens  # another call may have added to it meanwhile
                if not self._unwritten[key]:
                    del self._unwritten[key]

    # ------------------------------------------------------------------
    # Cap enforcement
    # ------------------------------------------------------------------
    def check_and_raise(
        self,
        source_id: str | None,
        settings: Settings | EngineSettings,
        *,
        adapter: Any,
        database_name: str,
    ) -> None:
        """Raise :class:`LLMSpendCapExceededError` when either cap is reached.

        Called BEFORE every LLM call. The per-source check is skipped when
        ``source_id`` is None (interactive flows not tied to a single source) —
        only the daily cap applies in that case.

        Args:
            source_id: Source identifier or None for non-source-scoped calls.
            settings: Application settings (reads ``llm.max_tokens_per_source``
                and ``llm.max_tokens_per_day``).
            adapter: Storage adapter exposing ``get_daily_token_spend``; None
                when the database could not be opened.
            database_name: Active database whose daily budget applies.

        Raises:
            LLMSpendCapExceededError: Either cap reached. Permanent (no retry).
            LLMSpendCheckError: A daily cap is set and today's total cannot be
                read. Transient.
        """
        per_source = settings.llm.max_tokens_per_source
        per_day = settings.llm.max_tokens_per_day

        if per_source is None and per_day is None:
            return

        if per_source is not None and source_id is not None:
            with self._lock:
                consumed = self._source_tokens.get(source_id, 0)
            if consumed >= per_source:
                logger.warning(
                    "llm_spend_cap_exceeded",
                    scope="source",
                    source_id=source_id,
                    consumed_tokens=consumed,
                    cap_tokens=per_source,
                )
                raise LLMSpendCapExceededError(
                    scope="source",
                    cap_tokens=per_source,
                    consumed_tokens=consumed,
                    source_id=source_id,
                )

        if per_day is not None:
            if adapter is None:
                raise LLMSpendCheckError("the database could not be opened")
            try:
                daily = self._daily_spent(adapter, database_name)
            except Exception as exc:
                logger.warning(
                    "llm_spend_daily_read_failed", database_name=database_name, exc_info=True
                )
                raise LLMSpendCheckError(_why(exc)) from exc
            if daily >= per_day:
                logger.warning(
                    "llm_spend_cap_exceeded",
                    scope="day",
                    consumed_tokens=daily,
                    cap_tokens=per_day,
                )
                raise LLMSpendCapExceededError(
                    scope="day",
                    cap_tokens=per_day,
                    consumed_tokens=daily,
                    source_id=source_id,
                )

    def record(
        self,
        source_id: str | None,
        tokens: int,
        *,
        adapter: Any,
        database_name: str,
    ) -> None:
        """Add ``tokens`` to the per-source (in-memory) and daily (persisted) totals.

        Called AFTER every LLM call with ``input_tokens + output_tokens``. No-op
        when ``tokens <= 0`` (providers occasionally return None / 0 on
        streaming failures). A storage failure never fails the just-completed LLM
        operation: the tokens stay in memory, counted, until a write succeeds.
        ``adapter`` is None when the database could not be opened.
        """
        if tokens <= 0:
            return
        key = (database_name, _utc_today())
        with self._lock:
            if source_id is not None:
                self._source_tokens[source_id] = self._source_tokens.get(source_id, 0) + tokens
            self._unwritten[key] = self._unwritten.get(key, 0) + tokens
        if adapter is not None:
            with self._books:
                self._write_kept(adapter, database_name)


# Process-wide singleton — workers see one tracker per process. Callers run
# this from worker threads (asyncio.to_thread), so init is lock-guarded to
# stop a first-use race from creating two trackers and dropping one side's
# per-source counts.
_TRACKER: LLMSpendTracker | None = None
_TRACKER_INIT_LOCK = Lock()


def get_llm_spend_tracker() -> LLMSpendTracker:
    """Return the process-wide :class:`LLMSpendTracker` singleton."""
    global _TRACKER
    if _TRACKER is None:
        with _TRACKER_INIT_LOCK:
            if _TRACKER is None:
                _TRACKER = LLMSpendTracker()
    return _TRACKER


def check_daily_spend(settings: Settings, database_name: str) -> None:
    """``check_and_raise`` for a call tied to no source, on an adapter of its own.

    For the worker's chat calls; ``database_name`` is the one the call is made
    for. Blocking SQLite: run it in a thread.
    """
    if settings.llm.max_tokens_per_day is None:
        return
    with _spend_adapter(database_name) as adapter:
        get_llm_spend_tracker().check_and_raise(
            None, settings, adapter=adapter, database_name=database_name
        )


def record_daily_spend(database_name: str, tokens: int) -> None:
    """``record`` for a call tied to no source, on an adapter of its own (blocking)."""
    if tokens <= 0:
        return
    with _spend_adapter(database_name) as adapter:
        get_llm_spend_tracker().record(None, tokens, adapter=adapter, database_name=database_name)


def _reset_tracker_for_tests() -> None:
    """Clear the singleton between tests. Test-only — never call in production."""
    global _TRACKER
    _TRACKER = None


__all__ = [
    "LLMSpendTracker",
    "_reset_tracker_for_tests",
    "check_daily_spend",
    "get_llm_spend_tracker",
    "record_daily_spend",
]
