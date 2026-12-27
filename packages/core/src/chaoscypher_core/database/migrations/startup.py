# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tier-aware self-healing migration runner invoked from init_database.

On startup we take a verified backup (gated by a free-disk preflight)
and then apply pending migrations under a cross-process lock, routing by
CC_TIER and by the ``auto_apply_destructive`` setting:

- ``auto_apply_destructive`` true (default): apply ALL pending migrations
  to head — SAFE_AUTO, NEEDS_CONFIRMATION, and MANUAL alike — so routine
  updates "just work" for MCP / web users without operator action. A
  data-changing upgrade is recorded in ``chaoscypher_upgrade_state``
  (``last_applied`` + ``data_changing``) so it can still be rolled back
  and surfaced afterwards.
- ``auto_apply_destructive`` false: apply SAFE_AUTO + NEEDS_CONFIRMATION
  up to — but not including — the first MANUAL migration, then write the
  blocked_on list so cortex + worker stay in maintenance mode until the
  operator clicks Apply in the UI (or runs ``chaoscypher db migrate
  apply``). If the backup can't be taken safely (disk), we block without
  applying anything.

Whatever ``auto_apply_destructive`` says, a migration that holds itself (its
``cc_hold_preview`` lists changes to the data, see ``tiers.py``) is not applied:
the run applies what comes before it, then blocks on it and everything after it
until the owner confirms. This is stronger than the ``manual`` gate by design,
and fires only when the preview lists changes.

A database a person put back to before an upgrade (a rollback, or an old backup
restored) is not upgraded either: the run blocks, saying so, until the older version
opens it or the person applies the upgrade (:func:`restoring`).

A database with no schema yet is not upgraded at all: a new one, or one whose
first build did not finish (tables, no version row, no rows), is built straight
to head with no backup and no upgrade record, so no surface offers a notice or a
rollback (:func:`build_if_new`, which the explicit apply takes too, under the
same lock).
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

import structlog

from chaoscypher_core.database.backup import backup_database, free_space_ok
from chaoscypher_core.database.migrations.gate import restore_mark
from chaoscypher_core.database.migrations.runner import (
    FIRST_BUILD_STARTS,
    SchemaStart,
    drop_unfinished_schema,
    ensure_stamped,
    pending_revisions,
    schema_start,
    upgrade_to,
    upgrade_to_head,
)
from chaoscypher_core.database.migrations.state import (
    PUT_BACK_MESSAGE,
    clear_upgrade_state,
    describe_apply_failure,
    get_upgrade_state,
    read_record,
    record_successful_upgrade,
    set_upgrade_state,
)
from chaoscypher_core.database.migrations.tiers import (
    MigrationInfo,
    MigrationTier,
    hold_preview,
    preview_error,
    read_migration_info,
)
from chaoscypher_core.exceptions import OperationError, UnsupportedDatabaseLineageError
from chaoscypher_core.utils.filelock import database_lock_path, held_lock
from chaoscypher_core.utils.secure_write import atomic_secret_write


if TYPE_CHECKING:
    from pathlib import Path


logger = structlog.get_logger(__name__)


def _plan_apply(
    infos: list[MigrationInfo],
    *,
    auto_apply_destructive: bool,
    held: frozenset[str] = frozenset(),
) -> tuple[list[str], list[str]]:
    """Split ordered pending migrations into (to_apply, blocked).

    ``infos`` is in Alembic apply order. The first migration that is in
    ``held`` (its preview lists changes to the data), or is ``manual`` while
    ``auto_apply_destructive`` is False, blocks itself and everything after it
    (linear history can't skip it); everything before it applies. A hold blocks
    whatever ``auto_apply_destructive`` says; with the flag True and nothing
    held, everything is applied.
    """
    for i, info in enumerate(infos):
        gated = info.tier is MigrationTier.MANUAL and not auto_apply_destructive
        if info.revision in held or gated:
            return [earlier.revision for earlier in infos[:i]], [
                later.revision for later in infos[i:]
            ]
    return [info.revision for info in infos], []


