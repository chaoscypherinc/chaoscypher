# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""How installed packages are named and found in the packages directory.

``pull`` and ``mount`` write one flat file per download, ``owner-name.ccx`` (the latest
version at the time) or ``owner-name-1.2.0.ccx`` (a version asked for). ``lexicon list``,
``lexicon remove``, ``graph package load`` and ``mount`` find them again by these rules.
"""

from __future__ import annotations

import re
from pathlib import Path

from chaoscypher_cli.utils.paths import get_packages_dir


PACKAGE_SUFFIX = ".ccx"

# What follows "owner-name-" in a versioned file name. It must look like a version:
# "john-med-ontology.ccx" is the package john/med-ontology, not a version of john/med.
_VERSION = re.compile(r"v?\d+\.\d.*")


def package_filename(package: str, version: str | None = None) -> str:
    """The file name a hub package is stored under (``owner/name`` becomes ``owner-name``)."""
    name = package.replace("/", "-")
    return f"{name}-{version}{PACKAGE_SUFFIX}" if version else f"{name}{PACKAGE_SUFFIX}"


def installed_files(package: str, packages_dir: Path) -> list[Path]:
    """Every installed file of ``package``: the unversioned one first, then its versions.

    ``package`` is a hub name (``owner/name``), or a name as ``lexicon list`` shows it,
    with or without ``.ccx``. The latter two name one exact file when there is one.
    """
    exact = package if package.lower().endswith(PACKAGE_SUFFIX) else f"{package}{PACKAGE_SUFFIX}"
    if (packages_dir / exact).is_file() and "/" in package:
        return [packages_dir / exact]  # a file in a folder of its own, put there by hand
    if exact == package:
        return [packages_dir / exact] if (packages_dir / exact).is_file() else []

    unversioned = packages_dir / package_filename(package)
    prefix = f"{unversioned.stem}-"
    versions = sorted(
        path
        for path in packages_dir.glob(f"*{PACKAGE_SUFFIX}")
        if path.name.startswith(prefix) and _VERSION.fullmatch(path.stem.removeprefix(prefix))
    )
    return [unversioned, *versions] if unversioned.is_file() else versions


def find_package_file(value: str) -> Path | None:
    """The package file ``value`` names: a path, or else a file name in the packages directory.

    So ``pull john/pkg`` followed by ``graph package load john-pkg.ccx`` works from any
    folder. A file in the current folder wins.
    """
    path = Path(value)
    if path.exists():
        return path
    if path.name != value or path.suffix.lower() != PACKAGE_SUFFIX:
        return None
    installed = get_packages_dir() / value
    return installed if installed.is_file() else None


__all__ = ["PACKAGE_SUFFIX", "find_package_file", "installed_files", "package_filename"]
