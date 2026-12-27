# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Every host directory a compose file mounts carries ``z``.

On an SELinux host (Fedora, RHEL) with Docker's SELinux support on, a container may not read a
bind mount without it: the e2e snapshot stack stopped at "cannot stat ... Permission denied".
Docker ignores the option everywhere else.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml


_REPO_ROOT = Path(__file__).resolve().parents[5]
_COMPOSE_FILES = sorted((_REPO_ROOT / "packages/docker").rglob("docker-compose*.yml"))


def test_the_compose_files_are_found() -> None:
    assert len(_COMPOSE_FILES) >= 7


@pytest.mark.parametrize("path", _COMPOSE_FILES, ids=lambda p: str(p.relative_to(_REPO_ROOT)))
def test_every_host_mount_is_labelled(path: Path) -> None:
    services = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]
    unlabelled = []
    for name, service in services.items():
        for volume in service.get("volumes") or []:
            # The repo uses the short form only; a mapping would pass unread.
            assert isinstance(volume, str), f"{name}: {volume}"
            source, _, rest = volume.partition(":")
            options = rest.partition(":")[2].split(",")
            if source.startswith(".") and "z" not in options:
                unlabelled.append(f"{name}: {volume}")
    assert not unlabelled
