# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""One page of the document list from an agent's arguments: MCP's and chat's ``list_documents``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.services.sources.tags import filter_tag_scope


if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from chaoscypher_core.services.graph.management.source import SourceService


DOCUMENTS_PER_PAGE = 50
"""``list_documents``' ``limit`` when the call names none."""


def _whole_number(args: Mapping[str, Any], key: str, *, default: int, least: int) -> int:
    """``args[key]`` as an int of at least ``least`` (``default`` when absent), else refused."""
    # Over MCP the schema (type, minimum) refuses these first; this guards the other callers.
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        msg = f"{key} is a whole number of at least {least}, not {value!r}"
        raise ValidationError(msg, field=key)
    return int(value)


def document_page(
    service: SourceService,
    args: Mapping[str, Any],
    *,
    most: int,
    source_ids: Sequence[str] | None = None,
    enabled_only: bool = False,
) -> dict[str, Any]:
    """The tool answer for one page, newest first, by tag when ``tags`` is given.

    Args:
        service: Lists the documents of its database.
        args: The call's ``tags``, ``match``, ``limit`` and ``offset``, unchecked.
        most: The largest page allowed (``pagination.max_page_size``).
        source_ids: Only these documents; None means every one.
        enabled_only: Leave out the documents switched off.

    Returns:
        ``{"success": True, "documents": [...], "total": n}``.

    Raises:
        ValidationError: An argument breaks its rule; the message says how.
    """
    limit = _whole_number(args, "limit", default=DOCUMENTS_PER_PAGE, least=1)
    if limit > most:
        msg = f"limit is at most {most}, not {limit}"
        raise ValidationError(msg, field="limit")
    offset = _whole_number(args, "offset", default=0, least=0)
    tags, match = filter_tag_scope(args.get("tags", []), str(args.get("match", "any")))
    documents, total = service.list_documents(
        tags=tags,
        match=match,
        limit=limit,
        offset=offset,
        source_ids=source_ids,
        enabled_only=enabled_only,
    )
    return {"success": True, "documents": documents, "total": total}


__all__ = ["DOCUMENTS_PER_PAGE", "document_page"]
