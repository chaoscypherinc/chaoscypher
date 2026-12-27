# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The one-time setup code: made once, private, never in a log."""

from __future__ import annotations

import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import SecretStr

from chaoscypher_core.services.local_auth import setup_code
from chaoscypher_core.services.local_auth.setup_code import SetupCode, announce
from chaoscypher_core.utils.secret_patterns import mask_secrets


@pytest.fixture
def code(tmp_path: Path) -> SetupCode:
    return SetupCode(tmp_path / "credentials.json")


def test_it_is_made_once_and_kept(code: SetupCode, tmp_path: Path) -> None:
    assert code.read() is None
    made = code.ensure()
    assert code.ensure() == made
    assert SetupCode(tmp_path / "credentials.json").read() == made
    assert len(made.replace("-", "")) == 10


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_only_its_owner_can_read_the_file(code: SetupCode, tmp_path: Path) -> None:
    code.ensure()
    assert stat.S_IMODE((tmp_path / "setup_code").stat().st_mode) == 0o600


def test_workers_that_start_together_agree(tmp_path: Path) -> None:
    with ThreadPoolExecutor(8) as pool:
        made = set(pool.map(lambda _: SetupCode(tmp_path / "c.json").ensure(), range(16)))
    assert len(made) == 1


def test_how_it_is_typed_does_not_matter_what_is_typed_does(code: SetupCode) -> None:
    made = code.ensure()
    assert code.matches(made)
    assert code.matches(f"  {made.lower().replace('-', ' ')} ")
    for wrong in ("", "-", made[:-1], made + "A", "é" * 10):
        assert not code.matches(wrong)


def test_after_it_is_discarded_the_next_one_is_new(code: SetupCode) -> None:
    first = code.ensure()
    code.discard()
    code.discard()
    assert code.read() is None
    assert code.ensure() != first


def test_a_chosen_code_is_used_and_not_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CHAOSCYPHER_ALL_IN_ONE", raising=False)
    chosen = SetupCode(tmp_path / "c.json", SecretStr("my-own-long-code"))
    assert chosen.matches("MY OWN LONG CODE")
    announce(chosen)
    assert "my-own-long-code" not in "".join(capsys.readouterr())
    assert not (tmp_path / "setup_code").exists()


@pytest.mark.parametrize("short", ["", "   ", "short", "----------"])
def test_a_chosen_code_that_is_too_short_is_not_used(tmp_path: Path, short: str) -> None:
    code = SetupCode(tmp_path / "c.json", SecretStr(short))
    assert not code.is_chosen
    assert not code.matches(short)


def test_it_is_shown_in_the_terminal(
    code: SetupCode, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CHAOSCYPHER_ALL_IN_ONE", raising=False)
    announce(code)
    shown = capsys.readouterr()
    assert f"/setup#code={code.read()}" in shown.err  # after '#': a server never sees it
    assert shown.out == ""


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_in_the_container_it_goes_past_the_log_files(
    code: SetupCode,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The service's own output is kept in /data/logs, which the diagnostics bundle holds."""
    fifo = tmp_path / "stdout.fifo"
    os.mkfifo(fifo)
    monkeypatch.setenv("CHAOSCYPHER_ALL_IN_ONE", "1")
    monkeypatch.setattr(setup_code, "CONTAINER_LOG", fifo)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        announce(code)
        assert code.ensure() in os.read(reader, 4096).decode()
    finally:
        os.close(reader)
    announce(code)  # nobody reads the FIFO now: it neither blocks nor falls back
    assert code.ensure() not in "".join(capsys.readouterr())


def test_a_log_somebody_else_kept_is_masked(code: SetupCode) -> None:
    made = code.ensure()
    text = f"Setup code: {made}\nhttp://nas/setup#code={made}\nCHAOSCYPHER_SETUP_CODE={made}"
    assert made not in mask_secrets(text)
