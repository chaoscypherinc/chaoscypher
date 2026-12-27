# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Runs each queued task on the database it was queued for.

The worker's handlers are built on ONE database's file: the current one. A
task queued before the user switched databases belongs to another file, where
its rows are; run with the worker's handlers it finds nothing, or writes into
the wrong database.

:class:`TaskDatabases` is the dispatcher's binder
(``chaoscypher_core.queue.service.register_task_binder``). For a task of the
worker's own database it gives the worker's handlers; for another one it
builds the same handlers on that database's file, once, and keeps them until
the next settings reload. No handler has to know: an operation registered in
``setup/`` is covered.
"""

import asyncio
import contextlib
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

import structlog

from chaoscypher_core.utils.logging.app_config import get_logger


if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator, Mapping

    from chaoscypher_core.adapters.sqlite import SqliteAdapter
    from chaoscypher_core.services.workflows.triggers.engine.executor import TriggerExecutor
    from chaoscypher_neuron.types import WorkerContext


logger = get_logger(__name__)

__all__ = ["TaskDatabases", "install_task_databases"]


class _BoundHandlers:
    """The handlers built on one database's file, and what they hold open."""

    def __init__(
        self,
        database_name: str,
        adapter: SqliteAdapter,
        handlers: Mapping[str, Mapping[str, Any]],
        dispatcher: TriggerExecutor | None = None,
    ) -> None:
        """Hold one database's handlers; ``dispatcher`` only when this set owns it."""
        self.database_name = database_name
        self.adapter = adapter
        self.handlers = {queue: dict(by_op) for queue, by_op in handlers.items()}
        self.dispatcher = dispatcher
        self.running = 0
        self.retired = False
        # Set when the database itself is fine: its waiting trigger events still count.
        self.finish_events = False


