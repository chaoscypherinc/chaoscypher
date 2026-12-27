# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Lifespan management and long-running background tasks for Cortex.

Defines the FastAPI lifespan context manager (`lifespan_full`) plus the
background loops it spawns: queue-reconciliation safety net,
chat-stuck sweeper, health-probe evaluator, and backup scheduler.
All of these are registered at app-startup time and torn down cleanly on
shutdown.

Source recovery is owned exclusively by Neuron's worker (audit
fix #H1 / Decision 4). Cortex used to run a parallel
reconciliation loop here; the two reconcilers raced and
double-incremented recovery_attempts. The Cortex tier remains
the API/UI surface, the chat-stuck sweeper, and the queue
safety net (_cortex_reconcile_safety_net_loop, which scans
queue rows — not source rows).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import ConfigError
from chaoscypher_core.utils.task_callbacks import log_task_exception

# Import boot first to ensure configure_logging() has run before any
# structlog logger in this module is created.
from chaoscypher_cortex import boot as _boot  # noqa: F401
from chaoscypher_cortex.shutdown import CortexShutdownState


if TYPE_CHECKING:
    from fastapi import FastAPI

    from chaoscypher_core.app_config import Settings
    from chaoscypher_cortex.features.mcp.service import MCPServiceManager


logger = structlog.get_logger(__name__)


async def _connect_queue(settings: Settings) -> None:
    """Connect to Valkey queue with retry logic.

    Best-effort: cortex tolerates a missing queue and starts without
    queue support. The retry loop handles the Valkey startup race in the
    all-in-one container.
    """
    from chaoscypher_core.queue import queue_client

    if await queue_client.connect_with_retry(settings, required=False, delay_cap=10.0):
        logger.info("queue_client_connected", backend="valkey")


async def _back_up_due_databases(settings: Settings, interval_seconds: int) -> float:
    """Run every database's scheduled backup, each on its own clock and count.

    One database failing (a full disk, a damaged file) logs
    ``scheduled_backup_failed`` with its name; the others still get theirs,
    and it is tried again at the next check. Databases are done one after the
    other, so the disk is checked for one backup at a time.

    Args:
        settings: Current settings (data dir, backup folder, retention).
        interval_seconds: The schedule's interval.

    Returns:
        Seconds until the next backup of any database is due.

    """
    from chaoscypher_core.database.repository import DatabaseRepository
    from chaoscypher_core.services.backup import BackupService

    service = BackupService(str(settings.data_dir), settings.backup.backup_dir)
    repository = DatabaseRepository(data_root=str(settings.data_dir))
    next_due = float(interval_seconds)
    for database in await asyncio.to_thread(repository.list_databases):
        try:
            due_in = await asyncio.to_thread(
                service.run_scheduled,
                database.name,
                interval_seconds,
                settings.backup.retention_count,
            )
            next_due = min(next_due, due_in)
        except Exception:
            logger.exception("scheduled_backup_failed", database=database.name)
    return next_due


