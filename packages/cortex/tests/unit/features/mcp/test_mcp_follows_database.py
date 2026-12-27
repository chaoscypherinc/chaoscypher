# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The mounted MCP server serves the database that is active now, not the one Cortex started on.

Real engines over two real databases in a temporary data directory. Except in the
one test over HTTP, the MCP session manager's HTTP side is a stand-in: a request is
one call to :meth:`MCPServiceManager.handle_request` that says which engine served it.
"""

from __future__ import annotations

import asyncio
import gc
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import httpx
import pytest
import structlog
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import CallToolRequest

from chaoscypher_core.app_config import Settings
from chaoscypher_core.bootstrap import Engine
from chaoscypher_core.mcp.server import create_mcp_server
from chaoscypher_core.models import TemplateCreate
from chaoscypher_core.testing.waiting import WAIT_SECONDS, SlowSyncCall, until
from chaoscypher_cortex.features.mcp import service as mcp_service
from chaoscypher_cortex.features.mcp.service import MCPServiceManager


pytestmark = pytest.mark.asyncio


class _SessionManager:
    """``StreamableHTTPSessionManager``'s lifecycle (its task group included) without HTTP."""

    def __init__(self, app: Any, stateless: bool) -> None:
        self.engine: Engine = app.engine
        self.call_tool = app.request_handlers[CallToolRequest]
        self.running = False

    @asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        async with anyio.create_task_group():
            self.running = True
            try:
                yield
            finally:
                self.running = False

    async def handle_request(self, scope: Any, receive: Any, send: Any) -> None:
        assert self.running
        scope["served_by"] = self.engine.database_name
        if (gate := scope.get("gate")) is not None:
            scope["entered"].set()
            await gate.wait()
        if scope.get("call_tool"):
            await self.call_tool(
                SimpleNamespace(params=SimpleNamespace(name=scope.get("tool", "slow_tool")))
            )
        # The engine must still be open when the call reaches its storage.
        self.engine.storage_adapter.get_source("none", self.engine.database_name)
        scope["finished"] = True


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Two databases on disk and a switch between them."""
    settings = Settings()
    settings.paths.data_dir = str(tmp_path)
    settings.search.enable_vector_search = False
    settings.current_database = "first"
    for name in ("first", "second"):
        Engine(data_dir=tmp_path / "databases" / name).close()

    engines: list[Engine] = []
    closed: list[asyncio.Event] = []
    processors: list[Any] = []

    def _create(
        engine: Engine, *, linker: Any, processors: list[Any] | None = None, closers: list[Any]
    ) -> Any:
        engines.append(engine)
        is_closed = asyncio.Event()
        close = engine.close
        monkeypatch.setattr(engine, "close", lambda: (close(), is_closed.set()))
        closed.append(is_closed)
        if processors is not None:
            processors.extend(world_ns.processors)
        return SimpleNamespace(engine=engine, request_handlers={CallToolRequest: world_ns.tool})

    monkeypatch.setattr("chaoscypher_core.app_config.get_settings", lambda: settings)
    monkeypatch.setattr("chaoscypher_core.mcp.server.create_mcp_server", _create)
    monkeypatch.setattr(mcp_service, "StreamableHTTPSessionManager", _SessionManager)
    world_ns = SimpleNamespace(
        settings=settings, engines=engines, closed=closed, processors=processors, tool=None
    )
    return world_ns


async def _call(manager: MCPServiceManager, scope: dict[str, Any] | None = None) -> dict[str, Any]:
    scope = scope if scope is not None else {}
    sent: list[dict[str, Any]] = []

    async def _send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope.update({"type": "http", "method": "POST", "path": "/", "headers": []})
    await manager.handle_request(scope, None, _send)
    scope["sent"] = sent
    return scope


async def test_a_call_after_a_switch_reaches_the_new_database(world: SimpleNamespace) -> None:
    manager = MCPServiceManager()
    await manager.start()
    try:
        assert (await _call(manager))["served_by"] == "first"
        world.settings.current_database = "second"
        assert (await _call(manager))["served_by"] == "second"
        world.settings.current_database = "first"
        assert (await _call(manager))["served_by"] == "first"
    finally:
        await manager.stop()
    assert all(engine._closed for engine in world.engines)


async def test_a_real_tool_call_over_http_reads_the_new_database(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole path: the real session manager and server, each call read off the wire."""
    monkeypatch.setattr(mcp_service, "StreamableHTTPSessionManager", StreamableHTTPSessionManager)
    monkeypatch.setattr("chaoscypher_core.mcp.server.create_mcp_server", create_mcp_server)
    for name in ("first", "second"):
        engine = Engine(data_dir=world.settings.data_dir / "databases" / name)
        engine.graph_repository.create_template(
            TemplateCreate(name=f"Only in {name}", template_type="node", properties=[])
        )
        engine.close()

    manager = MCPServiceManager()

    async def _tool_text(client: httpx.AsyncClient) -> str:
        reply = await client.post(
            "/",
            headers={"accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_templates", "arguments": {}},
            },
        )
        assert reply.status_code == 200, reply.text
        return reply.text

    await manager.start()
    try:
        transport = httpx.ASGITransport(app=manager.handle_request)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            before = await _tool_text(client)
            world.settings.current_database = "second"
            after = await _tool_text(client)
    finally:
        await manager.stop()
    assert "Only in first" in before
    assert "Only in second" not in before
    assert "Only in second" in after
    assert "Only in first" not in after


