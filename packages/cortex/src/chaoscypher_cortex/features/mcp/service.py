# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""MCP service wiring for Cortex.

Creates an MCP Server using the shared Core ``create_mcp_server()`` factory.
The tool set follows ``settings.mcp.mode``: read mode serves the read tools
only; write mode adds extraction orchestration and document processing.
Manages the Streamable HTTP session manager lifecycle for the mounted ASGI
transport.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from functools import partial
from typing import TYPE_CHECKING, Any

import structlog
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import CallToolRequest
from starlette.responses import JSONResponse

from chaoscypher_core.utils.closers import run_closers


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings
    from chaoscypher_core.bootstrap import Engine
    from chaoscypher_core.mcp.memory_link import MemoryLinker
    from chaoscypher_core.mcp.processor import DocumentProcessor

logger = structlog.get_logger(__name__)

_STILL_HELD_AFTER = 300.0
"""Seconds a switched-away engine may be held before a log line says what holds it."""

type _Handler = Callable[[Any], Awaitable[Any]]


def _close_unused_engine(making: asyncio.Task[Engine]) -> None:
    """Close the engine of a build nobody waits for any more."""
    if not making.cancelled() and making.exception() is None:
        making.result().close()


def _log_dropped_call(tool: str, call: asyncio.Task[Any]) -> None:
    """Take the outcome of a call whose client is gone; nobody else reads it."""
    if not call.cancelled() and (error := call.exception()) is not None:
        logger.warning(
            "mcp_dropped_call_failed",
            tool_name=tool,
            error_type=type(error).__name__,
            error_message=str(error),
        )