def _resolve_auto_apply_destructive(value: bool | None) -> bool:
    """Resolve the auto-apply flag.

    The explicit ``value`` is authoritative — every Engine-driven caller
    passes ``settings.migrations.auto_apply_destructive``. When ``None``
    (entry points that pre-date settings threading — bootstrap/CLI/MCP), it
    falls back to the ``MigrationsSettings`` group default, which honours the
    ``CHAOSCYPHER_AUTO_APPLY_DESTRUCTIVE`` env override. This deliberately
    does NOT consult any settings singleton.
    """
    if value is not None:
        return value
    from chaoscypher_core.settings import MigrationsSettings

    return MigrationsSettings().auto_apply_destructive


def run_startup_migrations(
    db_path: Path,
    *,
    auto_apply_destructive: bool | None = None,
) -> None:
    """Run migrations at startup, routing by tier under a cross-process lock.

    Default (resolved to True from settings): apply ALL pending to head after
    a verified backup. When False: apply safe/data-changing migrations up to
    the first ``manual`` one, then block. Either way a migration whose preview
    lists changes to the data holds: the run stops before it and blocks. If the
    backup can't be taken safely (disk), block without applying; when nothing
    applies before the block, no backup is taken. A database with no schema yet
    skips the gate: built straight to head, no backup, no record
    (:func:`build_if_new`).

    Args:
        db_path: Path to the SQLite database.
        auto_apply_destructive: Override the settings default (mainly tests).
    """
    apply_destructive = _resolve_auto_apply_destructive(auto_apply_destructive)
    with upgrade_lock(db_path):
        # Everything is read under the lock: another process may have
        # applied while we waited.
        _migrate(db_path, apply_destructive=apply_destructive)


@contextmanager
def upgrade_lock(db_path: Path) -> Iterator[None]:
    """Hold the database's cross-process upgrade lock for one build or upgrade.

    Not re-entrant: ``flock`` locks one open file description, so a second take in
    this process waits on the first. The startup run and ``UpgradeService.apply``
    each take it once, at their top.

    A first build holds it as an upgrade does: two processes opening a database
    that does not exist yet would otherwise both build its schema, and the second
    fails on a table the first made.

    The lock file is never deleted (:func:`held_lock` says why). It sits beside
    the database file the path really leads to, whose folder may not exist yet
    (``chaoscypher mcp --database NEW`` migrates before any engine makes it).

    Waiting is logged as a warning: a stdio server and the CLI show nothing
    below it, and one waiting on another process's migration looked hung.
    """
    lock_path = database_lock_path(db_path, f"{db_path.resolve().name}.upgrade.lock")
    with held_lock(
        lock_path,
        on_wait=lambda: logger.warning("startup_migrations_waiting_for_lock", db=str(db_path)),
    ):
        yield


def build_if_new(db_path: Path) -> bool:
    """Build a new or unfinished database to head, quietly; else False. Hold :func:`upgrade_lock`.

    A first build is not an upgrade. There is nothing to back up, so no backup is
    taken, and the upgrade record is cleared, not written: no post-upgrade notice,
    no rollback, nothing for MCP ``upgrade_status`` to report. Every tier goes, the
    gated ones included, since they change data and a new database has none.

    An unfinished first build (see :attr:`SchemaStart.UNFINISHED`) holds no rows, so
    its tables are dropped and it is built again from nothing; stamping it at the
    baseline instead would make finishing it look like a data-changing upgrade, and
    fail outright when the baseline itself was cut short. When a row arrives before
    the drop takes its write lock, nothing is dropped and this returns False: the
    caller upgrades it as the unversioned install it now is. A search index opened on
    it keeps its feed from ``document_chunks``: the rebuild drops those triggers with
    the table, and they are put back.

    The explicit apply (``chaoscypher upgrade``, ``db migrate apply``, the Maintenance
    page, MCP ``apply_upgrade``) takes this first too, so applying to a new database
    builds it exactly as opening it would.
    """
    start = schema_start(db_path)
    if start not in FIRST_BUILD_STARTS:
        return False
    if start is SchemaStart.UNFINISHED and not drop_unfinished_schema(db_path):
        return False
    logger.info("startup_migrations_fresh_install", pending=pending_revisions(db_path))
    upgrade_to_head(db_path)
    if start is SchemaStart.UNFINISHED:
        _restore_search_feed(db_path)
    clear_upgrade_state(db_path)
    return True


