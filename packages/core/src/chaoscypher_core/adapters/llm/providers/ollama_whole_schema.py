# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What langchain-ollama leaves out of a request: nested tool schemas and the batch size.

**The batch size.** Ollama's API and the ``ollama`` client library take
``options.num_batch``; ``langchain_ollama.ChatOllama`` has no such field and ignores
the argument without a word. The client here adds it to the options of each chat.

**The whole schema of a tool parameter that is itself an object.** Ollama's API takes a nested schema, but the ``ollama`` client library's model of
a parameter has only ``type``, ``items``, ``description`` and ``enum`` and drops
everything else without a word: an object arrives with no fields.

Only a parameter with inner structure is put back. A flat one is sent as the
library sends it, without its ``default`` say, because a tool's schema is part of
the prompt and chat's measured answers were given to that one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Self

import langchain_ollama
from ollama import AsyncClient
from pydantic import model_validator


if TYPE_CHECKING:
    import httpx


_INNER_STRUCTURE = frozenset(
    {"properties", "required", "additionalProperties", "anyOf", "oneOf", "allOf", "$ref"}
)


def _properties(tool: Any) -> dict[str, Any]:
    """The parameters of a tool in the OpenAI shape, by name."""
    return (tool["function"].get("parameters") or {}).get("properties") or {}


class WholeSchemaClient(AsyncClient):
    """The library's client, except that nested tool parameters and the batch size arrive."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        tools: Sequence[Any] = (),
        *,
        num_batch: int | None = None,
    ) -> None:
        """Wrap an open connection.

        Args:
            client: The connection a library client already set up.
            tools: The tools of the one call this instance makes.
            num_batch: The batch size a chat asks for when its own options name none.
        """
        self._client = client
        self._tools = tools
        self._num_batch = num_batch

    async def chat(self, *args: Any, tools: Iterable[Any] | None = None, **kwargs: Any) -> Any:
        """Chat as the library does; an instance per call keeps parallel calls apart."""
        asked = list(tools or ())
        if self._num_batch is not None:
            kwargs["options"] = {"num_batch": self._num_batch, **dict(kwargs.get("options") or {})}
        call = WholeSchemaClient(self._client, asked)
        return await super(WholeSchemaClient, call).chat(*args, tools=asked, **kwargs)

    async def _request(self, cls: Any, *args: Any, **kwargs: Any) -> Any:
        """Put the nested parameters back into the request the library built."""
        if self._tools:
            for asked, sent in zip(self._tools, kwargs["json"]["tools"], strict=True):
                if not isinstance(asked, Mapping):
                    continue  # a function or the library's own Tool: no schema of ours to put back
                for name, schema in _properties(asked).items():
                    if isinstance(schema, dict) and not _INNER_STRUCTURE.isdisjoint(schema):
                        _properties(sent)[name] = schema
        return await super()._request(cls, *args, **kwargs)


class ChatOllama(langchain_ollama.ChatOllama):
    """LangChain's Ollama chat model over :class:`WholeSchemaClient`; its async calls only.

    Neither library has a public way in; ``test_ollama_whole_schema.py`` and
    ``test_ollama_batch_size.py`` read the request that goes out, so an upgrade that
    closes this one fails there.
    """

    num_batch: int | None = None
    """The batch size every request asks for; None leaves it to Ollama."""

    @model_validator(mode="after")
    def _use_whole_schema_client(self) -> Self:
        """Wrap the client the parent's own validator has just made."""
        self._async_client = WholeSchemaClient(
            self._async_client._client,  # noqa: SLF001
            num_batch=self.num_batch,
        )
        return self


__all__ = ["ChatOllama", "WholeSchemaClient"]
