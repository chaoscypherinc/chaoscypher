# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Shutdown times that do not fit Docker's stop window: cut in memory and reported."""

from pathlib import Path

import pytest
import yaml
from structlog.testing import capture_logs

from chaoscypher_core.app_config import Settings, ShutdownSettings
from chaoscypher_core.app_config.stop_window import (
    _compose_seconds,
    shutdown_in_use,
    stop_window_warnings,
    warn_about_stop_window,
)


_DOCKER = Path(__file__).resolve().parents[5] / "packages" / "docker"


@pytest.fixture
def all_in_one(monkeypatch):
    monkeypatch.setenv("CHAOSCYPHER_ALL_IN_ONE", "1")
    monkeypatch.delenv("CHAOSCYPHER_STOP_GRACE_PERIOD", raising=False)


@pytest.fixture
def one_container_per_service(monkeypatch):
    monkeypatch.delenv("CHAOSCYPHER_ALL_IN_ONE", raising=False)
    monkeypatch.delenv("CHAOSCYPHER_STOP_GRACE_PERIOD", raising=False)


@pytest.mark.parametrize(
    ("cortex", "worker", "docker", "used"),
    [
        (30, 30, 60, (30, 30)),  # the defaults fit
        (50, 20, 60, (35, 20)),  # only what is too long is cut
        (120, 90, 60, (35, 35)),
        (30, 30, 26, (1, 1)),
        (30, 30, 5, (1, 1)),  # nothing left: the smallest there is
    ],
)
def test_the_graces_are_cut_to_fit(all_in_one, cortex, worker, docker, used) -> None:
    file = ShutdownSettings(
        cortex_shutdown_grace_seconds=cortex,
        worker_shutdown_grace_seconds=worker,
        docker_compose_grace_seconds=docker,
    )
    now = shutdown_in_use(file)
    assert (now.cortex_shutdown_grace_seconds, now.worker_shutdown_grace_seconds) == used
    # Docker's window is never raised, valkey's time never cut, the file's values are kept.
    assert now.docker_compose_grace_seconds == docker
    assert now.valkey_shutdown_grace_seconds == file.valkey_shutdown_grace_seconds
    assert file.cortex_shutdown_grace_seconds == cortex
    assert file.worker_shutdown_grace_seconds == worker


def test_the_warning_names_the_values_of_the_file_and_those_in_use(all_in_one) -> None:
    file = ShutdownSettings()
    file.cortex_shutdown_grace_seconds = 50
    (message,) = stop_window_warnings(file)
    assert "shutdown.cortex_shutdown_grace_seconds (50)" in message
    assert "cortex uses 35 and the worker 30 seconds" in message
    assert "CHAOSCYPHER_STOP_GRACE_PERIOD" in message


def test_the_log_line_holds_the_times(all_in_one, monkeypatch) -> None:
    monkeypatch.setenv("CHAOSCYPHER_STOP_GRACE_PERIOD", "1m30s")
    settings = Settings()
    settings.shutdown.cortex_shutdown_grace_seconds = 50
    with capture_logs() as logs:
        warn_about_stop_window(settings)
    (line,) = logs
    assert (line["log_level"], line["event"]) == ("warning", "stop_window_mismatch")
    assert line["docker_compose_grace_seconds"] == 60
    assert line["stop_grace_period_seconds"] == 90
    assert (line["cortex_shutdown_grace_seconds"], line["cortex_used_seconds"]) == (50, 35)
    assert (line["worker_shutdown_grace_seconds"], line["worker_used_seconds"]) == (30, 30)


def test_fitting_times_are_not_logged(all_in_one) -> None:
    with capture_logs() as logs:
        warn_about_stop_window(Settings())
    assert logs == []


def test_with_a_container_per_service_nothing_is_cut(one_container_per_service) -> None:
    file = ShutdownSettings(worker_shutdown_grace_seconds=120)
    assert shutdown_in_use(file) is file
    (warning,) = stop_window_warnings(file)
    assert "uses" not in warning


def test_fitting_times_give_no_warning(all_in_one) -> None:
    assert stop_window_warnings(ShutdownSettings()) == []


@pytest.mark.parametrize(
    ("window", "differs"), [("60s", False), ("1m", False), ("90s", True), ("", False), ("x", False)]
)
def test_a_window_other_than_the_setting_is_reported(
    all_in_one, monkeypatch, window: str, differs: bool
) -> None:
    monkeypatch.setenv("CHAOSCYPHER_STOP_GRACE_PERIOD", window)
    warnings = stop_window_warnings(ShutdownSettings())
    assert len(warnings) == differs
    if differs:
        assert "CHAOSCYPHER_STOP_GRACE_PERIOD is 90s" in warnings[0]
        assert "shutdown.docker_compose_grace_seconds is 60" in warnings[0]


@pytest.mark.parametrize(
    ("value", "seconds"), [("60s", 60), ("1m30s", 90), ("1h", 3600), ("1.5s", 1.5), ("60", None)]
)
def test_compose_durations(value: str, seconds: float | None) -> None:
    assert _compose_seconds(value) == seconds


def test_the_all_in_one_image_and_compose_file_say_so() -> None:
    assert "CHAOSCYPHER_ALL_IN_ONE=1" in (_DOCKER / "Dockerfile").read_text()
    for path in (_DOCKER / "multi-container").rglob("*"):
        if path.is_file():
            assert "CHAOSCYPHER_ALL_IN_ONE" not in path.read_text(), path
    service = yaml.safe_load((_DOCKER / "docker-compose.yml").read_text())["services"][
        "chaoscypher"
    ]
    window = service["stop_grace_period"]
    assert f"CHAOSCYPHER_STOP_GRACE_PERIOD={window}" in service["environment"]
