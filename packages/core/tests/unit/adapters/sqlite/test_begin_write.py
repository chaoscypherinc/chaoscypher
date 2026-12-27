# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The engine opens every write's transaction itself, holding the writer lock (``begin_write``)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError, OperationalError

import chaoscypher_core
from chaoscypher_core.adapters.sqlite.engine import evict_engine, get_engine
from chaoscypher_core.adapters.sqlite.safe_session import SafeSession
from tests.fakes.other_writer import OtherWriter


if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, Engine

DELETE = "DELETE FROM words WHERE id = 1"
KEPT = 7


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "app.db"


@pytest.fixture
def engine(db_path: Path) -> Iterator[Engine]:
    engine = get_engine(db_path, busy_timeout_ms=50)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE words (id INTEGER PRIMARY KEY, word TEXT)")
    yield engine
    evict_engine(db_path)


@pytest.fixture
def other(db_path: Path, engine: Engine) -> Iterator[OtherWriter]:
    writer = OtherWriter(db_path)
    yield writer
    writer.close()


@pytest.fixture
def kept(engine: Engine) -> Engine:
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO words (id, word) VALUES (?, 'kept')", (KEPT,))
    return engine


def _words(engine: Engine) -> list[str]:
    with engine.connect() as conn:
        return list(conn.exec_driver_sql("SELECT word FROM words ORDER BY id").scalars())


def _in_transaction(conn: Connection) -> bool:
    driver = conn.connection.driver_connection
    assert driver is not None
    return bool(driver.in_transaction)


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO words (word) VALUES ('a')",
        "\n  update words SET word = 'b'",
        "-- why\n/* and\nwhere */ DELETE FROM words",
        "REPLACE INTO words (id, word) VALUES (1, 'a')",
    ],
)
def test_the_first_write_holds_the_lock(engine: Engine, other: OtherWriter, statement: str) -> None:
    with engine.connect() as conn:
        conn.exec_driver_sql(statement)
        assert _in_transaction(conn) and not other.commit()
        conn.rollback()
    assert other.commit()


def test_a_read_opens_no_transaction(engine: Engine, other: OtherWriter) -> None:
    with engine.connect() as conn:
        conn.exec_driver_sql("SELECT word FROM words -- DELETE").all()
        assert not _in_transaction(conn) and other.commit()


def test_a_write_that_never_got_the_lock_leaves_no_transaction(
    engine: Engine, other: OtherWriter
) -> None:
    other.hold_lock()
    with engine.connect() as conn:
        with pytest.raises(OperationalError, match="locked"):
            conn.exec_driver_sql(DELETE)
        assert not _in_transaction(conn)
        other.let_go()
        conn.exec_driver_sql(DELETE)


# Each fails before SQLite runs it, or changes nothing: (statement, values).
FAILING_WRITES = [
    pytest.param("INSERT INTO nowhere (word) VALUES (?)", ("a",), id="no such table"),
    pytest.param("UPDATE words SET colour = ?", ("red",), id="no such column"),
    pytest.param("INSERT INTO words (word) VALUES (?)", (), id="too few values"),
    pytest.param("INSERT INTO words (word) VALUES (?)", ("a", "b"), id="too many values"),
    pytest.param("INSERT INTO words (id) VALUES (?)", (2**70,), id="value too large"),
    pytest.param("INSERT INTO words (id) VALUES (?)", (KEPT,), id="row exists"),
]


@pytest.mark.parametrize(("statement", "values"), FAILING_WRITES)
def test_a_first_write_that_fails_gives_the_lock_back(
    kept: Engine, other: OtherWriter, statement: str, values: tuple[object, ...]
) -> None:
    """Its caller may go on without a rollback; nobody else may wait for that."""
    with SafeSession(kept) as session:
        conn = session.connection()
        with pytest.raises(Exception, match=r"."):
            conn.exec_driver_sql(statement, values)
        assert not _in_transaction(conn) and other.commit()
        conn.exec_driver_sql("INSERT INTO words (word) VALUES ('next')")
        session.commit()
    assert _words(kept) == ["kept", "next"]


@pytest.mark.parametrize(("statement", "values"), FAILING_WRITES)
@pytest.mark.parametrize("opened_by", ["an earlier write", "BEGIN", "write_locked"])
def test_a_later_write_that_fails_leaves_the_transaction_to_its_owner(
    kept: Engine,
    other: OtherWriter,
    statement: str,
    values: tuple[object, ...],
    opened_by: str,
) -> None:
    with SafeSession(kept) as session:
        locked = session.write_locked() if opened_by == "write_locked" else nullcontext()
        with locked:
            conn = session.connection()
            if opened_by == "an earlier write":
                conn.exec_driver_sql("INSERT INTO words (word) VALUES ('earlier')")
            elif opened_by == "BEGIN":
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            with pytest.raises(Exception, match=r"."):
                conn.exec_driver_sql(statement, values)
            assert _in_transaction(conn) and not other.commit()
        session.commit()
    assert other.commit()
    assert _words(kept) == ["kept", *(["earlier"] if opened_by == "an earlier write" else [])]


def test_a_first_write_that_changed_rows_before_it_failed_is_its_callers_to_end(
    kept: Engine, other: OtherWriter
) -> None:
    """Many rows in one call: the ones before the row that failed are written."""
    with kept.connect() as conn:
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql("INSERT INTO words (id, word) VALUES (?, ?)", [(8, "a"), (8, "b")])
        assert _in_transaction(conn) and not other.commit()
        conn.commit()
    assert _words(kept) == ["kept", "a"]


def test_a_schema_read_that_fails_gives_the_lock_back(kept: Engine, other: OtherWriter) -> None:
    def fail(_conn: Connection, _cursor: object, statement: str, *_: object) -> None:
        if "sqlite_master" in statement:
            msg = "disk I/O error"
            raise OSError(msg)

    event.listen(kept, "before_cursor_execute", fail)
    with kept.connect() as conn:
        with pytest.raises(OSError, match="disk"):
            conn.exec_driver_sql(DELETE)
        assert not _in_transaction(conn) and other.commit()


def test_nothing_else_opens_a_write_on_the_app_database() -> None:
    """A BEGIN IMMEDIATE of one's own lacks the schema read; the health probe only asks for the lock."""
    package = Path(chaoscypher_core.__file__).parent
    found = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if 'exec_driver_sql("BEGIN IMMEDIATE' in path.read_text(encoding="utf-8")
    }
    assert found == {
        "adapters/sqlite/engine.py",  # begin_write
        "adapters/sqlite/mixins/system_state.py",  # writable_check, rolled back at once
    }