async def _backup_scheduler(settings: Settings) -> None:
    """Run every database's scheduled backups based on configuration.

    A database's backup is due when its newest one on disk is at least one
    interval old (``BackupService.seconds_until_due``), so a restart never
    resets the clock: an overdue install backs up at startup. Settings are
    re-read at least once per shortest preset interval, so changes to the
    backup interval, retention, or enabled flag take effect without
    restart. Uses a file lock to prevent duplicate backups when multiple
    uvicorn workers are running.

    Failure handling: a failing backup logs ``scheduled_backup_failed`` with
    its database's name and leaves the other databases' backups alone;
    any other failure in a cycle (the settings read, the interval lookup,
    releasing the lock) logs ``backup_scheduler_cycle_failed`` and the
    loop retries after the regular check interval, so one bad cycle never
    ends the scheduler for the rest of the process.

    Cancellation handling: the loop is wrapped in an explicit
    ``except asyncio.CancelledError`` block that emits the
    ``backup_scheduler_cancelled`` breadcrumb and re-raises so the task
    unwinds cleanly.

    Args:
        settings: Startup settings (locate the scheduler lock file).

    """
    from chaoscypher_core import policy
    from chaoscypher_core.app_config import get_settings as _get_settings

    try:
        import fcntl
    except ImportError:
        fcntl = None  # type: ignore[assignment]  # Windows dev — single worker, no lock needed

    lock_path = Path(settings.paths.data_dir) / "backups" / ".scheduler.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    # Longest wait between checks: the shortest preset interval.
    check_every = min(policy.BACKUP_INTERVAL_PRESETS.values())

    try:
        while True:
            wait = float(check_every)
            try:
                current = _get_settings()
                interval = policy.BACKUP_INTERVAL_PRESETS.get(
                    current.backup.interval, policy.SECONDS_PER_DAY
                )
                if current.backup.enabled:
                    acquired = False
                    lock_file = None
                    try:
                        if fcntl is not None:
                            lock_file = await asyncio.to_thread(open, lock_path, "w")
                            try:
                                await asyncio.to_thread(
                                    fcntl.flock,
                                    lock_file,
                                    fcntl.LOCK_EX | fcntl.LOCK_NB,
                                )
                                acquired = True
                            except OSError:
                                logger.debug("backup_scheduler_skipped_lock_held")
                                await asyncio.to_thread(lock_file.close)
                                lock_file = None
                        else:
                            acquired = True  # type: ignore[unreachable]  # Windows dev — single worker, no lock needed

                        if acquired:
                            # Read under the lock, so a backup another worker
                            # just made counts as this interval's run.
                            wait = min(wait, await _back_up_due_databases(current, interval))
                    except Exception:
                        logger.exception("scheduled_backup_failed")
                    finally:
                        if lock_file is not None:
                            if fcntl is not None:
                                await asyncio.to_thread(
                                    fcntl.flock,
                                    lock_file,
                                    fcntl.LOCK_UN,
                                )
                            await asyncio.to_thread(lock_file.close)
            except Exception:
                # Anything outside the backup itself (the settings read, the
                # interval lookup, releasing the lock) costs one cycle, not
                # the scheduler: log it and retry after the regular check
                # interval, so a persistent failure never spins.
                wait = float(check_every)
                logger.exception("backup_scheduler_cycle_failed", retry_in_seconds=wait)
            await asyncio.sleep(wait)
    except asyncio.CancelledError:
        logger.info("backup_scheduler_cancelled")
        raise


async def _cortex_reconcile_safety_net_loop(
    *,
    service: Any,
    interval_seconds: int,
    should_shutdown: Any,
) -> None:
    """Cortex-side safety-net queue reconciliation.

    Runs ``service.force_reconcile(queue_name=None)`` every
    ``interval_seconds`` until ``should_shutdown()`` returns True. This
    complements the worker's reconcile_loop by guaranteeing reconciliation
    even if all workers for a queue are restarting or absent.

    Per-iteration errors are logged but do not kill the loop — a transient
    Valkey blip should not permanently disable the safety net.

    Args:
        service: A ``QueueService`` with a ``force_reconcile`` method.
            Untyped here to avoid a circular import at module level.
        interval_seconds: Cadence between passes.
        should_shutdown: Zero-arg async callable returning True when the
            loop should exit.
    """
    loop_logger = structlog.get_logger(__name__)
    while not await should_shutdown():
        try:
            await asyncio.sleep(interval_seconds)
        except asyncio.CancelledError:
            return
        try:
            stats = await service.force_reconcile(queue_name=None)
            if sum(stats.values()) > 0:
                loop_logger.warning("cortex_safety_net_reconciled", **stats)
        except Exception as exc:
            loop_logger.exception("cortex_safety_net_error", error=str(exc))