def _restore_search_feed(db_path: Path) -> None:
    """Put back the chunk index's triggers on ``document_chunks`` after a rebuild dropped it."""
    from chaoscypher_core.adapters.sqlite.engine import get_engine
    from chaoscypher_core.adapters.sqlite.repos.search import install_chunk_source_triggers

    with get_engine(db_path).begin() as conn:
        install_chunk_source_triggers(conn)


def settle_nothing_pending(db_path: Path) -> None:
    """Nothing is pending: clear a stale block, keep everything else.

    A block (``ready`` false) waits on migrations; with none pending it is stale
    (they were applied elsewhere) and would hold the app in maintenance for nothing.
    A ready record is left as it is: it may be the post-upgrade record another
    process has just written (``last_applied``, ``last_backup``), which the notice
    and the rollback read. Only a run that built the database itself clears that.
    """
    if not get_upgrade_state(db_path).ready:
        clear_upgrade_state(db_path)


@contextmanager
def restoring(db_path: Path) -> Iterator[None]:
    """Restore a backup over ``db_path`` inside this; then block if it is of an older version.

    Applying what is pending would undo the restore at the next start, so a database
    behind this version's migrations stays blocked until a person chooses. Holds
    :func:`upgrade_lock`, so no start upgrades the database in between.

    The mark holds the revision and the upgrade record from before. Whoever finds it (this
    process after an error, or the next start after a kill) compares: unchanged, the
    restore never happened and the record stays, with its reason and its rollback; changed,
    it did, and the block is written.
    """
    with upgrade_lock(db_path):
        # Damaged since an earlier restore was cut short: this one is the way out, and
        # that one's mark still tells what the database was before both.
        with contextlib.suppress(OperationError):
            settle_interrupted_restore(db_path)
        if not restore_mark(db_path).exists():
            atomic_secret_write(restore_mark(db_path), json.dumps(read_record(db_path)))
        try:
            yield
        except BaseException:
            # An error can also come after the copy is in place.
            try:
                settle_interrupted_restore(db_path)
            except Exception as exc:  # the mark stays, and the next start settles it
                logger.warning("restore_not_settled", error_type=type(exc).__name__)
            raise
        # Raises: the mark stays, and the next start blocks.
        _settle_restored(db_path)
        restore_mark(db_path).unlink(missing_ok=True)


def settle_interrupted_restore(db_path: Path) -> None:
    """Finish or forget a restore that was cut short. Hold :func:`upgrade_lock`.

    Raises:
        OperationError: If the database was readable before the restore and is not now
            (a passing lock is enough). The mark stays, and the next start asks again.
    """
    mark = restore_mark(db_path)
    if not mark.exists():
        return
    if _was_restored(db_path):
        _settle_restored(db_path)
    mark.unlink(missing_ok=True)


def _was_restored(db_path: Path) -> bool:
    """Whether the marked restore replaced the database, by its revision and record."""
    after = read_record(db_path)
    try:
        before = json.loads(restore_mark(db_path).read_text(encoding="utf-8"))
    except ValueError:
        before = {}  # cut short by a power failure: block rather than upgrade
    if after is None and before is not None:
        msg = (
            "A restore of this database was cut short, and the database cannot be read "
            "right now. Nothing was changed. Try again; if it stays like this, restore a backup."
        )
        raise OperationError(msg, operation="backup_restore")
    return bool(before != after)  # both None: still the unreadable file it was for


def _settle_restored(db_path: Path) -> None:
    """Block a restored database that is behind this version; clear a stale block of its own."""
    if schema_start(db_path) in FIRST_BUILD_STARTS:
        return
    try:
        ensure_stamped(db_path)
    except UnsupportedDatabaseLineageError:
        # A newer version's backup: the next start names it. The data is restored.
        logger.warning("restored_backup_of_an_unknown_version", db=str(db_path))
        return
    pending = pending_revisions(db_path)
    if pending:
        _block_until_chosen(db_path, pending)
    else:
        settle_nothing_pending(db_path)


