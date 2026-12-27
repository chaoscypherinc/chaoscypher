# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Embedding many texts when one of them is longer than the model can read.

``batch_embed`` is all or nothing, and a refused text is refused every time. A caller that
gives many rows their vectors goes through :func:`embed_readable`: the refused rows stay
without a vector (they are still found by their words) and the person is told how many,
which and why.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import structlog

from chaoscypher_core.exceptions import EmbeddingTextTooLongError
from chaoscypher_core.services.events import event_bus
from chaoscypher_core.utils.one_line import one_line


if TYPE_CHECKING:
    from collections.abc import Sequence

    from chaoscypher_core.ports.embedding import EmbeddingProviderProtocol

logger = structlog.get_logger(__name__)

_NAME_CHARS = 80
_SHOWN = 20
_PART = 64
_COMMAND = "chaoscypher source rebuild-search --embed-missing"


@dataclass(frozen=True)
class SkippedText:
    """A row left without a vector: its text is longer than the embedding model may read."""

    kind: Literal["chunk", "node", "template"]
    id: str
    name: str
    """What the person knows it by, on one line and cut short. Never for a log."""
    chars: int
    reason: str
    """Reads after "the text is"; holds no word of the text."""

    @classmethod
    def of(
        cls,
        kind: Literal["chunk", "node", "template"],
        row_id: str,
        name: object,
        text: str,
        reason: str,
    ) -> SkippedText:
        """The record of one skipped row."""
        return cls(kind, row_id, one_line(name, max_chars=_NAME_CHARS), len(text), reason)


async def embed_readable(
    provider: EmbeddingProviderProtocol, texts: Sequence[str], *, batch_size: int | None = None
) -> tuple[list[list[float]], dict[int, str]]:
    """Embed every text the model can read.

    One ``batch_embed`` when all fit. Otherwise the call is repeated in parts of
    ``batch_size`` (the provider's default when left out), without the texts the
    provider names as too long.

    Returns:
        A vector per text, in order, ``[]`` for a refused one; and the position of each
        refused text with the reason.

    Raises:
        Exception: Whatever else the provider raises; nothing is skipped for it.
    """
    size = {} if batch_size is None else {"batch_size": batch_size}
    try:
        result = await provider.batch_embed(list(texts), **size)
    except EmbeddingTextTooLongError as error:
        refused = dict.fromkeys(error.refused, error.reason)
    else:
        return result.embeddings, {}
    vectors: list[list[float]] = [[] for _ in texts]
    step = batch_size or _PART
    for start in range(0, len(texts), step):
        part = range(start, min(start + step, len(texts)))
        while rows := [i for i in part if i not in refused]:
            try:
                result = await provider.batch_embed([texts[i] for i in rows], **size)
            except EmbeddingTextTooLongError as error:
                refused |= {rows[i]: error.reason for i in error.refused}
                continue
            for i, vector in zip(rows, result.embeddings, strict=True):
                vectors[i] = vector
            break
    return vectors, refused


def skipped_note(skipped: Sequence[SkippedText]) -> str:
    """``2 texts were skipped (1 chunk, 1 node): too long ...``; "" when none was."""
    if not skipped:
        return ""
    kinds = ", ".join(
        f"{count} {kind}{'' if count == 1 else 's'}"
        for kind, count in Counter(row.kind for row in skipped).items()
    )
    texts = "1 text was" if len(skipped) == 1 else f"{len(skipped)} texts were"
    return f"{texts} skipped ({kinds}): {'; '.join(dict.fromkeys(r.reason for r in skipped))}"


def skipped_lines(skipped: Sequence[SkippedText]) -> list[str]:
    """The skipped rows for a terminal, one line each, the first of a long list."""
    lines = [f"{row.kind} {row.name} ({row.id}), {row.chars:,} characters" for row in skipped]
    more = len(lines) - _SHOWN
    return [*lines[:_SHOWN], f"and {more} more"] if more > 0 else lines


def tell_skipped(skipped: Sequence[SkippedText], *, database_name: str | None = None) -> None:
    """Tell the person about skipped texts: one warning (the CLI prints it), one event (the app).

    Neither names a row: a name can be a memory's words. The command in both does.
    """
    if not skipped:
        return
    logger.warning(
        "texts_too_long_to_embed",
        count=len(skipped),
        longest_chars=max(row.chars for row in skipped),
        reason=skipped[0].reason,
        hint=f"found by their words only; `{_COMMAND}` names them",
    )
    event_bus.emit(
        "task_failed",
        action=(
            f"{skipped_note(skipped)}. Search finds them by their words, not by meaning. "
            f"To see which: {_COMMAND}"
        ),
        source="worker",
        details={"skipped": len(skipped)},
        database_name=database_name,
    )


__all__ = ["SkippedText", "embed_readable", "skipped_lines", "skipped_note", "tell_skipped"]
