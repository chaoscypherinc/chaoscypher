# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The shared entrypoint must start as an ordinary user, outside the all-in-one image.

Every multi-container image runs it with ``USER appuser``. It used to create
``/run/chaoscypher``, write into a secrets directory only root had made, and
``chown root:root``: with ``set -e`` both app containers stopped at start.

The script is run for real with its two fixed roots moved into ``tmp_path``.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest


_ENTRYPOINT = (
    Path(__file__).resolve().parents[6] / "packages" / "docker" / "config" / "entrypoint.sh"
)

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="this is about not being root")


@pytest.fixture
def entrypoint(tmp_path: Path) -> Path:
    text = _ENTRYPOINT.read_text(encoding="utf-8")
    assert 'DATA_DIR="/data"' in text
    text = text.replace('DATA_DIR="/data"', f'DATA_DIR="{tmp_path}/data"')
    # No nginx here, as in the multi-container images, whatever the test host has.
    text = text.replace("/etc/nginx/nginx.conf", f"{tmp_path}/no-nginx.conf")
    # /run/<name> is not writable for appuser in those images. Point at a path that
    # nobody can create, so touching it fails here as it does there.
    text = text.replace("/run/chaoscypher", "/proc/chaoscypher")
    script = tmp_path / "entrypoint.sh"
    script.write_text(text, encoding="utf-8")
    (tmp_path / "data").mkdir()
    return script


def _run(script: Path, *cmd: str, **env: str) -> subprocess.CompletedProcess[str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith(("QUEUE_", "CHAOSCYPHER_"))}
    return subprocess.run(  # noqa: S603 - our own script, fixed argv
        ["bash", str(script), *cmd],  # noqa: S607 - bash from PATH, as in the images
        env={**base, **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_starts_as_an_ordinary_user_and_runs_the_command(entrypoint: Path, tmp_path: Path) -> None:
    result = _run(entrypoint, "echo", "service started", QUEUE_PASSWORD="from-compose")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "service started"
    secrets = tmp_path / "data" / "secrets"
    assert stat.S_IMODE((secrets / "session_secret").stat().st_mode) == 0o640
    assert (secrets / "session_secret").stat().st_size == 32
    # supervisord only exists in the all-in-one image.
    assert not (secrets / "supervisor_password").exists()
    assert sorted(p.name for p in secrets.iterdir() if p.is_file()) == [
        "edge_auth_token",
        "queue_password",
        "session_secret",
    ], "a half-written secret was left behind"


def test_the_password_from_compose_wins(entrypoint: Path) -> None:
    result = _run(entrypoint, "sh", "-c", "echo $QUEUE_PASSWORD", QUEUE_PASSWORD="from-compose")
    assert result.stdout.splitlines()[-1] == "from-compose"


def test_a_second_start_keeps_the_secrets(entrypoint: Path, tmp_path: Path) -> None:
    secrets = tmp_path / "data" / "secrets"
    assert _run(entrypoint, "true").returncode == 0
    before = {p.name: p.read_bytes() for p in secrets.iterdir() if p.is_file()}
    assert _run(entrypoint, "true").returncode == 0
    assert {p.name: p.read_bytes() for p in secrets.iterdir() if p.is_file()} == before


def test_two_containers_starting_on_one_new_volume_agree(entrypoint: Path) -> None:
    """Cortex and neuron share /data and start together in the dev stack."""
    show = ("sh", "-c", 'echo "$QUEUE_PASSWORD $CHAOSCYPHER_EDGE_AUTH_TOKEN"')
    procs = [
        subprocess.Popen(  # noqa: S603 - our own script, fixed argv
            ["bash", str(entrypoint), *show],  # noqa: S607 - bash from PATH
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in range(6)
    ]
    last = [p.communicate(timeout=60)[0].splitlines()[-1] for p in procs]
    assert [p.returncode for p in procs] == [0] * len(procs)
    assert len(set(last)) == 1, last
    assert len(last[0].split()) == 2, last
