# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Cortex package test fixtures."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from chaoscypher_core.testing import (
    collect_in_tmp_data_dir,
    data_dir_in_tmp,  # noqa: F401 — autouse: the data directory is a tmp dir
    llm_cache_in_tmp,  # noqa: F401 — autouse: the LLM caches live in a tmp dir
    logging_left_as_found,  # noqa: F401 — autouse: each test leaves logging as it found it
    ollama_offline,  # noqa: F401 — autouse: no test reaches Ollama
    sqlite_engines_released,  # noqa: F401 — autouse: a test's SQLite engines are released after it
    structlog_for_caplog,  # noqa: F401 — re-exposed as a fixture
)


collect_in_tmp_data_dir()

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI


@pytest.fixture(scope="session")
def _app_of_this_process() -> list[FastAPI]:
    """The app :func:`real_app` built, once a test has asked for it."""
    return []


@pytest.fixture
def real_app(_app_of_this_process: list[FastAPI]) -> Iterator[FastAPI]:
    """The real Cortex app with the user signed in, as nginx would; built once per process.

    Building it registers some 570 routes, seconds of work that is the same for every test. A
    test sets its own ``dependency_overrides``; they are dropped after it, and the middlewares
    (the rate limiter's counts) are new for each test. Only what the app reads per request
    follows the test's settings: a test of what ``create_app`` itself reads builds its own.
    """
    from chaoscypher_cortex.app_factory import create_app
    from chaoscypher_cortex.shared.auth.dependencies import get_current_username

    if not _app_of_this_process:
        _app_of_this_process.append(create_app())
    app = _app_of_this_process[0]
    app.middleware_stack = None  # Starlette builds it again at the next request
    app.openapi_schema = None  # and FastAPI the schema, when it is asked for
    app.dependency_overrides = {get_current_username: lambda: "test-user"}
    try:
        yield app
    finally:
        app.dependency_overrides = {}
