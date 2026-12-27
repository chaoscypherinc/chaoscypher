# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A queued task runs in the database it was queued for, whatever the worker is bound to.

Two real database files, the real handler registration and the real
dispatcher (``_execute_handler``): the worker is bound to ``beta`` (the user
switched to it) while tasks queued for ``alpha`` are still waiting. Only the
language model is never reached.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from functools import partial
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from chaoscypher_core.constants import (
    OP_IMPORT_ANALYSIS,
    OP_IMPORT_COMMIT,
    OP_VISION_PAGE,
    QUEUE_LLM,
    QUEUE_OPERATIONS,
)


if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path


class Worker:
    """The Neuron worker's handlers, bound to one database, fed one task at a time."""

    def __init__(self, ctx: Any, settings: Any) -> None:
        """Hold the worker context."""
        self.ctx = ctx
        self.settings = settings

    async def run(
        self,
        queue: str,
        operation: str,
        data: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        """Dispatch one task the way ``QueueWorker`` does."""
        from chaoscypher_core.queue import queue_client
        from chaoscypher_core.queue.service import _execute_handler

        return await _execute_handler(
            queue_client.handlers[queue][operation],
            "task-1",
            queue,
            operation,
            data,
            metadata or {},
            60,
            AsyncMock(),
        )

    async def switch(self, database_name: str) -> None:
        """Bind the worker to another database, as a settings reload does."""
        from chaoscypher_core.app_config import set_settings
        from chaoscypher_neuron.setup.shared import rebuild_database_bound_context

        settings = self.settings.model_copy(update={"current_database": database_name})
        set_settings(settings)
        self.ctx["config_manager"].get_settings.return_value = settings
        self.ctx["settings"] = settings
        self.ctx["engine_settings"] = _engine_settings(settings)
        rebuild_database_bound_context(self.ctx, settings)
        await _register(self.ctx)


def _engine_settings(settings: Any) -> Any:
    from chaoscypher_core.app_config.engine_factory import build_engine_settings

    return build_engine_settings(settings)


async def _register(ctx: Any) -> None:
    from chaoscypher_neuron.setup import setup_llm_handlers, setup_operations_handlers
    from chaoscypher_neuron.task_databases import install_task_databases

    await setup_llm_handlers(ctx)
    await setup_operations_handlers(ctx)
    await install_task_databases(ctx)


@pytest.fixture
async def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Worker]:
    """A worker bound to ``beta``, beside a second database ``alpha``."""
    import chaoscypher_neuron.worker  # noqa: F401 - settle its import-time logging setup
    from chaoscypher_core import app_config
    from chaoscypher_core.database.engine import init_database
    from chaoscypher_core.llm_queue.queue_service import LLMQueueService
    from chaoscypher_core.queue import queue_client
    from chaoscypher_core.queue import service as queue_service

    monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(tmp_path))
    # The registry and the dispatcher's binding are process-wide: put them back.
    monkeypatch.setattr(queue_client, "_handlers", {})
    monkeypatch.setattr(queue_service, "_worker_adapter", None)
    monkeypatch.setattr(queue_service, "_task_binder", None, raising=False)
    before = app_config._settings

    settings = app_config.Settings()
    settings = settings.model_copy(
        update={
            "current_database": "beta",
            "data_dir": tmp_path,
            "paths": settings.paths.model_copy(update={"data_dir": str(tmp_path)}),
        }
    )
    app_config.set_settings(settings)
    for name in ("alpha", "beta"):
        init_database(name)

    config_manager = MagicMock()
    config_manager.get_settings.return_value = settings
    provider = MagicMock()
    provider.managers = {}
    ctx: Any = {
        "settings": settings,
        "engine_settings": _engine_settings(settings),
        "config_manager": config_manager,
        "llm_provider": provider,
        "llm_service": LLMQueueService(provider=provider, settings=settings),
    }
    running = Worker(ctx, settings)
    await running.switch("beta")
    try:
        yield running
    finally:
        await ctx["trigger_dispatcher"].stop()
        databases = ctx.get("task_databases")
        if databases is not None:
            await databases.close()
        app_config._settings = before
        app_config.get_settings.cache_clear()


