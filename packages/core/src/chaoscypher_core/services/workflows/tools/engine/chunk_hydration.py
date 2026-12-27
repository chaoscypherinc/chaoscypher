# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Shared chunk hydration utilities for RAG result formatting.

Provides stateless helper functions for formatting raw document chunks
into LLM-readable form with sentence numbering, alias assignment, and
metadata cleaning.  Shared by the node tool handlers and the GraphRAG
handler so the formatting logic lives in exactly one place.
"""

import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Mapping
from itertools import accumulate
from typing import Any

from chaoscypher_core.services.sources.engine.extraction.utils.sentence_splitter import (
    split_into_sentences,
)


UNTRUSTED_FENCE_OPEN = "<untrusted_document>"
UNTRUSTED_FENCE_CLOSE = "</untrusted_document>"
# A tag up to its name, whatever its case, spacing or slashes, and whatever follows: a model may
# read it as the tag even with no ">". A longer name is another tag.
_FENCE_TAG = re.compile(r"<\s*(?:(/+)\s*)?(untrusted_document)(?![\w-])", re.IGNORECASE)


class _PlainLetters(dict[int, str]):
    """``str.translate`` table: each character as its plain form, invisible ones and marks as "".

    ``NFKD`` turns full-width and other compatibility forms into the plain
    character. Filled as characters are met.
    """

    # Blank on screen, yet letters by their Unicode category.
    _BLANK_LETTERS = frozenset("\u115f\u1160\u3164\uffa0")

    def __missing__(self, code: int) -> str:
        """Work out one character's plain form and remember it."""
        char = chr(code)
        plain = (
            ""
            if char in self._BLANK_LETTERS
            else "".join(
                part
                for part in unicodedata.normalize("NFKD", char)
                if part.isspace() or unicodedata.category(part) not in ("Cc", "Cf", "Mn", "Me")
            )
        )
        self[code] = plain
        return plain


_PLAIN_LETTERS = _PlainLetters()


def neutralize_untrusted_fence(text: str) -> str:
    r"""Defang fence tags inside document-derived text.

    A document that itself contains the literal ``</untrusted_document>``
    string could otherwise terminate the fence early, letting the rest of its
    text read as out-of-band content; an opening tag could pass a part of it
    off as a second document. Both are found in any case or spacing, with
    attributes, doubled slashes or no ``>``, in full-width characters, and with
    invisible characters or accents inside, since a model may read all of those
    as the tag. Each starts in a defanged form (``<\\/untrusted_document``,
    ``<\\untrusted_document``) from then on, so only the wrapper's own tags
    survive. The rest of the text, a tag's attributes among it, is left as it is.

    Args:
        text: Document-derived text about to be fenced.

    Returns:
        ``text`` with all fence tags defanged.

    """
    plain = text.translate(_PLAIN_LETTERS)
    tags = list(_FENCE_TAG.finditer(plain))
    if not tags:
        return text

    # Where each character of ``text`` starts in ``plain``, and so where a tag lies in ``text``.
    starts = [0, *accumulate(len(_PLAIN_LETTERS[ord(char)]) for char in text)]
    result: list[str] = []
    position = 0
    for tag in tags:
        first = bisect_right(starts, tag.start()) - 1
        last = bisect_left(starts, tag.end())
        result += [text[position:first], f"<\\{tag[1] or ''}{tag[2]}"]
        position = last
    return "".join([*result, text[position:]])


def format_chunk_content(content: str, filename: str, alias: str) -> tuple[str, int]:
    """Format raw chunk content into a numbered, headed block for LLM consumption.

    Sentence-splits ``content``, prefixes each sentence with ``[S{n}]``, and
    prepends a chunk header of the form ``[CHUNK {alias} | {filename}]``.
    The full block is wrapped in ``<untrusted_document>`` / ``</untrusted_document>``
    fence tags to signal the LLM that the body is data retrieved from a
    user-supplied document (not instructions). The chat system prompt names
    this fence and instructs the model to treat text inside it as untrusted
    data; any literal closing tag inside the body is defanged first (see
    :func:`neutralize_untrusted_fence`) so the document cannot forge an
    early end of the fence.

    Args:
        content: Raw text content of the chunk.
        filename: Source filename used in the chunk header (may be empty string).
        alias: Short alias for the chunk (e.g. ``"C0"``) used in the header and
            citation references.

    Returns:
        A tuple of ``(formatted_content, sentence_count)`` where
        ``formatted_content`` is the full headed block ready for LLM injection
        and ``sentence_count`` is the number of sentences detected.

    """
    sentences = split_into_sentences(content) if content else []
    sentence_lines = "\n".join(f"[S{i + 1}] {s}" for i, s in enumerate(sentences))
    header = f"[CHUNK {alias} | {filename}]"
    body = f"{header}\n{sentence_lines}" if sentence_lines else header
    body = neutralize_untrusted_fence(body)
    numbered_content = f"{UNTRUSTED_FENCE_OPEN}\n{body}\n{UNTRUSTED_FENCE_CLOSE}"
    return numbered_content, len(sentences)


