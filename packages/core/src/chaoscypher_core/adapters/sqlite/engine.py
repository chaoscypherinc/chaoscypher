# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Database engine management for ChaosCypher Knowledge Engine SQLite Adapter.

Provides SQLite database engine creation and management.

Engines are cached per database path *and file*: each cached engine remembers
the identity (device and inode) of the file its first connection opened, and a
path whose file was since deleted or replaced gets a fresh engine. Without
that, the pooled connections of the cached engine kept writing into the old,
unlinked file while the file on disk stayed empty (a clean ``compose build``
deletes the database folder the CLI's upgrade gate had just opened).

Whoever keeps an engine follows a replacement too: an idle connection to the old
file is dropped when it is next asked for, and a transaction that was writing when
the file went fails at its commit (``DatabaseReplacedError``).

NOTE: This is the engine version (framework-agnostic).
For backend-specific initialization and migrations, see backend/shared/database/init.py
"""

import contextlib
import re
import sqlite3
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import create_engine, event
from sqlalchemy.exc import DBAPIError, DisconnectionError
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.text_match import register_text_functions
from chaoscypher_core.exceptions import DatabaseReplacedError, ValidationError
from chaoscypher_core.utils.database_name import is_valid_database_name


if TYPE_CHECKING:
    from collections.abc import Mapping
    from sqlite3 import Connection as SQLite3Connection

    from sqlalchemy.engine import Connection, Engine, ExceptionContext
    from sqlalchemy.pool import ConnectionPoolEntry

    from chaoscypher_core.settings import DatabaseSettings

logger = structlog.get_logger(__name__)

# Engine cache (one database path → one engine)
_engines: dict[str, Engine] = {}

# What a WAL is cut back to once its commits are in the database file.
_WAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024

# Resolved path → ``(st_dev, st_ino)`` of the file the cached engine connected to.
# Recorded on the engine's first connection; guarded by ``_engines_lock``.
_identities: dict[str, tuple[int, int]] = {}

# Resolved path → the database settings in use when the cached engine was made.
_made_with: dict[str, DatabaseSettings] = {}
_engines_lock = threading.Lock()

_WRITE = re.compile(
    r"(?:\s|--[^\n]*\n|/\*.*?\*/)*(?:INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE | re.DOTALL
)
"""The statements the driver sends a BEGIN of its own before, as it recognises them."""


def begin_write(conn: Connection) -> None:
    """Open a transaction that holds the writer lock and knows the schema as it is now.

    Every write runs in one: the engine opens it before a transaction's first INSERT,
    UPDATE, DELETE or REPLACE (reads before that run outside any transaction), and a unit of
    work that reads first opens it itself (``SafeSession.write_locked``).

    Left to the driver, that BEGIN is a deferred one: it takes no lock, so the write itself
    has to, and SQLite waits for another writer (the busy timeout) only while the transaction
    has read nothing yet. A write can read before it asks for the lock. When a cached
    statement is compiled again (this connection renewed its statistics after another process
    changed the schema), SQLite opens the full-text tables its triggers name and reads their
    settings. If the lock was held elsewhere at that moment, or the other writer had just
    committed, the write failed at once with "database is locked" (SQLITE_BUSY,
    SQLITE_BUSY_SNAPSHOT), and the driver's transaction stayed open on that old read, so the
    session's next writes failed too: memories were not stored (2026-12-24).

    ``BEGIN IMMEDIATE`` waits for the lock, and one that fails leaves no transaction behind.
    The read after it makes SQLite notice a schema another process changed: otherwise the
    full-text table notices it while the write is being compiled, which then fails with
    "no such table". Nobody can change it again while the lock is held.

    A read that fails gives the lock back. So does a first write that fails and changed
    nothing (``_let_go_of_a_failed_first_write``).
    """
    conn.exec_driver_sql("BEGIN IMMEDIATE")
    try:
        conn.exec_driver_sql("SELECT 1 FROM sqlite_master LIMIT 1").first()
    except BaseException:
        _roll_back_driver(conn)
        raise


# Set while the statement running is the one the engine opened the transaction for: the
# driver's count of changed rows before it.
_OPENED_FOR_THIS_WRITE = "chaoscypher_opened_for_this_write"


def _roll_back_driver(conn: Connection) -> None:
    """End SQLite's transaction alone; the caller's own error is the one that is raised."""
    driver = conn.connection.driver_connection
    if driver is not None:
        with contextlib.suppress(sqlite3.Error):
            driver.rollback()


def _let_go_of_a_failed_first_write(context: ExceptionContext) -> None:
    """Roll back the transaction the engine opened for a write that failed and changed nothing.

    A write can fail before it runs (a missing table, a wrong number of values), and its
    caller may go on without a rollback: every other writer would wait for nothing. A
    transaction somebody else opened, or with rows changed in it, is its owner's to end.
    """
    conn = context.connection
    if conn is None:
        return
    changed = conn.info.pop(_OPENED_FOR_THIS_WRITE, None)
    driver = conn.connection.driver_connection
    if changed is not None and driver is not None and driver.total_changes == changed:
        _roll_back_driver(conn)


def get_db_path(
    database_name: str,
    data_dir: str = "/data",
    databases_subdir: str = "databases",
    app_db_filename: str = "app.db",
) -> Path:
    """Get the path to the database file for a given database name.

    The parameter defaults match the Docker container layout. Callers should
    prefer passing values from their settings (e.g., ``PathSettings``) rather
    than relying on these defaults.

    Args:
        database_name: Name of the database
        data_dir: Root data directory (default: /data for Docker compatibility)
        databases_subdir: Subdirectory for databases (default: databases)
        app_db_filename: Database filename (default: app.db)

    Returns:
        Path to database file

    Raises:
        ValidationError: If ``database_name`` contains characters outside
            ``[A-Za-z0-9_-]`` (path separators, ``..``, absolute paths, …),
            which would escape the databases directory when joined.

    """
    # Guarding at this sink covers every reader of caller-supplied names (e.g. task
    # metadata): ``get_engine`` makes the folder on first connect.
    if not is_valid_database_name(database_name):
        msg = f"Invalid database name: {database_name!r}"
        raise ValidationError(msg, field="database_name")
    return Path(data_dir) / databases_subdir / database_name / app_db_filename


def database_exists(db_path: Path) -> bool:
    """Check if database file exists.

    Args:
        db_path: Path to database file

    Returns:
        True if database file exists

    """
    return db_path.exists()


def get_engine(
    db_path: Path,
    echo: bool = False,
    connection_timeout: int | None = None,
    busy_timeout_ms: int | None = None,
    cache_size_kb: int | None = None,
) -> Engine:
    """Get or create SQLAlchemy engine for the specified database path.

    Engines are cached per database path *and file* for connection pooling.
    Settings parameters are only used on first call for a given path. A cached
    engine whose file was deleted or replaced since it first connected (a
    different device/inode, or no file at all) is disposed and a fresh engine
    is created, so writes never land in a file that is no longer on disk. An
    engine that never connected has no recorded file and is kept. So is an engine
    replaced that was made before the database settings in use changed (a command
    looks at the schema before it has read settings.yaml).

    Args:
        db_path: Path to SQLite database file
        echo: Enable SQL logging (default: False)
        connection_timeout: Seconds to wait for locks (default: the database settings in use)
        busy_timeout_ms: Milliseconds for busy_timeout PRAGMA (default: the same)
        cache_size_kb: Cache size in KB (default: the same)

    Returns:
        SQLAlchemy Engine instance

    """
    from chaoscypher_core.settings import database_settings_in_use

    defaults = database_settings_in_use()
    effective_timeout = (
        connection_timeout if connection_timeout is not None else defaults.connection_timeout_secs
    )
    effective_busy_ms = busy_timeout_ms if busy_timeout_ms is not None else defaults.busy_timeout_ms
    effective_cache_kb = cache_size_kb if cache_size_kb is not None else defaults.cache_size_kb

    # Normalize path for consistent caching
    db_path = Path(db_path).resolve()
    db_path_str = str(db_path)

    with _engines_lock:
        stale = _pop_engine_if_file_changed(db_path_str) or _pop_engine_if_settings_changed(
            db_path_str, defaults
        )
        if db_path_str not in _engines:
            # Ensure parent directory exists
            db_path.parent.mkdir(parents=True, exist_ok=True)

            # Create engine with SQLite-specific settings for concurrency
            # - check_same_thread=False: Allow connection sharing across threads
            # - timeout: Wait for locks before failing
            # - pool_size/max_overflow: High limits to avoid QueuePool exhaustion
            #   under concurrent requests (dashboard fires 4+ API calls at once,
            #   each creating multiple adapters)
            # - hide_parameters: a statement error names the statement, never its values
            #   (a node's label and properties can be a memory's words), in its text and so
            #   in every log of it
            engine = create_engine(
                f"sqlite:///{db_path}",
                connect_args={
                    "check_same_thread": False,
                    "timeout": effective_timeout,
                },
                pool_size=defaults.pool_size,
                max_overflow=defaults.max_overflow,
                pool_timeout=defaults.pool_timeout,
                echo=echo,
                hide_parameters=True,
            )

            # Enable WAL mode and other optimizations on every connection
            # WAL allows concurrent reads during writes (critical for multi-process)
            @event.listens_for(engine, "connect")
            def set_sqlite_pragma(
                dbapi_connection: SQLite3Connection, connection_record: ConnectionPoolEntry
            ) -> None:
                # First, while the path still names the file just opened: the statements
                # below can wait for a writer, and the file be replaced meanwhile.
                opened = _file_identity(db_path_str)
                connection_record.info[_OPENED_FILE] = opened

                # Load sqlite-vec extension for vector search
                import sqlite_vec  # type: ignore[import-untyped]

                dbapi_connection.enable_load_extension(True)
                sqlite_vec.load(dbapi_connection)
                dbapi_connection.enable_load_extension(False)
                register_text_functions(dbapi_connection)

                cursor = dbapi_connection.cursor()
                try:
                    # WAL mode: Allows concurrent reads during writes
                    cursor.execute("PRAGMA journal_mode=WAL")
                    # Synchronous NORMAL: Good balance of safety and speed
                    cursor.execute("PRAGMA synchronous=NORMAL")
                    # Increase cache size (negative = KB)
                    cursor.execute(f"PRAGMA cache_size=-{effective_cache_kb}")
                    # Zero what a delete or an update frees: without it a deleted
                    # row's text stays readable in the file's free pages.
                    cursor.execute("PRAGMA secure_delete=ON")
                    # Enable foreign keys
                    cursor.execute("PRAGMA foreign_keys=ON")
                    # Busy timeout: Wait for locks instead of failing immediately
                    # This is critical for multi-process writes (Cortex + Neuron workers)
                    cursor.execute(f"PRAGMA busy_timeout={effective_busy_ms}")
                    # A restore or a bulk write grows the WAL to its own size; SQLite
                    # reuses it but never shrinks it without a limit.
                    cursor.execute(f"PRAGMA journal_size_limit={_WAL_SIZE_LIMIT_BYTES}")
                    _optimize_on_open(cursor)
                finally:
                    cursor.close()
                _record_file_identity(db_path_str, engine, opened)

            # The one place every write passes, whichever session or connection sends it.
            @event.listens_for(engine, "before_cursor_execute")
            def lock_before_the_first_write(
                conn: Connection, _cursor: object, statement: str, *_: object
            ) -> None:
                conn.info.pop(_OPENED_FOR_THIS_WRITE, None)
                if not _has_open_transaction(conn) and _WRITE.match(statement):
                    begin_write(conn)
                    driver = conn.connection.driver_connection
                    conn.info[_OPENED_FOR_THIS_WRITE] = driver.total_changes  # type: ignore[union-attr]

            event.listen(engine, "handle_error", _let_go_of_a_failed_first_write)

            # A holder keeps the engine it was given (the worker's search index, an
            # adapter) and never comes back to this cache, so the cache replacing the
            # engine does not reach it: its idle connections would go on reading and
            # writing a file that was deleted or replaced.
            @event.listens_for(engine, "checkout")
            def refuse_replaced_file(
                _dbapi_connection: SQLite3Connection,
                connection_record: ConnectionPoolEntry,
                _connection_proxy: object,
            ) -> None:
                if _was_replaced(connection_record.info, db_path_str):
                    msg = "the database file was replaced"
                    raise DisconnectionError(msg)  # the pool opens a new connection

            # A connection already out when the file went is past that check. Its commit
            # would succeed, into a file nobody can open again.
            @event.listens_for(engine, "commit")
            def refuse_lost_commit(conn: Connection) -> None:
                if _has_open_transaction(conn) and _is_on_replaced_file(conn):
                    logger.warning("database_commit_refused_file_replaced", db_path=db_path_str)
                    raise DatabaseReplacedError

            _engines[db_path_str] = engine
            _made_with[db_path_str] = defaults
            logger.info("database_engine_created", db_path=db_path_str, wal_mode=True)

        cached = _engines[db_path_str]
    # Disposed outside the lock, as ``evict_engine`` does: a slow pool teardown
    # must not hold up every other caller of the cache.
    if stale is not None:
        _dispose_quietly(stale, db_path_str)
    return cached


# ``_file_identity`` result when the file's identity cannot be read (an unreadable
# folder): not known to have changed, so the cached engine is kept.
_UNKNOWN_IDENTITY = "unknown"

# Where a pooled connection keeps the identity of the file it opened.
_OPENED_FILE = "chaoscypher_opened_file"


def _file_identity(db_path_str: str) -> tuple[int, int] | None | str:
    """``(st_dev, st_ino)`` of the file at the path, None when there is none.

    ``_UNKNOWN_IDENTITY`` when the stat fails for any other reason (a permission
    error): that is logged at debug with its errno and never read as "changed".
    """
    try:
        stat = Path(db_path_str).stat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.debug("database_engine_identity_unknown", db_path=db_path_str, errno=exc.errno)
        return _UNKNOWN_IDENTITY
    return (stat.st_dev, stat.st_ino)


def _was_replaced(connection_info: Mapping[Any, Any], db_path_str: str) -> bool:
    """Whether the path no longer names the file a pooled connection opened."""
    opened = connection_info.get(_OPENED_FILE)
    now = _file_identity(db_path_str)
    return opened not in (now, None) and _UNKNOWN_IDENTITY not in (opened, now)


def _has_open_transaction(conn: Connection) -> bool:
    """Whether SQLite holds a transaction open: the driver begins one at the first write."""
    driver = conn.connection.driver_connection
    return driver is not None and bool(driver.in_transaction)


def _is_on_replaced_file(conn: Connection) -> bool:
    """Whether a connection in use is on a file since replaced or deleted."""
    return _was_replaced(conn.connection.info, conn.engine.url.database or "")


def only_reads_replaced_file(conn: Connection) -> bool:
    """Whether a connection reads a file since replaced, and has nothing uncommitted to lose."""
    return _is_on_replaced_file(conn) and not _has_open_transaction(conn)


def is_same_database(one: Any, other: Any) -> bool:
    """Whether two engines are of one database file.

    Not whether they are one engine: the cache makes a new one when the file is
    replaced or the settings change, while a holder keeps the old one, which follows.
    """
    if one is other:
        return True
    paths = [getattr(getattr(engine, "url", None), "database", None) for engine in (one, other)]
    return isinstance(paths[0], str) and paths[0] == paths[1] and paths[0] != ":memory:"


def _record_file_identity(
    db_path_str: str, engine: Engine, identity: tuple[int, int] | None | str
) -> None:
    """Remember which file the cached engine for this path opened (first connection only).

    Only the engine the cache currently holds for the path records: a connection
    opened late by an engine already replaced must not vouch for the new file.
    """
    if not isinstance(identity, tuple):
        return
    with _engines_lock:
        if _engines.get(db_path_str) is engine:
            _identities.setdefault(db_path_str, identity)


def _pop_engine_if_file_changed(db_path_str: str) -> Engine | None:
    """Uncache the engine whose file was deleted or replaced; the caller disposes it.

    Caller holds the lock. An engine with no recorded identity never connected,
    so it holds no handle on any file and is kept; so is one whose file's
    identity cannot be read right now.
    """
    recorded = _identities.get(db_path_str)
    if recorded is None or db_path_str not in _engines:
        return None
    current = _file_identity(db_path_str)
    if current in (recorded, _UNKNOWN_IDENTITY):
        return None
    engine = _engines.pop(db_path_str)
    _identities.pop(db_path_str, None)
    logger.info(
        "database_engine_file_changed",
        db_path=db_path_str,
        reason="missing" if current is None else "replaced",
    )
    return engine


def _pop_engine_if_settings_changed(db_path_str: str, in_use: DatabaseSettings) -> Engine | None:
    """Uncache the engine made with other database settings; the caller disposes it.

    Caller holds the lock. Whoever holds the engine can go on using it.
    """
    if db_path_str not in _engines or _made_with.get(db_path_str, in_use) == in_use:
        return None
    engine = _engines.pop(db_path_str)
    _identities.pop(db_path_str, None)
    logger.info("database_engine_settings_changed", db_path=db_path_str)
    return engine


def _dispose_quietly(engine: Engine, db_path_str: str) -> None:
    """Dispose an engine already uncached: a failure must not stop the caller."""
    try:
        engine.dispose()
    except Exception:
        logger.exception("database_engine_dispose_failed", db_path=db_path_str)


_OPTIMIZE = "PRAGMA optimize=0x10012"
"""Analyze (0x02), over every table (0x10000), with a bounded ``analysis_limit`` (0x10).

Without the last bit a table is read whole, and the write lock is held meanwhile.
"""


def _optimize_on_open(cursor: Any) -> None:
    """Give the query planner statistics: :data:`_OPTIMIZE` on every new connection.

    No code ever ran ``ANALYZE``, so the planner guessed: a source-scoped
    graph listing (``source_visibility.attested_by``) scanned every node of
    the database instead of reading the scope through the membership index
    (24.7 ms against 1.9 ms at 200k nodes, #795). SQLite's recommended open-time
    form: it analyzes only tables whose statistics are missing or stale, with
    a bounded ``analysis_limit``, and is a no-op after that. A connection that
    cannot write the statistics (read-only, locked past the busy timeout) is
    still a working connection, so a failure is logged, never raised.
    """
    try:
        cursor.execute(_OPTIMIZE)
    except sqlite3.Error as exc:
        logger.warning("sqlite_optimize_on_open_failed", error=str(exc))


def refresh_statistics(conn: Connection) -> None:
    """Renew the planner's statistics on ``conn`` where a table outgrew them; never waits for a lock.

    :func:`_optimize_on_open` measures the tables once per connection. A bulk
    import into a running server then leaves the planner reading a table of
    thousands of rows as one of two, and it scans: a keyword search scoped to
    5,000 memories took 8.6 s against 0.14 s unscoped. With nothing to renew
    this costs about 0.1 ms. Held off by another writer it gives up at once,
    and the next call tries again.
    """
    waits = conn.exec_driver_sql("PRAGMA busy_timeout").scalar()
    conn.exec_driver_sql("PRAGMA busy_timeout=0")
    try:
        conn.exec_driver_sql(_OPTIMIZE)
    except DBAPIError as exc:
        logger.debug("sqlite_statistics_not_renewed", error_type=type(exc.orig).__name__)
    finally:
        conn.exec_driver_sql(f"PRAGMA busy_timeout={int(waits or 0)}")


def evict_engine(db_path: Path) -> None:
    """Dispose and remove a cached engine for the given database path.

    Args:
        db_path: Path to the SQLite database file.

    """
    db_path_str = str(Path(db_path).resolve())
    with _engines_lock:
        engine = _engines.pop(db_path_str, None)
        _identities.pop(db_path_str, None)
    if engine is not None:
        engine.dispose()
        logger.info("database_engine_evicted", db_path=db_path_str)


def evict_engines_under(directory: Path) -> int:
    """Dispose and uncache every engine whose database file lies inside ``directory``.

    Called before a database folder is deleted (``remove_database_dir``), so no
    pooled connection is left open on a file that is about to go: on Windows an
    open file cannot be deleted, and elsewhere its handles would linger on the
    deleted inode. Engines are popped under the lock and disposed after it.

    Returns:
        How many engines were evicted.
    """
    root = Path(directory).resolve()
    with _engines_lock:
        doomed = [
            (db_path_str, _engines.pop(db_path_str))
            for db_path_str in list(_engines)
            if Path(db_path_str).is_relative_to(root)
        ]
        for db_path_str, _engine in doomed:
            _identities.pop(db_path_str, None)
    for db_path_str, engine in doomed:
        _dispose_quietly(engine, db_path_str)
        logger.info("database_engine_evicted", db_path=db_path_str)
    return len(doomed)


def dispose_all_engines() -> None:
    """Dispose and remove all cached database engines.

    Iterates over every cached engine, disposes its connection pool,
    and clears the cache. Useful when restoring a backup or resetting
    databases so that subsequent operations create fresh connections.
    """
    with _engines_lock:
        for db_path_str, engine in list(_engines.items()):
            # One failing dispose must not abort the loop: the remaining
            # engines would stay cached (and their stale pooled connections
            # alive) while the caller believes the cache is empty.
            try:
                engine.dispose()
                logger.info("database_engine_disposed", db_path=db_path_str)
            except Exception:
                logger.exception("database_engine_dispose_failed", db_path=db_path_str)
        _engines.clear()
        _identities.clear()


def initialize_database(
    database_name: str,
    data_dir: str = "/data",
    databases_subdir: str = "databases",
    app_db_filename: str = "app.db",
    *,
    run_migrations: bool = True,
) -> None:
    """Initialize SQLite database: create tables from SQLModel, then apply schema updates.

    Args:
        database_name: Name of the database to initialize.
        data_dir: Root data directory (default: /data for Docker compatibility).
        databases_subdir: Subdirectory for databases.
        app_db_filename: Database filename.
        run_migrations: Run reflective schema updates after create_all (default: True).
    """
    logger.info("database_initialization_started", database_name=database_name, data_dir=data_dir)

    db_path = get_db_path(database_name, data_dir, databases_subdir, app_db_filename)
    engine = get_engine(db_path)

    SQLModel.metadata.create_all(engine, checkfirst=True)
    logger.info("database_tables_created", database_name=database_name, db_path=str(db_path))

    if run_migrations:
        apply_schema_updates(engine)

    logger.info(
        "database_initialization_completed", database_name=database_name, db_path=str(db_path)
    )


def apply_schema_updates(engine: Engine) -> None:
    """Post-create-all housekeeping: idempotent data backfills + drift logger.

    The column-adding reflective migrator that used to live here was
    retired in favor of the Alembic migration framework. Every
    column/table/constraint change now ships as an Alembic migration
    file — see ``packages/core/src/chaoscypher_core/database/migrations/``.

    What survives from the reflective era:

    - Idempotent data backfills for legacy DBs that pre-date certain
      columns being populated (group_index, template visuals).
    - CREATE INDEX IF NOT EXISTS statements for indexes that predate the
      baseline migration. On fresh DBs built by Alembic these are no-ops
      because the index is already in the baseline.
    - The constraint-drift logger, which now doubles as a CI signal via
      the autogenerate-diff test in
      ``tests/unit/database/migrations/test_no_undeclared_changes.py``.

    File-lock scope stays the same as before so concurrent workers
    don't race into overlapping backfills.
    """
    from sqlalchemy import inspect, text

    db_url = str(engine.url)
    lock_handle = None
    db_path_str = db_url.removeprefix("sqlite:///")
    if db_url.startswith("sqlite:///") and db_path_str and db_path_str != ":memory:":
        db_file = Path(db_path_str)
        lock_path = db_file.with_suffix(db_file.suffix + ".schema.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_handle = open(lock_path, "w", encoding="utf-8")  # noqa: SIM115
        try:
            from chaoscypher_core.utils.filelock import lock_file

            lock_file(lock_handle, blocking=True)
        except ImportError:
            lock_handle.close()
            lock_handle = None

    try:
        inspector = inspect(engine)

        with engine.connect() as conn:
            # Backfill group_index from chunk_metadata JSON for existing chunks.
            # Pre-dates the explicit column; kept as a one-off idempotent fix for
            # any DB that was populated before the column was added to the model.
            if "document_chunks" in inspector.get_table_names():
                try:
                    result = conn.execute(
                        text("""
                            UPDATE document_chunks
                            SET group_index = json_extract(chunk_metadata, '$.hierarchical_group.group_index')
                            WHERE chunk_metadata IS NOT NULL
                            AND group_index IS NULL
                            AND json_extract(chunk_metadata, '$.hierarchical_group.group_index') IS NOT NULL
                        """)
                    )
                    if result.rowcount:
                        conn.commit()
                        logger.info("group_index_backfilled", rows=result.rowcount)
                except Exception as e:
                    logger.debug("group_index_backfill_skipped", reason=str(e))

            # Backfill icon/color for existing templates. Idempotent —
            # skips templates that already have visuals set.
            if "graph_templates" in inspector.get_table_names():
                _backfill_template_visuals(conn)

        log_schema_constraint_drift(engine)
    finally:
        if lock_handle is not None:
            try:
                from chaoscypher_core.utils.filelock import unlock_file

                unlock_file(lock_handle)
            finally:
                lock_handle.close()


def log_schema_constraint_drift(engine: Engine) -> None:
    """Warn about FK/UNIQUE/CHECK constraints declared in models but absent from live DB.

    The reflective migrator cannot add these to existing SQLite tables. This
    surfaces the gap so operators know which guardrails are missing on which
    tables and can plan a reset or manual rebuild.

    Args:
        engine: The SQLAlchemy engine bound to the live database to inspect.

    """
    from sqlalchemy import inspect

    inspector = inspect(engine)
    db_tables = set(inspector.get_table_names())

    for table_name, table in SQLModel.metadata.tables.items():
        if table_name not in db_tables:
            continue

        declared_fks = {
            (fk.parent.name, fk.column.table.name, fk.column.name) for fk in table.foreign_keys
        }
        live_fks = {
            (fk["constrained_columns"][0], fk["referred_table"], fk["referred_columns"][0])
            for fk in inspector.get_foreign_keys(table_name)
            if fk.get("constrained_columns") and fk.get("referred_columns")
        }
        for src_col, ref_table, ref_col in declared_fks - live_fks:
            logger.warning(
                "schema_constraint_drift",
                table=table_name,
                kind="foreign_key",
                column=src_col,
                references=f"{ref_table}.{ref_col}",
            )

        from sqlalchemy import UniqueConstraint

        declared_uniques = {
            tuple(sorted(col.name for col in c.columns))
            for c in table.constraints
            if isinstance(c, UniqueConstraint)
        }
        live_uniques = {
            tuple(sorted(u["column_names"])) for u in inspector.get_unique_constraints(table_name)
        }
        for cols in declared_uniques - live_uniques:
            logger.warning(
                "schema_constraint_drift",
                table=table_name,
                kind="unique",
                columns=list(cols),
            )

        declared_checks = {
            c.name
            for c in table.constraints
            if c.__class__.__name__ == "CheckConstraint" and c.name
        }
        with engine.connect() as conn:
            row = conn.exec_driver_sql(
                f"SELECT sql FROM sqlite_master WHERE type='table' AND name='{table_name}'"
            ).fetchone()
            live_sql = (row[0] if row else "") or ""
            for name in declared_checks:
                if f"CONSTRAINT {name}" not in live_sql:
                    logger.warning(
                        "schema_constraint_drift",
                        table=table_name,
                        kind="check",
                        constraint_name=name,
                    )


def _backfill_template_visuals(conn: Connection) -> None:
    """Backfill icon/color for templates missing them.

    Uses mapping table first, then falls back to domain JSONLD configs.
    """
    from sqlalchemy import text

    from chaoscypher_core.templates.visuals import (
        resolve_edge_visuals,
        resolve_node_visuals,
    )

    # Build domain template lookup from all JSONLD files (secondary source)
    domain_lookup = _build_domain_visual_lookup()

    rows = conn.execute(
        text(
            "SELECT id, name, template_type FROM graph_templates "
            "WHERE icon IS NULL OR color IS NULL"
        )
    ).fetchall()

    updated = 0
    for row in rows:
        tid, tname, ttype = row[0], row[1], row[2]

        # Try mapping table first
        visuals = resolve_edge_visuals(tname) if ttype == "edge" else resolve_node_visuals(tname)

        # Fall back to domain JSONLD configs
        if not visuals["icon"] and not visuals["color"]:
            domain_match = domain_lookup.get(tname.lower())
            if domain_match:
                visuals = {"icon": domain_match.get("icon"), "color": domain_match.get("color")}

        if visuals["icon"] or visuals["color"]:
            conn.execute(
                text(
                    "UPDATE graph_templates SET "
                    "icon = COALESCE(icon, :icon), "
                    "color = COALESCE(color, :color) "
                    "WHERE id = :id"
                ),
                {"icon": visuals["icon"], "color": visuals["color"], "id": tid},
            )
            updated += 1

    if updated:
        conn.commit()
        logger.info("template_visuals_backfilled", rows=updated)


def _build_domain_visual_lookup() -> dict[str, dict[str, str | None]]:
    """Build a name->visuals lookup from all domain JSONLD files."""
    import json
    from pathlib import Path

    lookup: dict[str, dict[str, str | None]] = {}
    # __file__ is adapters/sqlite/engine.py -> go up to chaoscypher_core/
    domains_dir = (
        Path(__file__).parent.parent.parent
        / "services"
        / "sources"
        / "engine"
        / "extraction"
        / "domains"
        / "plugins"
    )
    if not domains_dir.exists():
        return lookup

    for f in domains_dir.glob("*.jsonld"):
        try:
            cfg = json.loads(f.read_text(encoding="utf-8"))
            for ttype_key in ("node_templates", "edge_templates"):
                for t in cfg.get("templates", {}).get(ttype_key, []):
                    name = t.get("name", "")
                    if name and (t.get("icon") or t.get("color")):
                        lookup[name.lower()] = {"icon": t.get("icon"), "color": t.get("color")}
        except Exception:  # noqa: S112
            continue

    return lookup