class _DatabaseServer:
    """The MCP server of one database: its engine, memory links, uploads and sessions.

    The session manager's task group must be left by the task that entered it, and
    a database switch is noticed in whichever request comes next, so a task of this
    server's own holds it from :meth:`open` to :meth:`close`.
    """

    @classmethod
    async def build(cls, settings: Settings) -> _DatabaseServer:
        """Build the server for ``settings.current_database`` (no session runs yet).

        The engine opens files and reads tables, so it is made in a thread while
        Cortex answers other requests; everything that belongs to the event loop
        is made on it.
        """
        from chaoscypher_core.app_config.engine_factory import build_engine_settings
        from chaoscypher_core.bootstrap import Engine

        # Its modules are imported here, before the thread starts: a first import
        # inside a worker thread can deadlock with one on the event loop.
        from chaoscypher_core.mcp.server import create_mcp_server  # noqa: F401

        engine_settings = build_engine_settings(settings)
        making = asyncio.create_task(
            asyncio.to_thread(
                # Same as CLI, provides all repos and services
                Engine,
                data_dir=settings.data_dir / "databases" / settings.current_database,
                settings=engine_settings,
                initialize_db=False,  # Cortex initializes a database at startup or on the switch
            )
        )
        try:
            engine = await asyncio.shield(making)
        except asyncio.CancelledError:
            making.add_done_callback(_close_unused_engine)  # the thread cannot be stopped
            raise
        return cls(engine)

    def __init__(self, engine: Engine) -> None:
        """Wire the server of ``engine``, which this object closes from now on."""
        from chaoscypher_core.mcp.memory_link import MemoryLinker
        from chaoscypher_core.mcp.server import create_mcp_server

        self._engine: Engine = engine
        self.database: str = engine.database_name
        self.mode: str = engine.settings.mcp.mode
        self._tool_calls: dict[asyncio.Task[Any], tuple[str, float]] = {}  # tool, begun at
        try:
            # Full tool set (same as CLI). This object owns the server's memory links
            # (remember's, the start-up sweep): close() ends them, so each gives its
            # claim back while the engine is still open.
            self._linker: MemoryLinker = MemoryLinker(self._engine)
            self._processors: list[DocumentProcessor] = []
            self._closers: list[Callable[[], Awaitable[None]]] = []
            server = create_mcp_server(
                self._engine,
                linker=self._linker,
                processors=self._processors,
                closers=self._closers,
            )
            handlers = server.request_handlers
            handlers[CallToolRequest] = self._to_the_end(handlers[CallToolRequest])
            self._sessions = StreamableHTTPSessionManager(app=server, stateless=True)
        except BaseException:
            self._engine.close()
            raise
        self._calls = 0
        self._no_calls = asyncio.Event()
        self._no_calls.set()
        self._ready = asyncio.Event()
        self._ending = asyncio.Event()
        self._session_task: asyncio.Task[None] | None = None

    def _to_the_end(self, call_tool: _Handler) -> _Handler:
        """``call_tool``, run to its end also when its request is dropped.

        The session cancels a call whose client is gone, but not the work it
        already gave to a thread, which would then meet a closed engine after a
        switch. So each call is a task of this server's own that :meth:`drain`
        waits for.
        """

        async def _call(request: Any) -> Any:
            """Run one call as a task of this server's own."""
            tool = str(getattr(getattr(request, "params", None), "name", "unknown"))
            task = asyncio.ensure_future(call_tool(request))
            self._tool_calls[task] = (tool, time.monotonic())
            task.add_done_callback(lambda done: self._tool_calls.pop(done, None))
            try:
                await asyncio.wait({task})  # a cancel ends this wait, not the task
            except asyncio.CancelledError:
                task.add_done_callback(partial(_log_dropped_call, tool))
                raise
            return task.result()

        return _call

    def _log_still_held(self) -> None:
        """Say what keeps a switched-away database's engine open."""
        now = time.monotonic()
        logger.warning(
            "mcp_old_engine_still_held",
            database=self.database,
            tool_name=", ".join(
                f"{tool} ({now - begun:.0f} s)" for tool, begun in self._tool_calls.values()
            ),
            request_count=self._calls,
            stage="calls" if self._calls or self._tool_calls else "uploads or site imports",
        )

    async def _hold_sessions(self) -> None:
        """Enter the session manager, stay in it until :meth:`close`, and leave it."""
        async with self._sessions.run():
            self._ready.set()
            await self._ending.wait()

    async def open(self) -> None:
        """Start serving; raises what the session manager raised if it cannot start."""
        self._session_task = asyncio.create_task(self._hold_sessions())
        ready = asyncio.create_task(self._ready.wait())
        try:
            await asyncio.wait({self._session_task, ready}, return_when=asyncio.FIRST_COMPLETED)
            if not self._ready.is_set():
                await self._session_task
        except BaseException:
            await self.close()
            raise
        finally:
            ready.cancel()

    async def handle(self, scope: Any, receive: Any, send: Any) -> None:
        """Serve one request, counted so that :meth:`drain` waits for it."""
        self._calls += 1
        self._no_calls.clear()
        try:
            await self._sessions.handle_request(scope, receive, send)
        finally:
            self._calls -= 1
            if not self._calls:
                self._no_calls.set()

    async def drain(self) -> None:
        """Wait for the calls, queued uploads and site imports already begun here.

        Not for memory links: :meth:`close` stops those, and the sweep of this
        database's next server takes them up again. There is no time limit: a wait
        of some minutes is logged once, with what it waits for.
        """
        from chaoscypher_core.mcp.sites import wait_for_site_imports

        note = asyncio.get_running_loop().call_later(_STILL_HELD_AFTER, self._log_still_held)
        try:
            await self._no_calls.wait()
            while self._tool_calls:
                await asyncio.wait(list(self._tool_calls))
            for processor in self._processors:
                await processor.wait_idle()
            await wait_for_site_imports(self._engine)
        finally:
            note.cancel()

    async def close(self) -> None:
        """End what still runs, then close the engine (safe to call again)."""
        self._ending.set()
        if self._session_task is not None:
            # wait() neither raises nor passes a cancel on: a stop() that interrupts
            # this close calls it again and must find the task as it was.
            await asyncio.wait({self._session_task})
        calls = list(self._tool_calls)
        for call in calls:
            call.cancel()
        await asyncio.gather(*calls, return_exceptions=True)
        for processor in self._processors:
            processor.cancel()
        await run_closers([self._linker.close, *self._closers])
        self._engine.close()