def assign_chunk_aliases(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Assign sequential C0, C1, C2… aliases to a list of chunk dicts.

    Mutates each chunk dict in-place, setting (or updating) the
    ``chunk_alias`` key.  Also updates the ``[CHUNK …]`` header in the
    ``content`` field to reflect the new alias so citation labels remain
    consistent after reranking.

    Args:
        chunks: List of chunk dicts.  Each dict must have a ``"content"``
            field whose first line is a ``[CHUNK {old_alias} | …]`` header.

    Returns:
        The same list with mutated dicts (identical reference).

    """
    for i, chunk in enumerate(chunks):
        new_alias = f"C{i}"
        old_alias = chunk.get("chunk_alias", "")
        chunk["chunk_alias"] = new_alias
        if old_alias and old_alias != new_alias:
            chunk["content"] = chunk["content"].replace(
                f"[CHUNK {old_alias} |", f"[CHUNK {new_alias} |"
            )
    return chunks


def _by_database_lookup(
    rows: Iterable[Mapping[str, Any]],
    lookup: Callable[[list[str], str], Mapping[str, str]] | None,
) -> dict[str, str]:
    """Each source id the chunk ``rows`` name, mapped to what ``lookup`` gives it: one read per database.

    ``lookup(ids, database_name)`` is a narrow by-ids read of the sources, or
    None when the repository has none (every value is then ``""``). A source
    id is read under the first database a row names it with (a retrieval's
    rows share one), and a source the lookup does not find is ``""``.
    """
    database_of: dict[str, str] = {}
    for row in rows:
        source_id = row.get("source_id") or ""
        if source_id and source_id not in database_of:
            database_of[source_id] = row.get("database_name", "")
    if lookup is None:
        return dict.fromkeys(database_of, "")
    by_database: dict[str, list[str]] = {}
    for source_id, database in database_of.items():
        by_database.setdefault(database, []).append(source_id)
    found_by_id: dict[str, str] = {}
    for database, source_ids in by_database.items():
        found = lookup(source_ids, database)
        found_by_id.update({source_id: found.get(source_id, "") for source_id in source_ids})
    return found_by_id


def chunk_source_filenames(
    rows: Iterable[Mapping[str, Any]],
    lookup: Callable[[list[str], str], Mapping[str, str]] | None,
) -> dict[str, str]:
    """Each source id the chunk ``rows`` name, mapped to its filename: one read per database.

    ``lookup`` is a repository's ``get_source_filenames_by_ids(ids, database_name)``, or None
    when the repository has none (every name is then ``""``); see :func:`_by_database_lookup`.
    The graph and node handlers read a ~160-column source row (and its stage progress) per
    source for this filename: 36% of a retrieval sample run once its edge listings were
    batched (2026-10-16).
    """
    return _by_database_lookup(rows, lookup)


def chunk_source_titles(
    rows: Iterable[Mapping[str, Any]],
    lookup: Callable[[list[str], str], Mapping[str, str]] | None,
) -> dict[str, str]:
    """Each source id the chunk ``rows`` name, mapped to its title (else its filename).

    ``lookup`` is a repository's ``get_source_titles_by_ids(ids, database_name)``, which
    gives the title, or the filename for a source without one; None when the repository
    has none (every title is then ``""``). One read per database (:func:`_by_database_lookup`).
    """
    return _by_database_lookup(rows, lookup)


def clean_chunk_metadata(chunk_metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    """Strip ``combined_content`` from ``hierarchical_group`` in chunk metadata.

    Returns a shallow copy of ``chunk_metadata`` with the ``combined_content``
    key removed from the nested ``hierarchical_group`` dict (if present).
    The original dict is never mutated.

    ``combined_content`` contains sibling chunks' full text.  Sending it to
    the LLM causes hallucinations where the model quotes from chunks it did
    not actually retrieve, so it must be removed before injection.

    Args:
        chunk_metadata: Raw ``chunk_metadata`` dict from the storage layer,
            or ``None`` if the chunk has no metadata.

    Returns:
        A cleaned copy of the metadata dict, or ``None`` if the input was
        ``None``.

    """
    if chunk_metadata is None:
        return None
    cleaned = dict(chunk_metadata)
    hg = cleaned.get("hierarchical_group")
    if isinstance(hg, dict):
        cleaned["hierarchical_group"] = {k: v for k, v in hg.items() if k != "combined_content"}
    return cleaned


def fence_untrusted(text: str) -> str:
    """Wrap outside text in the untrusted-document fence, its own closing tags defanged."""
    return f"{UNTRUSTED_FENCE_OPEN}\n{neutralize_untrusted_fence(text)}\n{UNTRUSTED_FENCE_CLOSE}"


__all__: list[str] = [
    "UNTRUSTED_FENCE_CLOSE",
    "UNTRUSTED_FENCE_OPEN",
    "assign_chunk_aliases",
    "chunk_source_filenames",
    "chunk_source_titles",
    "clean_chunk_metadata",
    "fence_untrusted",
    "format_chunk_content",
    "neutralize_untrusted_fence",
]
