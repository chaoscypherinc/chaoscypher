# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The ``database`` section of settings.yaml reaches the database (it was read by nothing)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from sqlalchemy import text

from chaoscypher_core import app_config
from chaoscypher_core.adapters.sqlite.engine import dispose_all_engines, get_engine
from chaoscypher_core.adapters.sqlite.safe_session import SafeSession
from chaoscypher_core.app_config import Settings, get_settings, set_settings
from chaoscypher_core.bootstrap import Engine
from chaoscypher_core.settings import DatabaseSettings, EngineSettings


CONFIGURED = {
    "busy_timeout_ms": 1500,
    "cache_size_kb": 2048,
    "pool_size": 3,
    "commit_max_retries": 2,
    "commit_base_delay_secs": 0.25,
}


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    before = app_config._settings
    set_settings(None)  # type: ignore[arg-type]  # clears the cache of get_settings too
    yield
    set_settings(before)  # type: ignore[arg-type]
    dispose_all_engines()


def _in_effect(db_path: Path) -> tuple[int, int, int]:
    engine = get_engine(db_path)
    with engine.connect() as connection:
        busy = connection.execute(text("PRAGMA busy_timeout")).scalar_one()
        cache = connection.execute(text("PRAGMA cache_size")).scalar_one()
    return busy, cache, engine.pool.size()  # type: ignore[attr-defined]


def test_the_file_decides_how_a_database_is_opened(data_dir_in_tmp: Path, tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    (data_dir_in_tmp / "settings.yaml").write_text(
        yaml.safe_dump({"database": CONFIGURED}), encoding="utf-8"
    )
    # The upgrade check opens the database before a command has read its settings.
    assert _in_effect(db_path) == (60000, -64000, 20)
    get_settings()
    assert _in_effect(db_path) == (1500, -2048, 3)
    session = SafeSession(get_engine(db_path))
    assert (session._max_attempts, session._base_delay) == (2, 0.25)


def test_a_saved_change_applies_to_the_next_use(tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    before = get_engine(db_path)
    set_settings(Settings())
    assert get_engine(db_path) is before
    set_settings(Settings(database=DatabaseSettings(busy_timeout_ms=2500)))
    assert _in_effect(db_path)[0] == 2500
    # Whoever still holds the old one can go on.
    with before.connect() as connection:
        assert connection.execute(text("SELECT 1")).scalar_one() == 1


def test_an_explicit_value_stays_while_the_settings_do(tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    engine = get_engine(db_path, busy_timeout_ms=1200)
    assert get_engine(db_path) is engine
    assert _in_effect(db_path)[0] == 1200


def test_a_library_engine_brings_its_own(tmp_path: Path) -> None:
    settings = EngineSettings(database=DatabaseSettings(**CONFIGURED))
    with Engine(data_dir=str(tmp_path / "one"), settings=settings, initialize_db=True):
        assert _in_effect(tmp_path / "one" / "app.db") == (1500, -2048, 3)