def _adapter(settings: Any, name: str) -> Any:
    from chaoscypher_core.database.adapter_factory import get_sqlite_adapter

    return get_sqlite_adapter(name, settings=settings)


def _source(settings: Any, database_name: str, source_id: str) -> None:
    """A committed-ready source row in ``database_name``."""
    adapter = _adapter(settings, database_name)
    try:
        adapter.upload_source(
            source_id=source_id,
            database_name=database_name,
            filename="f.txt",
            file_content=b"abc",
            staging_dir=str(settings.database_dir / "sources"),
        )
    finally:
        adapter.disconnect()


def _labels(settings: Any, name: str) -> set[str]:
    from sqlalchemy import text

    adapter = _adapter(settings, name)
    try:
        rows = adapter.session.execute(text("SELECT label, database_name FROM graph_nodes"))
        return {f"{row[0]}@{row[1]}" for row in rows}
    finally:
        adapter.disconnect()


def _create_node(label: str) -> dict[str, Any]:
    return {
        "operations": [
            {
                "operation": "create",
                "data": {"template_id": "system_template_item", "label": label, "properties": {}},
            }
        ]
    }


@pytest.mark.asyncio
async def test_a_bulk_task_writes_to_its_own_database(worker: Worker) -> None:
    """A bulk edit queued for alpha lands in alpha's file under alpha's name."""
    await worker.run(
        QUEUE_OPERATIONS, "bulk_nodes", _create_node("Ada"), {"database_name": "alpha"}
    )

    assert _labels(worker.settings, "alpha") == {"Ada@alpha"}
    assert _labels(worker.settings, "beta") == set()


@pytest.mark.asyncio
async def test_a_task_without_a_database_runs_where_the_worker_is_bound(worker: Worker) -> None:
    """A task that names no database keeps the worker's own."""
    await worker.run(QUEUE_OPERATIONS, "bulk_nodes", _create_node("Ada"))

    assert _labels(worker.settings, "beta") == {"Ada@beta"}