def _block_until_chosen(db_path: Path, pending: list[str]) -> None:
    """Record the block of a database that was put back to before ``pending``."""
    logger.warning("startup_migrations_wait_after_restore", pending=pending)
    state = get_upgrade_state(db_path)
    set_upgrade_state(
        db_path,
        ready=False,
        blocked_on=pending,
        # Only a backup an apply took from this very state: one recorded inside the
        # restored file belongs to an upgrade that is not in it any more.
        last_backup=state.last_backup if state.put_back else None,
        message=PUT_BACK_MESSAGE,
        put_back=True,
    )


def _migrate(db_path: Path, *, apply_destructive: bool) -> None:
    """The startup run itself, under the upgrade lock: a first build, nothing pending, or gated."""
    # Before anything else writes: it compares the record with the one before a restore.
    settle_interrupted_restore(db_path)
    if build_if_new(db_path):
        return
    ensure_stamped(db_path)
    pending = pending_revisions(db_path)
    if not pending:
        settle_nothing_pending(db_path)
        return
    if get_upgrade_state(db_path).put_back:
        _block_until_chosen(db_path, pending)
        return
    _run_locked(db_path, pending, apply_destructive=apply_destructive)


def _record_apply_failure(
    db_path: Path,
    *,
    original_pending: list[str],
    backup_str: str | None,
    exc: Exception,
) -> None:
    """Record an honest blocked state after a startup migration fails to apply.

    A failed upgrade is an operational state, not a crash. Every surface
    (Cortex maintenance page, MCP maintenance server, ``chaoscypher db
    migrate status``) reads the upgrade-state row, so recording the real
    reason here — instead of letting the exception propagate and hard-crash
    the boot before a maintenance response can be served — is what keeps the
    failure visible and actionable.
    """
    try:
        remaining = pending_revisions(db_path) or original_pending
    except Exception:  # state read is best-effort
        remaining = original_pending

    # Record the honest state FIRST — this is the durable, must-happen action
    # that lets every surface degrade to maintenance instead of crashing.
    set_upgrade_state(
        db_path,
        ready=False,
        blocked_on=remaining,
        last_backup=backup_str,
        message=describe_apply_failure(exc, last_backup=backup_str),
    )

    # Logging is best-effort and MUST NOT turn a gated failure back into a
    # crash — e.g. a console whose encoding can't render the traceback (a
    # real cp1252 Windows case) would otherwise re-raise out of the gate.
    try:
        logger.error(
            "startup_migrations_apply_failed",
            blocked_on=remaining,
            backup=backup_str,
            error_type=type(exc).__name__,
        )
        logger.debug("startup_migrations_apply_failed_traceback", exc_info=exc)
    except Exception:  # never let logging crash the gate
        pass


def _blocked_message(
    blocked: list[str], infos: list[MigrationInfo], holds: dict[str, list[str]]
) -> str:
    """The blocked state's message: a held migration names itself and counts its changes."""
    first = blocked[0]
    lines = holds.get(first)
    if not lines:
        return (
            f"{len(blocked)} migration(s) need confirmation before the "
            f"app can finish upgrading. See the upgrade page for details."
        )
    description = next(info.description for info in infos if info.revision == first)
    return (
        f"Migration {first} needs your confirmation: {description}. "
        f"Review the {len(lines)} change(s) it lists, then apply it from the upgrade "
        'page or with "chaoscypher db migrate apply".'
    )


