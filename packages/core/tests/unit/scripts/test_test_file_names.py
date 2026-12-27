# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""No two test files of the packages have one module name.

pytest names a test module by its path up to the last folder without an ``__init__.py``.
Two files with one name fail to load ("import file mismatch") as soon as one run holds
both, which happens only in some choices of packages and shards.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path


def _module_name(path: Path) -> str:
    """The name pytest imports ``path`` under."""
    parts, folder = [path.stem], path.parent
    while (folder / "__init__.py").exists():
        parts.insert(0, folder.name)
        folder = folder.parent
    return ".".join(parts)


def test_every_test_file_has_a_module_name_of_its_own() -> None:
    packages = Path(__file__).resolve().parents[4]
    files: dict[str, list[str]] = defaultdict(list)
    for path in packages.glob("*/tests/**/test_*.py"):
        files[_module_name(path)].append(str(path.relative_to(packages)))
    assert files
    assert {name: paths for name, paths in files.items() if len(paths) > 1} == {}