class MCPServiceManager:
    """Serves MCP over Streamable HTTP for the database that is active now.

    Singleton. Uses the same server factory as the CLI, so all tools (including
    extraction orchestration) are available. Each request compares the active
    database with the one being served, whichever way it was changed (the database
    switch, a settings write): a request after a switch builds the new database's
    server and is answered by it. Calls, uploads and site imports begun before the
    switch finish on the database they began on, and only then is its engine closed;
    memory linking stops then, and its start-up sweep takes it up again when a client
    connects while that database is active. If the new
    database's server cannot be built the request is refused, never answered from
    the old one.
    """

    def __init__(self) -> None:
        """Initialize the manager (does not start serving)."""
        self._started = False
        self._serving: _DatabaseServer | None = None
        self._switching = asyncio.Lock()
        self._retiring: dict[asyncio.Task[None], _DatabaseServer] = {}

    async def start(self) -> None:
        """Serve the active database.

        A database that cannot be served now raises, and is tried again by the
        next request.
        """
        self._started = True
        await self._follow_database()

    async def _follow_database(self) -> _DatabaseServer:
        """Return the active database's server, building it when another is being served."""
        from chaoscypher_core.app_config import get_settings

        serving = self._serving
        if serving is not None and serving.database == get_settings().current_database:
            return serving
        async with self._switching:
            settings = get_settings()
            serving = self._serving
            if serving is not None and serving.database == settings.current_database:
                return serving
            if not self._started:
                msg = "MCP session manager not started"
                raise RuntimeError(msg)
            database_dir = settings.data_dir / "databases" / settings.current_database
            if not (database_dir / "app.db").is_file():  # an Engine would make an empty one
                msg = f"no database named {settings.current_database!r}"
                raise FileNotFoundError(msg)
            successor = await _DatabaseServer.build(settings)
            await successor.open()
            self._serving = successor
            if serving is not None:
                task = asyncio.create_task(self._retire(serving))
                self._retiring[task] = serving
                task.add_done_callback(lambda done: self._retiring.pop(done, None))
        logger.info(
            "mcp_session_manager_started",
            database=successor.database,
            previous_database=serving.database if serving is not None else None,
            mode=successor.mode,
        )
        return successor

    async def _retire(self, server: _DatabaseServer) -> None:
        """Close a switched-away database's server once its work is done."""
        await server.drain()
        await server.close()
        logger.info("mcp_database_server_retired", database=server.database)

    async def stop(self) -> None:
        """Stop serving and release every engine; work still running is ended."""
        self._started = False
        async with self._switching:
            retiring = dict(self._retiring)
            for task in retiring:
                task.cancel()
            await asyncio.gather(*retiring, return_exceptions=True)
            # Closed here: a task cancelled before its first step never ran at all.
            servers = list(retiring.values())
            if self._serving is not None:
                servers.append(self._serving)
            self._serving = None
            for server in servers:
                await server.close()
        logger.info("mcp_session_manager_stopped")

    async def handle_request(self, scope: Any, receive: Any, send: Any) -> None:
        """Answer an ASGI request from the active database's server.

        A request that cannot be served (Cortex is starting or stopping, or the active
        database does not open) is refused with a 503 that says so.

        Args:
            scope: ASGI scope dict.
            receive: ASGI receive callable.
            send: ASGI send callable.

        """
        if not self._started:
            logger.warning("mcp_request_while_not_running")
            await JSONResponse(
                {
                    "error": "MCP_NOT_RUNNING",
                    "message": (
                        "The MCP server is starting or stopping, so this call was not run. "
                        "Try again in a moment."
                    ),
                },
                status_code=503,
            )(scope, receive, send)
            return
        try:
            server = await self._follow_database()
        except Exception as error:
            logger.exception("mcp_database_unavailable", error_type=type(error).__name__)
            await JSONResponse(
                {
                    "error": "MCP_DATABASE_UNAVAILABLE",
                    "message": (
                        "MCP cannot open the active database, so this call was not run. "
                        "Switch to a database that opens, or check the server's log."
                    ),
                },
                status_code=503,
            )(scope, receive, send)
            return
        await server.handle(scope, receive, send)


import functools


@functools.cache
def get_mcp_manager() -> MCPServiceManager:
    """Return the singleton ``MCPServiceManager`` instance.

    Cached so the same object is shared across callers, but created on
    first access rather than at module load — which keeps
    ``import chaoscypher_cortex`` side-effect-light and lets tests use
    ``get_mcp_manager.cache_clear()`` to reset between runs.
    """
    return MCPServiceManager()
