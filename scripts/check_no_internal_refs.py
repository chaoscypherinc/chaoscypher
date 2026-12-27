#!/usr/bin/env python3
# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Fail if any shipped file references a path of the private docs tree or a private repo.

The private docs tree is stripped from the public export, so an in-code
reference into it becomes a dangling pointer in the public repo and leaks
private planning / investigation filenames. A private repository's name leaks
the same way. This guard reads every tracked file outside the private tree, as
a pre-commit hook and in the local CI sweep, and the public export gate reuses
it. Replace any flagged reference with a self-contained summary or a
public-docs link.

What counts as private is read from the private tree itself: each of its
top-level entries, less ``MENTIONS_ALLOWED``. Until 2026-12-24 both that list
and the list of scanned folders were kept by hand, so a private file named at
the tree's top level, four newer folders, and the root files outside the list
were never looked at. The names of that list stay forbidden (``KEPT_NAMES``),
since a reference to a folder that is gone names a private place as well. They
and the repo names are all there is to check in a checkout without the private
tree (the public repository).

The private repo names were checked only by the export gate until
2026-10-17, so a test docstring naming the dev repo passed every commit and
PR check and blocked that week's public snapshot (#808).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


# Patterns are assembled at runtime, so this file, which is scanned too, does
# not contain the forbidden literals itself.
_DOCS_DIR = "internal"

# Entries of the private tree that shipped files may name: the lint, type-check
# and CI configuration has rules for the two folders, and code comments cite the
# to-do list for work that is still open.
MENTIONS_ALLOWED = frozenset({"TODO.md", "benchmarks", "scripts"})

# Names that stay forbidden whether or not the tree still has them. Add the old
# name here when an entry of the private tree is removed or renamed.
KEPT_NAMES = frozenset(
    {
        "adrs",
        "archive",
        "claude",
        "company",
        "investigation",
        "loops",
        "metrics",
        "migrations",
        "mockups",
        "notes",
        "package-todos",
        "plans",
        "procedures",
        "specs",
        "standards",
        "test_fixtures",
    }
)

# Private repositories: the dev workspace (since 2026-06-07), and the pre-move
# dev URL and staging repo under the personal account. Assembled at runtime for
# the same reason as the pattern above. The public repo's own name,
# chaoscypherinc/chaoscypher, matches neither.
_PRODUCT = "chaoscypher"
PRIVATE_REPO_MARKERS = (f"{_PRODUCT}-dev", f"dmacpherson/{_PRODUCT}")


def _tracked(repo_root: Path) -> list[str]:
    listing = subprocess.run(
        ["git", "ls-files", "-z"], cwd=repo_root, capture_output=True, text=True, check=True
    )
    return [path for path in listing.stdout.split("\0") if path]


def private_entries(paths: list[str]) -> frozenset[str]:
    """The top-level names of the private tree among ``paths``, less the allowed ones."""
    prefix = f"{_DOCS_DIR}/"
    return (
        frozenset(p[len(prefix) :].split("/", 1)[0] for p in paths if p.startswith(prefix))
        - MENTIONS_ALLOWED
    )


def find_internal_refs(root: Path, paths: list[str], private: frozenset[str]) -> list[str]:
    """Return ``path:lineno: line`` for every reference to a private entry or repo.

    ``paths`` (POSIX, relative to ``root``) are the files to read: in a checkout
    the tracked ones, since untracked build output such as the docs site's
    ``.docusaurus/`` cache holds absolute paths, which name the checkout's own
    directory. ``private`` is what ``private_entries`` read from the tree that
    has them; an export has none of its own, so its caller passes the source's.
    ``KEPT_NAMES`` are looked for as well.
    """
    # The name must end there: `standards-body` is not a reference to `standards`.
    names = "|".join(re.escape(name) for name in sorted(private | KEPT_NAMES))
    pattern = re.compile(rf"(?<![\w-]){_DOCS_DIR}/(?:{names})(?![\w-])")

    hits: list[str] = []
    for rel in paths:
        if rel.startswith(f"{_DOCS_DIR}/"):
            continue
        try:
            data = (root / rel).read_bytes()
        except OSError:  # deleted but still tracked, or a link to a folder
            continue
        # Any encoding: the names are ASCII, which Latin-1 writes as UTF-8 does
        # and UTF-16 writes with a zero byte beside each letter.
        text = data.replace(b"\0", b"").decode("utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            if pattern.search(line) or any(m in line for m in PRIVATE_REPO_MARKERS):
                hits.append(f"{rel}:{lineno}: {line.strip()}")
    return hits


def main() -> int:
    """Scan this checkout's tracked files; exit 1 with the list when any reference is found."""
    repo_root = Path(__file__).resolve().parent.parent
    tracked = _tracked(repo_root)
    private = private_entries(tracked)
    hits = find_internal_refs(repo_root, tracked, private)
    if hits:
        print("Shipped files reference a private docs path or repo (not in the public export):")
        for hit in hits:
            print(f"  {hit}")
        print("\nReplace with a self-contained summary or a public-docs link.")
        return 1

    scope = "" if private else " (no private tree here, so only the kept names were checked)"
    print(f"OK: no private references in shipped files{scope}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
