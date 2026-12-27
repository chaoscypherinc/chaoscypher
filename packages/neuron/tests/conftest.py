# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Neuron package test fixtures."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from chaoscypher_core.testing import (
    collect_in_tmp_data_dir,
    data_dir_in_tmp,  # noqa: F401 — autouse: the data directory is a tmp dir
    llm_cache_in_tmp,  # noqa: F401 — autouse: the LLM caches live in a tmp dir
    logging_left_as_found,  # noqa: F401 — autouse: each test leaves logging as it found it
    ollama_offline,  # noqa: F401 — autouse: no test reaches Ollama
    sqlite_engines_released,  # noqa: F401 — autouse: a test's SQLite engines are released after it
)


collect_in_tmp_data_dir()

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))

from worker_harness import worker_harness  # noqa: F401 — re-exposed as a fixture

from chaoscypher_core.testing import structlog_for_caplog  # noqa: F401 — re-exposed as a fixture


@pytest.fixture(autouse=True)
def worker_binding_released() -> Iterator[None]:
    """No test leaves its worker's database binding to the next one in the process.

    ``_execute_handler`` asks the process-wide binder for every handler: one
    left by a mocked worker refuses the next test's task before its handler runs.
    """
    yield
    from chaoscypher_core.queue import service

    service.register_task_binder(None)
    service._worker_adapter = None
