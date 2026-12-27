# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Write a shared text file whole or not at all.

For a secret use :mod:`chaoscypher_core.utils.secure_write`, which keeps the
file private from the first byte.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from chaoscypher_core.utils.id import generate_id


if TYPE_CHECKING:
    from pathlib import Path


def write_text_atomic(path: Path, text: str) -> None:
    """Write ``text`` as UTF-8 through a temp file beside ``path`` and a rename.

    A reader never sees half a file, and a write that is killed leaves the
    old one. The parent directory must exist. As with a plain write, the file
    gets the process's umask and a symlink keeps pointing at the file written.
    """
    target = path.resolve()
    tmp = target.with_name(f".{target.name}.{generate_id()[:8]}.tmp")
    handle = tmp.open("x", encoding="utf-8")  # outside the try: a name in use is another writer's
    try:
        with handle:
            handle.write(text)
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


__all__ = ["write_text_atomic"]