class TaskDatabases:
    """The worker's handlers, and the sets built for other databases' tasks."""

    def __init__(self, ctx: WorkerContext) -> None:
        """Bind to the worker's (mutable) context."""
        self._ctx = ctx
        self._own: _BoundHandlers | None = None
        self._others: dict[str, _BoundHandlers] = {}
        self._build_lock = asyncio.Lock()
        # Dropped sets that still work off their trigger events.
        self._finishing: set[asyncio.Task[None]] = set()

    async def refresh(self) -> None:
        """Take over the handlers just registered from the context.

        Call after every (re-)registration: at boot and after a settings
        reload. The sets for other databases were built with the previous
        settings, so they are dropped; one with a running task goes when the
        task ends.
        """
        from chaoscypher_core.queue import queue_client

        # One step, no await: a task sees the old name, file and handlers or the new ones.
        self._own = _BoundHandlers(
            self._ctx["current_database"], self._ctx["storage_adapter"], queue_client.handlers
        )
        await self._drop_others(finish_events=True)

    async def finish(self) -> None:
        """Drop the sets built for other databases once their trigger events are handled."""
        await self._drop_others(finish_events=True)
        await asyncio.gather(*self._finishing, return_exceptions=True)

    async def close(self) -> None:
        """Drop the sets built for other databases (worker shutdown)."""
        await self._drop_others(finish_events=False)
        for task in self._finishing:
            task.cancel()
        await asyncio.gather(*self._finishing, return_exceptions=True)

    @asynccontextmanager
    async def bind(
        self,
        queue: str,
        operation: str,
        data: dict[str, Any],
        metadata: dict[str, Any],
    ) -> AsyncIterator[Any]:
        """Enter the task's database with a session of its own; give the handler for it.

        Args:
            queue: The task's queue.
            operation: The task's operation.
            data: The task's data.
            metadata: The task's metadata.

        Yields:
            The handler built on the task's database. Events emitted inside are
            written to that database.

        Raises:
            ValidationError: The task's database name is unusable, or its set
                has no such operation (the worker's own handler would run it
                on another database).
            NotFoundError: The database was deleted meanwhile.
            DatabaseNotReadyError: The database waits for an upgrade, or a
                backup was put back over it.
        """
        from chaoscypher_core.exceptions import ValidationError
        from chaoscypher_core.services.events import event_bus

        bound = await self._handlers_for(data, metadata)
        handler = bound.handlers.get(queue, {}).get(operation)
        if handler is None:
            msg = f"No {operation!r} handler for the database {bound.database_name!r}"
            raise ValidationError(msg, field="operation")
        bound.running += 1
        try:
            with event_bus.writing_to(bound.adapter):
                async with bound.adapter.session_scope():
                    yield handler
        finally:
            bound.running -= 1
            if bound.retired and not bound.running:
                await self._dispose(bound)

    async def _handlers_for(self, data: dict[str, Any], metadata: dict[str, Any]) -> _BoundHandlers:
        """The handler set for the task's database, built when it is not there yet."""
        from chaoscypher_core.adapters.sqlite.engine import get_engine
        from chaoscypher_core.database.engine import get_db_path, init_database
        from chaoscypher_core.database.migrations.gate import serving_state
        from chaoscypher_core.exceptions import DatabaseNotReadyError, NotFoundError
        from chaoscypher_core.queue.task_database import task_database_name

        own = self._own
        if own is None:  # pragma: no cover - refresh() runs before the worker polls
            msg = "TaskDatabases.refresh() has not run"
            raise RuntimeError(msg)
        name = task_database_name(data, metadata)
        if name is None or name == own.database_name:
            return own

        paths = self._ctx["settings"].paths
        path = get_db_path(
            name,
            data_dir=paths.data_dir,
            databases_subdir=paths.databases_subdir,
            app_db_filename=paths.app_db_filename,
        )
        async with self._build_lock:
            if not path.exists():
                # Opening it would create an empty database of that name.
                stale = self._others.pop(name, None)
                if stale is not None:
                    await self._retire(stale)
                raise NotFoundError("Database", name)
            bound = self._others.get(name)
            if bound is not None and _engine_of(bound.adapter) is not get_engine(path):
                # The file was replaced (deleted and made again, or restored).
                del self._others[name]
                await self._retire(bound)
                bound = None
            if bound is None:
                # As the worker does for its own database at boot; the upgrade may
                # stop at a step that needs the user's OK.
                await asyncio.to_thread(
                    init_database,
                    name,
                    data_dir=paths.data_dir,
                    databases_subdir=paths.databases_subdir,
                    app_db_filename=paths.app_db_filename,
                )
            # Asked for a kept set too: another process may have put a backup back.
            state = await asyncio.to_thread(serving_state, path)
            if not state.ready:
                if bound is not None:
                    del self._others[name]
                    await self._retire(bound)
                raise DatabaseNotReadyError(name, state.message)
            if bound is None:
                bound = await self._build(name)
                self._others[name] = bound
            return bound

    async def _build(self, database_name: str) -> _BoundHandlers:
        """Build the worker's handlers on another database's file."""
        from chaoscypher_core.adapters.llm.provider import LLMProvider
        from chaoscypher_core.llm_queue.queue_service import LLMQueueService
        from chaoscypher_core.queue import queue_client
        from chaoscypher_core.queue.task_database import settings_for_database
        from chaoscypher_core.services.events import event_bus

        from .setup.llm_handlers import register_llm_handlers
        from .setup.ops_handlers import setup_operations_handlers
        from .setup.shared import build_database_resources

        settings = settings_for_database(self._ctx["settings"], database_name)
        engine_settings = self._ctx["engine_settings"].model_copy(
            update={"current_database": database_name}
        )
        ctx = cast("WorkerContext", dict(self._ctx))
        ctx.pop("trigger_dispatcher", None)
        ctx.pop("trigger_dispatchers", None)
        ctx["settings"] = settings
        ctx["engine_settings"] = engine_settings
        build_database_resources(ctx, settings)
        provider = LLMProvider(
            settings=engine_settings,
            managers={
                "graph": ctx["graph_repository"],
                "search": ctx["search_repository"],
                "config": ctx["config_manager"],
            },
        )
        ctx["llm_provider"] = provider
        ctx["llm_service"] = LLMQueueService(
            provider=provider, settings=settings, database_name=database_name
        )
        try:
            # The set's trigger loop starts in here. It keeps this event target,
            # and must not keep the log fields of the task that came first.
            with (
                _no_log_fields(),
                event_bus.writing_to(ctx["storage_adapter"]),
                queue_client.collect_handlers() as handlers,
            ):
                register_llm_handlers(ctx)
                await setup_operations_handlers(ctx)
        except BaseException:
            await self._stop(ctx["storage_adapter"], ctx.get("trigger_dispatcher"))
            raise
        logger.info(
            "task_database_handlers_built",
            task_database=database_name,
            worker_database=self._ctx["current_database"],
        )
        return _BoundHandlers(
            database_name, ctx["storage_adapter"], handlers, ctx["trigger_dispatcher"]
        )

    async def _drop_others(self, *, finish_events: bool) -> None:
        """Retire every set built for another database."""
        async with self._build_lock:
            others, self._others = self._others, {}
            for bound in others.values():
                bound.finish_events = finish_events
                await self._retire(bound)

    async def _retire(self, bound: _BoundHandlers) -> None:
        """Dispose of a set now, or when its last running task ends."""
        bound.retired = True
        if not bound.running:
            await self._dispose(bound)

    async def _dispose(self, bound: _BoundHandlers) -> None:
        """Stop the set's trigger loop and close its session."""
        if bound.finish_events and bound.dispatcher is not None:
            # Beside the caller: neither a reload nor a task waits for the events.
            task = asyncio.create_task(
                self._finish(bound.adapter, bound.dispatcher), eager_start=True
            )
            self._finishing.add(task)
            task.add_done_callback(self._finishing.discard)
            return
        await self._stop(bound.adapter, bound.dispatcher)

    async def _finish(self, adapter: SqliteAdapter, dispatcher: TriggerExecutor) -> None:
        """Let a trigger loop handle the events that wait, then stop it."""
        try:
            await dispatcher.finish()
        finally:
            await self._stop(adapter, dispatcher)

    @staticmethod
    async def _stop(adapter: SqliteAdapter, dispatcher: TriggerExecutor | None) -> None:
        """Stop a trigger loop and close an adapter's session."""
        if dispatcher is not None:
            with contextlib.suppress(Exception):
                await dispatcher.stop()
        adapter.disconnect()


@contextlib.contextmanager
def _no_log_fields() -> Iterator[None]:
    """Run without the current task's log fields; a loop started inside has none of them."""
    fields = structlog.contextvars.get_contextvars()
    structlog.contextvars.clear_contextvars()
    try:
        yield
    finally:
        structlog.contextvars.bind_contextvars(**fields)


def _engine_of(adapter: SqliteAdapter) -> Any:
    """The engine the adapter was opened with; None once it is closed."""
    session = adapter.session
    return None if session is None else session.bind


async def install_task_databases(ctx: WorkerContext) -> None:
    """Route tasks to their own database; call after the handlers are (re-)registered.

    Args:
        ctx: The worker's context, with the handlers' resources set.
    """
    from chaoscypher_core.queue.service import register_task_binder

    databases = ctx.get("task_databases")
    if databases is None:
        databases = TaskDatabases(ctx)
        ctx["task_databases"] = databases
    await databases.refresh()
    register_task_binder(databases)