async def test_calls_on_one_database_share_one_engine(world: SimpleNamespace) -> None:
    manager = MCPServiceManager()
    await manager.start()
    try:
        world.settings.current_database = "second"
        served = await asyncio.gather(*(_call(manager) for _ in range(5)))
        assert {scope["served_by"] for scope in served} == {"second"}
        assert [engine.database_name for engine in world.engines] == ["first", "second"]
    finally:
        await manager.stop()


async def test_a_switch_during_a_call_lets_the_call_finish(world: SimpleNamespace) -> None:
    """The call in hand ends on the database it began on; then that engine closes."""
    manager = MCPServiceManager()
    await manager.start()
    try:
        slow: dict[str, Any] = {"gate": asyncio.Event(), "entered": asyncio.Event()}
        running = asyncio.create_task(_call(manager, slow))
        await slow["entered"].wait()
        world.settings.current_database = "second"
        assert (await _call(manager))["served_by"] == "second"
        assert not world.engines[0]._closed
        slow["gate"].set()
        await running
        assert slow["served_by"] == "first"
        assert slow["finished"]
        await asyncio.wait_for(world.closed[0].wait(), WAIT_SECONDS)
        assert world.engines[0]._closed
    finally:
        await manager.stop()


async def test_a_dropped_call_still_in_a_thread_keeps_its_engine_open(
    world: SimpleNamespace,
) -> None:
    """The client goes away: the request ends, the thread it started does not."""
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def _work() -> None:
        loop.call_soon_threadsafe(entered.set)
        release.wait(WAIT_SECONDS)

    async def _tool(_request: Any) -> None:
        await asyncio.to_thread(_work)

    world.tool = _tool
    manager = MCPServiceManager()
    await manager.start()
    try:
        dropped = asyncio.create_task(_call(manager, {"call_tool": True}))
        await asyncio.wait_for(entered.wait(), WAIT_SECONDS)
        dropped.cancel()
        await asyncio.gather(dropped, return_exceptions=True)
        world.settings.current_database = "second"
        assert (await _call(manager))["served_by"] == "second"
        await asyncio.sleep(0.05)
        assert not world.engines[0]._closed
        release.set()
        await asyncio.wait_for(world.closed[0].wait(), WAIT_SECONDS)
    finally:
        release.set()
        await manager.stop()


async def test_a_dropped_call_that_fails_is_named_and_holds_the_old_engine_in_the_log(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_service, "_STILL_HELD_AFTER", 0.01)
    unread: list[dict[str, Any]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: unread.append(context))
    entered, go_on = asyncio.Event(), asyncio.Event()

    async def _tool(_request: Any) -> None:
        entered.set()
        await go_on.wait()
        raise RuntimeError("model gone")

    world.tool = _tool
    manager = MCPServiceManager()
    await manager.start()
    try:
        with structlog.testing.capture_logs() as logs:
            dropped = asyncio.create_task(_call(manager, {"call_tool": True, "tool": "ask"}))
            await asyncio.wait_for(entered.wait(), WAIT_SECONDS)
            dropped.cancel()
            await asyncio.gather(dropped, return_exceptions=True)
            world.settings.current_database = "second"
            await _call(manager)
            await until(lambda: any(e["event"] == "mcp_old_engine_still_held" for e in logs))
            go_on.set()
            await asyncio.wait_for(world.closed[0].wait(), WAIT_SECONDS)
    finally:
        await manager.stop()
    del dropped
    gc.collect()

    (held,) = [entry for entry in logs if entry["event"] == "mcp_old_engine_still_held"]
    assert held["database"] == "first"
    assert held["tool_name"] == "ask (0 s)"
    (failed,) = [entry for entry in logs if entry["event"] == "mcp_dropped_call_failed"]
    assert (failed["tool_name"], failed["error_message"]) == ("ask", "model gone")
    assert unread == []