async def _cortex_chat_reconcile_loop(
    *,
    list_databases: Any,
    chat_recovery_fn: Any,
    interval_seconds: float,
    should_shutdown: Any,
) -> None:
    """Cortex-side chat-stuck sweeper loop.

    Sweeps every database for chats stuck in "processing" with no active
    worker and moves them to "error". Runs on a periodic cadence.

    Source recovery is NOT performed here — that is owned exclusively by
    the Neuron worker (audit fix #H1 / Decision 4).

    Per-iteration errors are logged but do NOT kill the loop: a transient
    SQLite contention on one database must not permanently disable the
    sweeper for other databases.

    Args:
        list_databases: Zero-arg callable returning a list of active
            database names.
        chat_recovery_fn: Async callable taking a database_name and
            returning the number of chats recovered (awaited so it can
            consult the queue for worker liveness before recovering).
        interval_seconds: Sleep between passes (float so tests can run
            sub-second ticks).
        should_shutdown: Zero-arg async callable returning True when the
            loop should exit cleanly.
    """
    loop_logger = structlog.get_logger(__name__)
    while not await should_shutdown():
        try:
            await asyncio.sleep(interval_seconds)
        except asyncio.CancelledError:
            return
        try:
            dbs = await asyncio.to_thread(list_databases)
            for db in dbs:
                # Chat status sweep: find "processing" chats with no
                # active worker and move them to "error".
                try:
                    chat_recovered = await chat_recovery_fn(db)
                    if chat_recovered:
                        loop_logger.warning(
                            "cortex_chat_recovery_acted",
                            database=db,
                            chats_recovered=chat_recovered,
                        )
                except Exception as chat_exc:
                    loop_logger.exception(
                        "cortex_chat_recovery_error",
                        database=db,
                        error_type=type(chat_exc).__name__,
                    )
        except Exception as exc:
            loop_logger.exception(
                "cortex_chat_safety_net_error",
                error_type=type(exc).__name__,
                error_message=str(exc),
            )


async def _health_evaluator_loop(
    *,
    evaluator: Any,
    adapter: Any,
    interval_seconds: float,
    should_shutdown: Any,
) -> None:
    """Cortex-side periodic health evaluation loop.

    Runs ``evaluator.tick()`` every ``interval_seconds`` until
    ``should_shutdown()`` returns True. System-level (not per-database).

    Per-tick errors are logged but do not kill the loop.

    Args:
        evaluator: A HealthPauseEvaluator instance.
        adapter: The SqliteAdapter the evaluator writes through.
        interval_seconds: Cadence between ticks.
        should_shutdown: Zero-arg async callable returning True when the
            loop should exit.
    """
    while not await should_shutdown():
        try:
            await asyncio.sleep(interval_seconds)
        except asyncio.CancelledError:
            return
        try:
            # Per-tick session scope (matching the neuron sibling,
            # worker.py _health_monitor_loop): the evaluator's adapter
            # calls run via asyncio.to_thread, whose context copy
            # inherits this scope — so a tick never drives the singleton
            # _fallback_session from a worker thread while request
            # handlers emit system events through the same adapter on
            # the event loop (the 2026-05-20 silent-data-loss race).
            # Loop-thread emitters keep using _fallback_session, which
            # stays safe only while no cortex code calls event_bus.emit
            # from inside to_thread — keep it that way.
            async with adapter.session_scope():
                await evaluator.tick()
        except Exception:
            logger.exception("health_evaluator_tick_failed")


