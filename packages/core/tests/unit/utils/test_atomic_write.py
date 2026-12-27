# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``write_text_atomic`` treats the file's mode and a symlink as a plain write does."""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

import pytest

from chaoscypher_core.utils.atomic_write import write_text_atomic


if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes and symlinks")
def test_the_umask_holds_and_a_symlink_keeps_its_target(tmp_path: Path) -> None:
    target = tmp_path / "real" / "rows.json"
    target.parent.mkdir()
    link = tmp_path / "rows.json"
    link.symlink_to(target)
    old = os.umask(0o027)
    try:
        write_text_atomic(link, "Émile\n")
    finally:
        os.umask(old)
    assert link.is_symlink()
    assert target.read_text(encoding="utf-8") == "Émile\n"
    assert target.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in target.parent.iterdir()] == ["rows.json"]


def test_a_temp_name_in_use_is_left_to_its_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("chaoscypher_core.utils.atomic_write.generate_id", lambda: "a" * 32)
    other = tmp_path / f".rows.json.{'a' * 8}.tmp"
    other.write_text("half", encoding="utf-8")
    with pytest.raises(FileExistsError):
        write_text_atomic(tmp_path / "rows.json", "mine")
    assert other.read_text(encoding="utf-8") == "half"
