# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Shutdown times against the time Docker gives the container to stop.

The all-in-one container stops its services in steps whose times add up, and Docker
kills what is left when its own window is over. A ``settings.yaml`` whose times do not
fit must not keep the server from starting, so they are cut in memory and reported.
In the other setups every service has a container and a window of its own: there the
sum is only a hint, and nothing is cut or refused.
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING

import structlog


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings, ShutdownSettings

logger = structlog.get_logger(__name__)

# Set in the all-in-one image, so also seen by `docker exec`.
ALL_IN_ONE_ENV = "CHAOSCYPHER_ALL_IN_ONE"
# What Docker Compose really uses; docker-compose.yml passes it on into the container.
STOP_GRACE_ENV = "CHAOSCYPHER_STOP_GRACE_PERIOD"

_DURATION = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?")


def is_all_in_one() -> bool:
    """Whether this process runs in the container that holds all services."""
    return os.environ.get(ALL_IN_ONE_ENV) == "1"


def shutdown_in_use(shutdown: ShutdownSettings) -> ShutdownSettings:
    """The shutdown times this process works with: cut to fit in the all-in-one."""
    return shutdown.fitted() if is_all_in_one() else shutdown


def _compose_seconds(value: str) -> float | None:
    """Seconds of a Docker Compose duration such as ``60s`` or ``1m30s``."""
    match = _DURATION.fullmatch(value.strip())
    if match is None or not any(match.groups()):
        return None
    hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def stop_window_warnings(shutdown: ShutdownSettings) -> list[str]:
    """Everything about the shutdown times the operator should put right."""
    warnings = []
    problem = shutdown.stop_window_problem()
    if problem:
        if is_all_in_one():
            used = shutdown.fitted()
            problem += (
                f" Until then cortex uses {used.cortex_shutdown_grace_seconds} and the worker "
                f"{used.worker_shutdown_grace_seconds} seconds; settings.yaml is not changed."
            )
        warnings.append(problem)
    raw = os.environ.get(STOP_GRACE_ENV, "")
    seconds = _compose_seconds(raw)
    if seconds is not None and seconds != shutdown.docker_compose_grace_seconds:
        warnings.append(
            f"{STOP_GRACE_ENV} is {raw.strip()}, but shutdown.docker_compose_grace_seconds is "
            f"{shutdown.docker_compose_grace_seconds}. Docker goes by the first; give both the "
            "same value."
        )
    return warnings


def warn_about_stop_window(settings: Settings) -> None:
    """Log the shutdown times if something is wrong with them; called at server start."""
    file = settings.shutdown
    if not stop_window_warnings(file):
        return
    used = shutdown_in_use(file)
    logger.warning(
        "stop_window_mismatch",
        docker_compose_grace_seconds=file.docker_compose_grace_seconds,
        stop_grace_period_seconds=_compose_seconds(os.environ.get(STOP_GRACE_ENV, "")),
        longest_stop_seconds=file.longest_stop_seconds,
        cortex_shutdown_grace_seconds=file.cortex_shutdown_grace_seconds,
        cortex_used_seconds=used.cortex_shutdown_grace_seconds,
        worker_shutdown_grace_seconds=file.worker_shutdown_grace_seconds,
        worker_used_seconds=used.worker_shutdown_grace_seconds,
        hint="`chaoscypher doctor` says what to change",
    )