def _start_chat_recovery_loop(
    settings: Settings,
) -> tuple[asyncio.Task[None], dict[str, bool]]:
    """Start the chat-stuck sweeper loop.

    Launches the background task that sweeps every known database for
    chats stuck in "processing" with no active worker and moves them to
    "error". Source recovery is NOT performed here — that is owned
    exclusively by the Neuron worker (audit fix #H1 / Decision 4).

    Args:
        settings: Application settings with ``paths`` and
            ``source_recovery`` attributes (reuses the same scan interval).

    Returns:
        Tuple of (asyncio task, shutdown flag dict).

    """
    from chaoscypher_core.adapters.sqlite import SqliteAdapter
    from chaoscypher_core.database.repository import DatabaseRepository
    from chaoscypher_core.services.chat.recovery import reconcile_stuck_chats

    shutdown_flag: dict[str, bool] = {"value": False}

    async def _should_shutdown() -> bool:
        """Return True once the lifespan signals chat-recovery shutdown."""
        return shutdown_flag["value"]

    def _list_db_names() -> list[str]:
        db_repo = DatabaseRepository(data_root=str(settings.paths.data_dir))
        return [d.name for d in db_repo.list_databases()]

    async def _recover_stuck_chats(db_name: str) -> int:
        """Sweep one database's stuck chats, consulting queue liveness.

        Passes the process-wide queue_client singleton so the sweeper
        can confirm a stuck-processing candidate has no live worker
        task before flipping it to "error" (entry 812) — without it,
        healthy in-flight turns longer than the 300s candidate
        threshold get killed even with a 3600s worker budget.
        """
        from chaoscypher_core.queue import queue_client

        db_repo = DatabaseRepository(data_root=str(settings.paths.data_dir))
        db_path = db_repo.get_database_path(db_name)
        if db_path is None:
            msg = f"invalid database path for {db_name!r} (path traversal rejected)"
            raise ConfigError(msg)
        adapter = SqliteAdapter(
            db_path=db_path,
            database_name=db_name,
        )
        # connect/disconnect are blocking SQLite I/O — keep them off the
        # API event loop (matches llm_queue/queue_service.py).
        await asyncio.to_thread(adapter.connect)
        try:
            return await reconcile_stuck_chats(adapter, db_name, queue_client=queue_client)
        finally:
            await asyncio.to_thread(adapter.disconnect)

    task = asyncio.create_task(
        _cortex_chat_reconcile_loop(
            list_databases=_list_db_names,
            chat_recovery_fn=_recover_stuck_chats,
            interval_seconds=settings.source_recovery.cortex_scan_interval_seconds,
            should_shutdown=_should_shutdown,
        )
    )
    task.add_done_callback(log_task_exception)
    return task, shutdown_flag


def _start_health_monitor(
    settings: Settings,
) -> tuple[asyncio.Task[None] | None, dict[str, bool], Any]:
    """Start the periodic health evaluation monitor.

    If the health monitor is enabled in settings, configures disk-space
    probes, the event bus, and launches a background loop. Otherwise logs
    that monitoring is disabled and returns ``None`` for the task.

    Args:
        settings: Application settings with ``health_monitor``, ``paths``,
            and ``current_database`` attributes.

    Returns:
        Tuple of (asyncio task or None, shutdown flag dict, health adapter or None).

    """
    from chaoscypher_core.adapters.sqlite import SqliteAdapter
    from chaoscypher_core.database.repository import DatabaseRepository

    shutdown_flag: dict[str, bool] = {"value": False}

    async def _should_shutdown() -> bool:
        """Return True once the lifespan signals health-monitor shutdown."""
        return shutdown_flag["value"]

    _hm = settings.health_monitor
    if not _hm.enabled:
        logger.info("health_monitor_disabled")
        return None, shutdown_flag, None

    from chaoscypher_core.services.events.health.pause_evaluator import HealthPauseEvaluator
    from chaoscypher_core.services.events.health.probes.disk_space import DiskSpaceProbe
    from chaoscypher_core.services.events.health.registry import HealthRegistry

    _h_db_repo = DatabaseRepository(data_root=str(settings.paths.data_dir))
    _h_db_path = _h_db_repo.get_database_path(settings.current_database)
    if _h_db_path is None:
        msg = f"invalid database path for {settings.current_database!r} (path traversal rejected)"
        raise ConfigError(msg)
    _h_adapter = SqliteAdapter(
        db_path=_h_db_path,
        database_name=settings.current_database,
    )
    _h_adapter.connect()

    # Configure the centralized event bus so emit() calls persist events.
    from chaoscypher_core.services.events import event_bus

    event_bus.configure(_h_adapter)

    _h_registry = HealthRegistry()
    _h_registry.register(
        DiskSpaceProbe(
            path=str(settings.paths.data_dir),
            warn_bytes=_hm.disk_warn_bytes,
            error_bytes=_hm.disk_error_bytes,
        )
    )

    _h_evaluator = HealthPauseEvaluator(
        registry=_h_registry,
        adapter=_h_adapter,
        trip_threshold=_hm.trip_threshold,
        clear_threshold=_hm.clear_threshold,
    )
    task = asyncio.create_task(
        _health_evaluator_loop(
            evaluator=_h_evaluator,
            adapter=_h_adapter,
            interval_seconds=_hm.check_interval_seconds,
            should_shutdown=_should_shutdown,
        )
    )
    task.add_done_callback(log_task_exception)
    logger.info(
        "health_monitor_started",
        interval_seconds=_hm.check_interval_seconds,
        trip_threshold=_hm.trip_threshold,
    )
    return task, shutdown_flag, _h_adapter


