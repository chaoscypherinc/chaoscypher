# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Which database a queued task belongs to.

A task is queued for the database that was current at that moment. The user
may switch databases before a worker takes it, so ``current_database`` at run
time says nothing about the task: its own payload does.

* :func:`task_database_name` reads the name from the payload.
* :func:`settings_for_database` gives the settings with that name in place of
  the current one, for code that takes the name from its settings.
* :func:`cancel_database_tasks` stops the tasks of a database about to be deleted.

The worker's dispatcher (``queue/service.py``) uses the name to run each task
with handlers built on that database's file.
"""

from typing import TYPE_CHECKING, Any

from chaoscypher_core.exceptions import ValidationError


if TYPE_CHECKING:
    from collections.abc import Mapping

    from chaoscypher_core.app_config import Settings
    from chaoscypher_core.queue.client import QueueClient


__all__ = ["cancel_database_tasks", "settings_for_database", "task_database_name"]


def task_database_name(
    data: Mapping[str, Any] | None, metadata: Mapping[str, Any] | None
) -> str | None:
    """The database a task was queued for, or None when its payload names none.

    Enqueue sites put ``database_name`` in the metadata, the data, or both.

    Args:
        data: The task's data.
        metadata: The task's metadata.

    Returns:
        The name, not yet checked for safe characters or existence.

    Raises:
        ValidationError: If a name is not text, or the two places name
            different databases: a handler reads one of them, so half the
            task would run in the wrong database.
    """
    given = [(metadata or {}).get("database_name"), (data or {}).get("database_name")]
    names: set[str] = set()
    for name in given:
        if name is None or name == "":
            continue
        if not isinstance(name, str):
            msg = f"The task's database name must be text, not {type(name).__name__}"
            raise ValidationError(msg, field="database_name")
        names.add(name)
    if len(names) > 1:
        msg = f"The task names two databases: {' and '.join(sorted(map(repr, names)))}"
        raise ValidationError(msg, field="database_name")
    return names.pop() if names else None


def settings_for_database(settings: Settings, database_name: str | None) -> Settings:
    """``settings`` with ``current_database`` set to ``database_name``.

    Args:
        settings: The app settings.
        database_name: The database to name; None keeps the current one.

    Returns:
        A copy, or ``settings`` itself when nothing changes.
    """
    if not database_name or settings.current_database == database_name:
        return settings
    return settings.model_copy(update={"current_database": database_name})


async def cancel_database_tasks(client: QueueClient, database_name: str) -> int:
    """Cancel the queued and running tasks of one database, and only that one.

    ``QueueClient.cancel_by_metadata`` is not enough here: chat turns, extraction
    finalizers and graph snapshots name their database in the data alone. A task
    that names no database runs on the worker's current one, so it is left alone.

    A cancelled task that is already running goes on until its handler ends or
    looks at its cancel flag, and writes to the database until then.

    Args:
        client: The queue client.
        database_name: The database, matched exactly.

    Returns:
        How many of its tasks a worker is still on.

    Raises:
        QueueUnavailableError: The queue is not connected.
    """
    # A task that ended during the first pass may have queued its next step.
    for _ in range(2):
        if running := await _cancel_pass(client, database_name):
            return running
    return 0


async def _cancel_pass(client: QueueClient, database_name: str) -> int:
    """Cancel what one scan finds; count the tasks with a live worker heartbeat."""
    live: list[str] = []
    cancelled_running: list[str] = []
    async for task_id, task in client._iter_task_records():  # noqa: SLF001 - the shared task scan
        if not _is_task_of(task, database_name):
            continue
        if task.get("status") in {"queued", "running"}:
            live.append(task_id)
        elif task.get("status") == "cancelled" and task.get("started_at"):
            # Cancelled by an earlier call, its handler perhaps still at work.
            cancelled_running.append(task_id)
    await client.cancel_tasks_batch(live)
    # The heartbeat, not the status: a cancel writes the status at once.
    beating = [await client.heartbeat_exists(task_id) for task_id in live + cancelled_running]
    return sum(beating)


def _is_task_of(task: Mapping[str, Any], database_name: str) -> bool:
    """Whether the task names this database; one that names two never runs."""
    try:
        return task_database_name(task.get("data"), task.get("metadata")) == database_name
    except ValidationError:
        return False