def _previews(
    db_path: Path, infos: list[MigrationInfo], pending: list[str]
) -> dict[str, list[str]] | None:
    """Each held-capable migration's preview lines, read before any backup or apply.

    A preview that fails records a blocked state saying so, with nothing applied and
    no backup taken, and returns None: it gates, never crashes the boot.
    """
    holds: dict[str, list[str]] = {}
    for info in infos:
        if not info.has_hold:
            continue
        try:
            holds[info.revision] = hold_preview(info.revision, db_path)
        except Exception as exc:  # a failing preview must gate, never crash the boot
            logger.warning(
                "startup_migrations_preview_failed",
                revision=info.revision,
                error_type=type(exc).__name__,
            )
            set_upgrade_state(
                db_path,
                ready=False,
                blocked_on=pending,
                last_backup=None,
                message=(
                    f"Migration {info.revision} could not list its changes: "
                    f"{preview_error(exc)}; nothing was applied."
                ),
            )
            return None
    return holds


def _record_blocked(
    db_path: Path,
    *,
    infos: list[MigrationInfo],
    holds: dict[str, list[str]],
    to_apply: list[str],
    blocked: list[str],
    backup_str: str | None,
) -> None:
    """Record the run stopping at ``blocked[0]``, after applying ``to_apply`` (maybe none)."""
    logger.warning(
        "startup_migrations_partial_then_blocked",
        applied=to_apply,
        blocked_on=blocked,
        backup=backup_str,
    )
    set_upgrade_state(
        db_path,
        ready=False,
        blocked_on=blocked,
        last_backup=backup_str,
        message=_blocked_message(blocked, infos, holds),
        last_applied=to_apply,
        data_changing=any(
            info.tier is not MigrationTier.SAFE_AUTO for info in infos[: len(to_apply)]
        ),
    )


def _run_locked(
    db_path: Path, pending: list[str], *, apply_destructive: bool
) -> None:
    infos: list[MigrationInfo] = [read_migration_info(rev) for rev in pending]
    holds = _previews(db_path, infos, pending)
    if holds is None:
        return
    held = frozenset(revision for revision, lines in holds.items() if lines)
    to_apply, blocked = _plan_apply(
        infos, auto_apply_destructive=apply_destructive, held=held
    )

    # Nothing applies before the block: take no backup. A held database would
    # otherwise add a full copy on every boot, and none is ever pruned; the
    # explicit apply takes its own when the state records none.
    if not to_apply:
        _record_blocked(
            db_path, infos=infos, holds=holds, to_apply=[], blocked=blocked, backup_str=None
        )
        return

    # We always back up before touching data — gate on free space first.
    if not free_space_ok(db_path):
        logger.warning("startup_migrations_blocked_no_space", pending=pending)
        set_upgrade_state(
            db_path,
            ready=False,
            blocked_on=pending,
            last_backup=None,
            message=(
                "Not enough free disk space to back up the database before "
                "upgrading. Free up space and restart, or apply manually."
            ),
        )
        return

    # Back up, then apply. A failure here (e.g. the live schema is ahead of
    # its recorded stamp after an interrupted upgrade, so a migration re-adds
    # an existing column) must gate, not crash: record the real reason and
    # return so every surface degrades to maintenance mode.
    backup_str: str | None = None
    try:
        backup = backup_database(db_path, label=f"pre-{pending[0]}")
        backup_str = str(backup.backup_path)

        if to_apply == pending:
            upgrade_to_head(db_path)
        else:
            upgrade_to(db_path, to_apply[-1])
    except Exception as exc:  # any apply failure must gate, never crash the boot
        _record_apply_failure(
            db_path, original_pending=pending, backup_str=backup_str, exc=exc
        )
        return

    if blocked:
        _record_blocked(
            db_path,
            infos=infos,
            holds=holds,
            to_apply=to_apply,
            blocked=blocked,
            backup_str=backup_str,
        )
        return

    data_changing = any(info.tier is not MigrationTier.SAFE_AUTO for info in infos)
    logger.info("startup_migrations_applied", applied=to_apply, backup=backup_str)
    if data_changing:
        record_successful_upgrade(
            db_path, applied=to_apply, last_backup=backup_str, data_changing=True
        )
    else:
        clear_upgrade_state(db_path)


__all__ = [
    "build_if_new",
    "restoring",
    "run_startup_migrations",
    "settle_interrupted_restore",
    "settle_nothing_pending",
    "upgrade_lock",
]