async def test_other_requests_are_answered_while_an_engine_is_built(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = MCPServiceManager()
    await manager.start()
    build, hold = Engine.__init__, SlowSyncCall()

    def _slow(self: Engine, *args: Any, **kwargs: Any) -> None:
        hold()
        build(self, *args, **kwargs)

    monkeypatch.setattr(Engine, "__init__", _slow)
    try:
        world.settings.current_database = "second"
        switching = asyncio.create_task(_call(manager))
        await until(hold.entered.is_set)
        hold.release.set()  # the loop runs while the build waits, or this comes too late
        assert (await switching)["served_by"] == "second"
        assert hold.released == [True]
    finally:
        await manager.stop()


async def test_a_build_nobody_waits_for_closes_its_engine(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed = asyncio.Event()
    hold = SlowSyncCall()
    build, close = Engine.__init__, Engine.close

    def _slow(self: Engine, *args: Any, **kwargs: Any) -> None:
        hold()
        build(self, *args, **kwargs)

    manager = MCPServiceManager()
    await manager.start()
    monkeypatch.setattr(Engine, "__init__", _slow)
    monkeypatch.setattr(Engine, "close", lambda self: (close(self), closed.set()))
    try:
        world.settings.current_database = "second"
        switching = asyncio.create_task(_call(manager))
        await until(hold.entered.is_set)
        switching.cancel()
        await asyncio.gather(switching, return_exceptions=True)
        assert not closed.is_set()
        hold.release.set()
        await asyncio.wait_for(closed.wait(), WAIT_SECONDS)
        assert len(world.engines) == 1  # no server was made for it
    finally:
        hold.release.set()
        await manager.stop()


async def test_an_import_on_the_new_database_does_not_hold_the_old_engine(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chaoscypher_core.mcp import sites

    gates = [asyncio.Event(), asyncio.Event()]

    async def _run(engine: Engine, site_id: str, *, refresh: bool) -> None:
        await gates[world.engines.index(engine)].wait()
        sites._RUNS.pop(site_id, None)

    monkeypatch.setattr(sites, "_run_site", _run)
    manager = MCPServiceManager()
    await manager.start()
    try:
        sites._start(world.engines[0], "old-site", refresh=False)
        world.settings.current_database = "second"
        await _call(manager)
        sites._start(world.engines[1], "new-site", refresh=False)
        await asyncio.sleep(0.05)
        assert not world.engines[0]._closed  # its own import is still running
        gates[0].set()
        await asyncio.wait_for(world.closed[0].wait(), WAIT_SECONDS)
        assert "new-site" in sites._RUNS
    finally:
        for gate in gates:
            gate.set()
        await sites.wait_for_site_imports()
        await manager.stop()


async def test_an_upload_still_queued_finishes_before_its_engine_closes(
    world: SimpleNamespace,
) -> None:
    done = asyncio.Event()

    class _Processor:
        async def wait_idle(self) -> None:
            await done.wait()

        def cancel(self) -> None:
            done.set()

    world.processors.append(_Processor())
    manager = MCPServiceManager()
    await manager.start()
    world.processors.clear()
    try:
        world.settings.current_database = "second"
        await _call(manager)
        await asyncio.sleep(0.05)
        assert not world.engines[0]._closed
        done.set()
        await asyncio.wait_for(world.closed[0].wait(), WAIT_SECONDS)
        assert world.engines[0]._closed
    finally:
        await manager.stop()


@pytest.mark.parametrize("why", ["no such database", "the server will not start"])
async def test_a_switch_that_cannot_be_followed_refuses_the_call(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """Never the old database under the new one's name: clear words instead, then recovery."""
    manager = MCPServiceManager()
    await manager.start()
    try:
        if why == "no such database":
            world.settings.current_database = "missing"
        else:
            world.settings.current_database = "second"
            monkeypatch.setattr(
                "chaoscypher_core.mcp.server.create_mcp_server",
                lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("made up")),
            )
        refused = await _call(manager)
        assert "served_by" not in refused
        assert refused["sent"][0]["status"] == 503
        body = b"".join(m.get("body", b"") for m in refused["sent"])
        assert b"MCP_DATABASE_UNAVAILABLE" in body
        assert b"made up" not in body
        assert not (Path(world.settings.paths.data_dir) / "databases" / "missing").exists()

        world.settings.current_database = "first"
        assert (await _call(manager))["served_by"] == "first"
    finally:
        await manager.stop()


async def test_stop_right_after_a_switch_closes_both_engines(world: SimpleNamespace) -> None:
    """The old server is being closed at that moment; stop() takes that over."""
    manager = MCPServiceManager()
    await manager.start()
    world.settings.current_database = "second"
    await _call(manager)
    await asyncio.sleep(0)
    await manager.stop()
    assert [engine._closed for engine in world.engines] == [True, True]


async def test_stop_ends_a_call_still_running(world: SimpleNamespace) -> None:
    """Shutdown does not wait for a call that never ends, on the current or a retired engine."""
    manager = MCPServiceManager()
    await manager.start()
    slow: dict[str, Any] = {"gate": asyncio.Event(), "entered": asyncio.Event()}
    running = asyncio.create_task(_call(manager, slow))
    await slow["entered"].wait()
    world.settings.current_database = "second"
    await _call(manager)
    async with asyncio.timeout(5):
        await manager.stop()
    assert all(engine._closed for engine in world.engines)
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)