@pytest.mark.asyncio
async def test_a_commit_finds_its_source_after_a_switch(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit's pause check looks for the source in alpha, not in beta."""
    _source(worker.settings, "alpha", "src-a")
    seen = _record_pause_checks(monkeypatch)

    result = await worker.run(
        QUEUE_OPERATIONS,
        OP_IMPORT_COMMIT,
        {"file_id": "src-a", "file_info": {}},
        {"database_name": "alpha"},
    )

    assert seen == [("alpha", True)]
    assert result["skipped"] == "paused"


@pytest.mark.asyncio
async def test_an_analysis_finds_its_source_after_a_switch(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The analysis' pause check looks for the source in alpha, not in beta."""
    _source(worker.settings, "alpha", "src-a")
    seen = _record_pause_checks(monkeypatch)

    await worker.run(
        QUEUE_OPERATIONS,
        OP_IMPORT_ANALYSIS,
        {"file_id": "src-a", "file_info": {}, "analysis_depth": "full"},
        {"database_name": "alpha"},
    )

    assert seen == [("alpha", True)]


@pytest.mark.asyncio
async def test_a_vision_page_looks_in_its_own_database(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page description queued for alpha checks alpha's source."""
    _source(worker.settings, "alpha", "src-a")
    seen = _record_pause_checks(monkeypatch)

    await worker.run(
        QUEUE_LLM,
        OP_VISION_PAGE,
        {"page_id": "p", "job_id": "j", "source_id": "src-a"},
        {"database_name": "alpha"},
    )

    assert seen == [("alpha", True)]


def _record_pause_checks(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Answer every pause check with "paused"; note the database and if the source was there."""
    from chaoscypher_core.operations import pause_guard
    from chaoscypher_core.operations.importing import vision_operations_service

    seen: list[tuple[str, bool]] = []

    def check(*, source_id: str, database_name: str, adapter: Any) -> Any:
        seen.append((database_name, adapter.get_source(source_id, database_name) is not None))
        return MagicMock(paused=True, reason="test")

    monkeypatch.setattr(pause_guard, "check_paused", check)
    if hasattr(vision_operations_service, "check_paused"):
        monkeypatch.setattr(vision_operations_service, "check_paused", check)
    return seen


@pytest.mark.asyncio
async def test_every_handler_gets_its_tasks_database(worker: Worker) -> None:
    """Every registered operation is routed: none keeps the worker's own handler.

    The rule is in the dispatcher, so an operation added later is covered
    without its author knowing about it.
    """
    from chaoscypher_core.adapters.sqlite.adapter import _current_session
    from chaoscypher_core.queue import queue_client
    from chaoscypher_core.queue import service as queue_service

    unrouted = []
    for queue, handlers in queue_client.handlers.items():
        for operation, own in handlers.items():
            async with queue_service._task_scope(
                own, queue, operation, {}, {"database_name": "alpha"}
            ) as bound:
                session = _current_session.get()
                file = str(session.bind.url) if session is not None else ""
                if "/databases/alpha/" not in file or _service(bound) is _service(own) is not None:
                    unrouted.append(operation)
    assert unrouted == []
    assert sum(len(h) for h in queue_client.handlers.values()) >= 25


def _service(handler: Any) -> Any:
    """The service object a handler works through; None for a plain function."""
    if isinstance(handler, partial):
        return handler.args[0]
    return getattr(handler, "__self__", None)


@pytest.mark.asyncio
async def test_a_task_for_a_deleted_database_is_refused(worker: Worker, tmp_path: Path) -> None:
    """No database of that name: the task fails, and no empty file appears."""
    result = await worker.run(
        QUEUE_OPERATIONS, "bulk_nodes", _create_node("Ada"), {"database_name": "gone"}
    )

    assert result["status"] == "failed"
    assert "gone" in result["error"]
    assert not (tmp_path / "databases" / "gone").exists()
    assert _labels(worker.settings, "beta") == set()


def _downgrade_alpha() -> Path:
    from chaoscypher_core.database.engine import get_db_path
    from chaoscypher_core.database.migrations.runner import downgrade_to

    path = get_db_path("alpha")
    downgrade_to(path, "0029")
    return path


@pytest.mark.asyncio
async def test_an_old_database_is_upgraded_before_its_first_task(worker: Worker) -> None:
    """A database not opened since an update has the old schema; the worker only did its own."""
    from chaoscypher_core.database.migrations.runner import current_revision, head_revision

    path = _downgrade_alpha()

    await worker.run(
        QUEUE_OPERATIONS, "bulk_nodes", _create_node("Ada"), {"database_name": "alpha"}
    )

    assert current_revision(path) == head_revision()
    assert _labels(worker.settings, "alpha") == {"Ada@alpha"}


@pytest.mark.asyncio
async def test_a_task_waits_for_a_database_whose_upgrade_is_blocked(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is written before the user confirmed the upgrade; the task is tried again."""
    from chaoscypher_core.database.migrations import runner, startup
    from chaoscypher_core.exceptions import DatabaseNotReadyError

    path = _downgrade_alpha()
    metadata = {"database_name": "alpha"}
    with monkeypatch.context() as patch:
        # The upgrade lists changes the user must confirm first.
        patch.setattr(startup, "_previews", lambda *_a: {"0030": ["one change"]})
        # A raise, not a failed result, is what makes the worker try again.
        with pytest.raises(DatabaseNotReadyError, match="alpha"):
            await worker.run(QUEUE_OPERATIONS, "bulk_nodes", _create_node("Ada"), metadata)
        assert runner.current_revision(path) == "0029"
        assert _labels(worker.settings, "alpha") == set()

    await worker.run(QUEUE_OPERATIONS, "bulk_nodes", _create_node("Ada"), metadata)
    assert _labels(worker.settings, "alpha") == {"Ada@alpha"}


@pytest.mark.parametrize("change", ["rollback", "restore_running"])
@pytest.mark.asyncio
async def test_a_kept_set_is_not_used_on_a_database_put_back_elsewhere(
    worker: Worker, change: str
) -> None:
    """Another process puts a backup back: the handlers built before must not write into it."""
    from chaoscypher_core.database.backup import backup_database
    from chaoscypher_core.database.migrations.gate import restore_mark
    from chaoscypher_core.database.migrations.runner import current_revision, head_revision
    from chaoscypher_core.database.migrations.state import record_successful_upgrade
    from chaoscypher_core.exceptions import DatabaseNotReadyError

    path = _downgrade_alpha()
    metadata = {"database_name": "alpha"}
    backup = str(backup_database(path, label="old").backup_path)
    await worker.run(QUEUE_OPERATIONS, "bulk_nodes", _create_node("Ada"), metadata)
    kept = worker.ctx["task_databases"]._others["alpha"]

    if change == "rollback":
        record_successful_upgrade(path, applied=["0030"], last_backup=backup, data_changing=True)
        # In a process of its own: in this one it would also close the worker's engine.
        code = (
            "from chaoscypher_core.database.migrations.upgrade import UpgradeService as Upgrade;"
            "Upgrade('alpha').rollback()"
        )
        await asyncio.to_thread(subprocess.run, [sys.executable, "-c", code], check=True)
        expected = set()
    else:
        restore_mark(path).write_text("{}")
        expected = {"Ada@alpha"}
    with pytest.raises(DatabaseNotReadyError, match="alpha"):
        await worker.run(QUEUE_OPERATIONS, "bulk_nodes", _create_node("Grace"), metadata)

    assert _labels(worker.settings, "alpha") == expected
    assert kept.retired
    assert not kept.dispatcher.is_running
    assert "alpha" not in worker.ctx["task_databases"]._others
    assert (current_revision(path) == head_revision()) is (change != "rollback")


@pytest.mark.asyncio
async def test_a_sets_trigger_loop_does_not_keep_the_first_tasks_log_fields(worker: Worker) -> None:
    """Else every later trigger line names the request that happened to come first."""
    import structlog

    with structlog.contextvars.bound_contextvars(task_id="task-1"):
        await worker.run(
            QUEUE_OPERATIONS,
            "bulk_nodes",
            _create_node("Ada"),
            {"database_name": "alpha", "correlation_id": "req-1"},
        )
        # The task itself keeps its own.
        assert structlog.contextvars.get_contextvars()["task_id"] == "task-1"

    loop = worker.ctx["task_databases"]._others["alpha"].dispatcher._process_task
    assert loop.get_context().run(structlog.contextvars.get_contextvars) == {}


@pytest.mark.asyncio
async def test_an_operation_the_set_lacks_is_refused(worker: Worker) -> None:
    """Never the worker's own handler: it would write into the worker's database."""
    from chaoscypher_core.queue import queue_client

    own = queue_client.handlers[QUEUE_OPERATIONS]
    own["only_here"] = own["bulk_nodes"]
    result = await worker.run(
        QUEUE_OPERATIONS, "only_here", _create_node("Ada"), {"database_name": "alpha"}
    )

    assert result["status"] == "failed"
    assert "only_here" in result["error"]
    assert _labels(worker.settings, "alpha") == _labels(worker.settings, "beta") == set()


def _events(settings: Any, name: str) -> list[str]:
    from sqlalchemy import text

    adapter = _adapter(settings, name)
    try:
        return [row[0] for row in adapter.session.execute(text("SELECT action FROM system_events"))]
    finally:
        adapter.disconnect()


@pytest.mark.asyncio
async def test_a_tasks_events_land_in_its_own_database(worker: Worker) -> None:
    """Also those sent from a thread the task started, and from its set's trigger loop."""
    from chaoscypher_core.queue import service as queue_service
    from chaoscypher_core.services.events import event_bus

    async with queue_service._task_scope(
        None, QUEUE_OPERATIONS, "bulk_nodes", {}, {"database_name": "alpha"}
    ):
        event_bus.emit("task_started", action="direct")
        await asyncio.to_thread(event_bus.emit, "task_started", action="thread")
    loop = worker.ctx["task_databases"]._others["alpha"].dispatcher._process_task
    loop.get_context().run(partial(event_bus.emit, "trigger_fired", action="trigger"))
    event_bus.emit("task_started", action="own")

    assert _events(worker.settings, "alpha") == ["direct", "thread", "trigger"]
    assert _events(worker.settings, "beta") == ["own"]


@pytest.mark.parametrize(
    ("data", "metadata"),
    [
        ({}, {"database_name": "../beta"}),
        ({"database_name": "beta"}, {"database_name": "alpha"}),
    ],
)
@pytest.mark.asyncio
async def test_an_unusable_name_is_refused(
    worker: Worker, data: dict[str, Any], metadata: dict[str, Any]
) -> None:
    """A path in the name, or two different names: refused, never the worker's own database."""
    result = await worker.run(
        QUEUE_OPERATIONS, "bulk_nodes", {**_create_node("Ada"), **data}, metadata
    )

    assert result["status"] == "failed"
    assert _labels(worker.settings, "alpha") == set()
    assert _labels(worker.settings, "beta") == set()


@pytest.mark.asyncio
async def test_a_replaced_database_file_is_opened_anew(worker: Worker) -> None:
    """After alpha is deleted and made again, the next task writes into the new file."""
    from chaoscypher_core.database.engine import get_db_path, init_database

    metadata = {"database_name": "alpha"}
    await worker.run(QUEUE_OPERATIONS, "bulk_nodes", _create_node("Ada"), metadata)
    path = get_db_path("alpha")
    for file in path.parent.glob("app.db*"):
        file.unlink()
    init_database("alpha")

    await worker.run(QUEUE_OPERATIONS, "bulk_nodes", _create_node("Grace"), metadata)

    assert _labels(worker.settings, "alpha") == {"Grace@alpha"}


@pytest.mark.asyncio
async def test_switching_back_uses_the_workers_own_handlers(worker: Worker) -> None:
    """After a switch to alpha, tasks for either database still land in their own file."""
    await worker.run(
        QUEUE_OPERATIONS, "bulk_nodes", _create_node("One"), {"database_name": "alpha"}
    )
    await worker.switch("alpha")
    await worker.run(
        QUEUE_OPERATIONS, "bulk_nodes", _create_node("Two"), {"database_name": "alpha"}
    )
    await worker.run(
        QUEUE_OPERATIONS, "bulk_nodes", _create_node("Three"), {"database_name": "beta"}
    )

    assert _labels(worker.settings, "alpha") == {"One@alpha", "Two@alpha"}
    assert _labels(worker.settings, "beta") == {"Three@beta"}


@pytest.mark.asyncio
async def test_a_commit_is_not_moved_by_a_switch_the_worker_has_not_followed_yet(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings already name alpha, the handlers still belong to beta: beta's task stays there."""
    from chaoscypher_core.app_config import set_settings

    _source(worker.settings, "beta", "src-b")
    seen = _record_pause_checks(monkeypatch)
    set_settings(worker.settings.model_copy(update={"current_database": "alpha"}))

    await worker.run(
        QUEUE_OPERATIONS,
        OP_IMPORT_COMMIT,
        {"file_id": "src-b", "file_info": {}},
        {"database_name": "beta"},
    )

    assert seen == [("beta", True)]


def _handled_by(dispatcher: Any) -> list[str]:
    """The events a dispatcher looks up triggers for, from now on."""
    handled: list[str] = []

    def list_triggers(*, event_source: str, enabled: bool) -> list[Any]:
        handled.append(event_source)
        return []

    dispatcher.trigger_service = MagicMock(list_triggers=list_triggers)
    return handled


async def _until_handled(handled: list[str], expected: list[str]) -> None:
    async with asyncio.timeout(10):
        while handled != expected:  # noqa: ASYNC110
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_a_settings_save_keeps_the_trigger_events_that_wait(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every save replaces the dispatcher; its events went with it."""
    from chaoscypher_core.services.workflows.triggers.engine.executor import TriggerExecutor

    handled: list[tuple[Any, str]] = []

    async def handle(self: Any, event: dict[str, Any]) -> None:
        handled.append((self, event["source"]))

    monkeypatch.setattr(TriggerExecutor, "_handle_event", handle)
    before = worker.ctx["trigger_dispatcher"]
    before.publish_event_sync("waits", {})
    await _register(worker.ctx)
    after = worker.ctx["trigger_dispatcher"]

    async with asyncio.timeout(10):
        while not handled:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    assert after is not before
    assert [source for _, source in handled] == ["waits"]


@pytest.mark.asyncio
async def test_a_switch_leaves_the_old_databases_events_to_it(worker: Worker) -> None:
    beta = worker.ctx["trigger_dispatcher"]
    handled = _handled_by(beta)
    await worker.switch("alpha")
    alpha = worker.ctx["trigger_dispatcher"]
    beta.publish_event_sync("of beta", {})
    await _until_handled(handled, ["of beta"])
    assert alpha.event_queue is not beta.event_queue

    await worker.switch("beta")
    assert worker.ctx["trigger_dispatcher"].event_queue is beta.event_queue
    assert not beta.is_running
    await alpha.stop()


@pytest.mark.asyncio
async def test_a_settings_save_keeps_the_events_of_another_databases_set(worker: Worker) -> None:
    await worker.run(
        QUEUE_OPERATIONS, "bulk_nodes", _create_node("Ada"), {"database_name": "alpha"}
    )
    dispatcher = worker.ctx["task_databases"]._others["alpha"].dispatcher
    handled = _handled_by(dispatcher)
    dispatcher.publish_event_sync("waits", {})
    await _register(worker.ctx)

    async with asyncio.timeout(10):
        while "waits" not in handled:  # noqa: ASYNC110
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_a_reload_leaves_a_running_task_its_database(worker: Worker) -> None:
    """A set of handlers dropped by a reload stays open until its running task ends."""
    from chaoscypher_core.queue import service as queue_service

    async with queue_service._task_scope(
        None, QUEUE_OPERATIONS, "bulk_nodes", {}, {"database_name": "alpha"}
    ) as handler:
        triggers = handler.args[0].graph_repository.trigger_service
        await worker.switch("beta")
        assert triggers.is_running
        await handler(_create_node("Ada"), metadata={}, task_id="t")
    assert not triggers.is_running
    assert _labels(worker.settings, "alpha") == {"Ada@alpha"}


@pytest.mark.asyncio
async def test_a_model_call_queued_by_a_task_names_its_database(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A workflow of alpha queues its model calls for alpha, so alpha's budget pays."""
    from chaoscypher_core.queue import queue_client
    from chaoscypher_core.queue import service as queue_service

    enqueue = AsyncMock(return_value="t")
    monkeypatch.setattr(queue_client, "enqueue_task", enqueue)
    async with queue_service._task_scope(
        None, QUEUE_OPERATIONS, "execute_workflow", {}, {"database_name": "alpha"}
    ) as handler:
        await handler.__self__.services["llm_service"].queue_operation(
            task_type="chat", operation_name="chat_completion", messages=[]
        )

    assert enqueue.await_args.kwargs["metadata"] == {"database_name": "alpha"}


@pytest.mark.asyncio
async def test_a_stop_handles_the_trigger_events_that_wait(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They are only in memory: of the worker's database, and of another one's set."""
    from chaoscypher_core.services.workflows.triggers.engine.executor import TriggerExecutor
    from chaoscypher_neuron import worker as worker_module

    handled: list[tuple[str, str]] = []

    async def handle(self: TriggerExecutor, event: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        handled.append((self.database_name, event["source"]))

    monkeypatch.setattr(TriggerExecutor, "_handle_event", handle)
    monkeypatch.setattr(worker_module.queue_client, "disconnect", AsyncMock())
    await worker.run(QUEUE_OPERATIONS, "bulk_nodes", _create_node("x"), {"database_name": "alpha"})
    other = worker.ctx["task_databases"]._others["alpha"].dispatcher
    for n in range(3):
        worker.ctx["trigger_dispatcher"].publish_event_sync(f"last-{n}", {})
        other.publish_event_sync(f"last-{n}", {})

    await worker_module._release_worker(worker.ctx, [])

    last = [f"last-{n}" for n in range(3)]
    for name in ("alpha", "beta"):
        assert [s for at, s in handled if at == name and s.startswith("last")] == last


@pytest.mark.asyncio
async def test_a_stop_does_not_wait_long_for_an_event(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chaoscypher_neuron import worker as worker_module

    async def stuck(_event: dict[str, Any]) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(worker_module.queue_client, "disconnect", AsyncMock())
    monkeypatch.setattr(worker.settings.timeouts, "trigger_events_shutdown", 0.05)
    dispatcher = worker.ctx["trigger_dispatcher"]
    dispatcher._handle_event = stuck
    dispatcher.publish_event_sync("stuck", {})

    await asyncio.wait_for(worker_module._release_worker(worker.ctx, []), 2)

    assert dispatcher._process_task is None
