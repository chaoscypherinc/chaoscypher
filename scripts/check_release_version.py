#!/usr/bin/env python3
# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Verify a release tag matches the version of every package and of server.json.

Used by the release workflows: a ``vX.Y.Z`` GitHub Release must correspond to
``version = "X.Y.Z"`` in all four publishable packages, so the published image
(``ghcr.io/...:X.Y.Z``) and the PyPI packages (``chaoscypher-*==X.Y.Z``) share
one coherent version. ``server.json`` (the MCP Registry entry) names the same
version twice; its own publish runs last, so a stale one used to be found only
after PyPI and GHCR had the release (v0.4.1, v0.4.2). Run before
building/publishing; a mismatch fails fast.

Usage:
    python scripts/check_release_version.py v0.1.2
"""

from __future__ import annotations

import json
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any


# Packages that ship to PyPI and whose version must match the release tag.
PACKAGES = ("core", "cortex", "neuron", "cli")

# (file, what to call the field, how to read it from the parsed file).
_Field = tuple[str, str, Callable[[Any], str]]
VERSION_FIELDS: tuple[_Field, ...] = (
    *(
        (f"packages/{pkg}/pyproject.toml", "project.version", lambda d: d["project"]["version"])
        for pkg in PACKAGES
    ),
    ("server.json", "version", lambda d: d["version"]),
    ("server.json", "packages[0].version", lambda d: d["packages"][0]["version"]),
)


def tag_to_version(tag: str) -> str:
    """Strip a leading ``v`` from a release tag (``v0.1.2`` -> ``0.1.2``)."""
    return tag[1:] if tag.startswith("v") else tag


def find_mismatches(tag: str, root: Path) -> list[str]:
    """Return one message per version field that differs from the tag or cannot be read."""
    expected = tag_to_version(tag)
    mismatches: list[str] = []
    for name, field, read in VERSION_FIELDS:
        parse = json.loads if name.endswith(".json") else tomllib.loads
        try:
            version = read(parse((root / name).read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            mismatches.append(f"  {name}: cannot read {field} ({type(exc).__name__}: {exc})")
            continue
        if version != expected:
            mismatches.append(f"  {name} {field}: {version} (tag wants {expected})")
    return mismatches


def main(argv: list[str], root: Path | None = None) -> int:
    """Check ``argv[1]`` against the versions under ``root``; print what differs."""
    if len(argv) != 2:
        print("usage: check_release_version.py <tag>", file=sys.stderr)
        return 2

    tag = argv[1]
    mismatches = find_mismatches(tag, root or Path(__file__).resolve().parent.parent)

    if mismatches:
        print(f"Release tag {tag!r} does not match the versions in the tree:", file=sys.stderr)
        print("\n".join(mismatches), file=sys.stderr)
        print("Bump each file above to the tagged version, or retag.", file=sys.stderr)
        return 1

    print(
        f"OK: tag {tag} matches all {len(PACKAGES)} packages and server.json ({tag_to_version(tag)})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
