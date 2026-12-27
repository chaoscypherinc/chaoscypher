# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Document Tool Handlers: which documents and tags there are to search."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.services.graph.management.source import SourceService
from chaoscypher_core.services.sources.listing import DOCUMENTS_PER_PAGE, document_page
from chaoscypher_core.services.workflows.tools.engine.handlers.decorators import tool_handler
from chaoscypher_core.utils.one_line import one_line


if TYPE_CHECKING:
    from chaoscypher_core.settings import EngineSettings


MOST_TAGS = 200
"""How many tags one answer names; the rest are only counted."""


class DocumentToolHandlers:
    """The document list of one database, as the search tools see it."""

    def __init__(self, source_storage: Any | None, database_name: str, settings: EngineSettings):
        """Initialize document tool handlers.

        Args:
            source_storage: The storage that holds the documents; None in an
                executor built without one, where the tool says so.
            database_name: The database to list.
            settings: Gives the largest page and the longest summary.
        """
        self.source_storage = source_storage
        self.database_name = database_name
        self.settings = settings

    @tool_handler("list_documents_failed")
    async def list_documents(
        self,
        tags: list[str] | None = None,
        match: str = "any",
        limit: int = DOCUMENTS_PER_PAGE,
        offset: int = 0,
        source_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """One page of the documents a search would read, and the tags in use among them all.

        Args:
            tags: Only documents carrying these.
            match: ``any`` or ``all`` of ``tags``.
            limit: Documents per page.
            offset: Documents to skip.
            source_ids: The chat's source scope; None means every document.

        Returns:
            MCP's ``list_documents`` answer with every title, summary and tag
            cleaned by :func:`one_line`, plus ``tags_in_use`` (the
            :data:`MOST_TAGS` most used) and ``tags_left_out`` (how many more
            there are); or the refusal in the rule's words.
        """
        if self.source_storage is None:
            return {"success": False, "error": "This chat has no document storage to list"}
        service = SourceService(
            repository=self.source_storage,
            database_name=self.database_name,
            settings=self.settings,
        )
        try:
            page = document_page(
                service,
                {"tags": tags or [], "match": match, "limit": limit, "offset": offset},
                most=self.settings.pagination.max_page_size,
                source_ids=source_ids,
                enabled_only=True,
            )
        except ValidationError as refused:
            return {"success": False, "error": refused.message}
        in_use = self.source_storage.document_tag_counts(
            self.database_name, source_ids=source_ids, enabled_only=True
        )
        summary_chars = self.settings.source_processing.summary_max_chars
        return {
            **page,
            "documents": [
                {
                    **document,
                    "title": one_line(document["title"]),
                    "summary": one_line(document["summary"], max_chars=summary_chars) or None,
                    "tags": [one_line(tag) for tag in document["tags"]],
                }
                for document in page["documents"]
            ],
            "tags_in_use": [
                {**counted, "tag": one_line(counted["tag"])} for counted in in_use[:MOST_TAGS]
            ],
            "tags_left_out": max(0, len(in_use) - MOST_TAGS),
        }


__all__ = ["DocumentToolHandlers"]