async def _start_mcp() -> MCPServiceManager:
    """Start the MCP server; Cortex runs without it when that fails."""
    from chaoscypher_cortex.features.mcp.service import get_mcp_manager

    manager = get_mcp_manager()
    try:
        await manager.start()
    except Exception as e:
        logger.warning("mcp_startup_failed", error=str(e))
    return manager


@asynccontextmanager
async def lifespan_full(app: FastAPI) -> AsyncIterator[None]:
    """Lifespan context manager for Full mode.

    Initializes:
    - ConfigManager
    - Queue client (Valkey)
    - Database connection
    """
    # Startup
    logger.info("cortex_api_starting", mode="full", architecture="VSA")

    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.app_config.stop_window import shutdown_in_use, warn_about_stop_window

    settings = get_settings()
    warn_about_stop_window(settings)

    await _connect_queue(settings)
    logger.info("shared_services_initialized")

    # Check for sources with outdated quality score caches (non-blocking)
    try:
        from chaoscypher_cortex.features.quality.startup import (
            queue_outdated_quality_score_recalculation,
        )

        await queue_outdated_quality_score_recalculation(settings)
    except Exception as e:
        # Don't fail startup if score check fails
        logger.warning(
            "quality_score_version_check_failed",
            error_type=type(e).__name__,
            error_message=str(e),
        )

    mcp_manager = await _start_mcp()

    backup_task = asyncio.create_task(_backup_scheduler(settings))
    backup_task.add_done_callback(log_task_exception)

    # Self-healing: Cortex-side safety-net reconciliation
    from chaoscypher_cortex.features.queue.service import QueueService

    _safety_net_shutdown = {"value": False}

    async def _should_shutdown() -> bool:
        """Return True once the lifespan signals safety-net loop shutdown."""
        return _safety_net_shutdown["value"]

    safety_net_task = asyncio.create_task(
        _cortex_reconcile_safety_net_loop(
            service=QueueService(),
            interval_seconds=settings.queue_recovery.cortex_reconcile_interval_seconds,
            should_shutdown=_should_shutdown,
        )
    )
    safety_net_task.add_done_callback(log_task_exception)

    # Chat-stuck sweeper (source recovery is owned by Neuron — audit fix #H1)
    chat_safety_task, _chat_safety_shutdown = _start_chat_recovery_loop(settings)

    # Health monitor
    health_eval_task, _health_shutdown, _h_adapter = _start_health_monitor(settings)

    logger.info(
        "cortex_api_ready",
        mode="full",
        port=settings.ports.web_ui_api,
        url=f"http://localhost:{settings.ports.web_ui_api}",
    )

    # A new container that will ask for the setup code shows it without being asked.
    await asyncio.to_thread(app.state.setup_gate.at_start)

    # Expose shutdown state on app.state so dispatch endpoints can guard
    # against new work during shutdown.
    _shutdown_state = CortexShutdownState()
    app.state.shutdown_state = _shutdown_state

    yield

    # Shutdown
    _shutdown_state.initiate()
    logger.info(
        "cortex_api_shutting_down",
        mode="full",
        grace_seconds=shutdown_in_use(settings.shutdown).cortex_shutdown_grace_seconds,
    )

    _safety_net_shutdown["value"] = True
    safety_net_task.cancel()
    with suppress(asyncio.CancelledError):
        await safety_net_task

    _chat_safety_shutdown["value"] = True
    chat_safety_task.cancel()
    with suppress(asyncio.CancelledError):
        await chat_safety_task

    _health_shutdown["value"] = True
    if health_eval_task is not None:
        health_eval_task.cancel()
        with suppress(asyncio.CancelledError):
            await health_eval_task
    if _h_adapter is not None:
        with suppress(Exception):
            _h_adapter.disconnect()

    backup_task.cancel()
    with suppress(asyncio.CancelledError):
        await backup_task

    import contextlib

    with contextlib.suppress(Exception):
        await mcp_manager.stop()

    from chaoscypher_core.queue import queue_client

    await queue_client.disconnect()
    logger.info("queue_client_disconnected")
