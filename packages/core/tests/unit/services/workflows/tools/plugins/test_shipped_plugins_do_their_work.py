# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What the shipped tool plugins answer, for the ones no workflow could reach before."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.services.workflows.tools.engine import ToolExecutionContext, execute_tool
from chaoscypher_core.services.workflows.tools.plugins import http_request_plugin
from chaoscypher_core.services.workflows.tools.plugins.ai_extract_json_plugin import (
    ExtractJsonPlugin,
)
from chaoscypher_core.services.workflows.tools.plugins.ai_generate_embedding_plugin import (
    EmbeddingPlugin,
)
from chaoscypher_core.services.workflows.tools.plugins.ai_prompt_plugin import PromptPlugin
from chaoscypher_core.services.workflows.tools.plugins.ai_vector_search_plugin import SearchPlugin
from chaoscypher_core.services.workflows.tools.plugins.http_request_plugin import RequestPlugin
from chaoscypher_core.services.workflows.tools.plugins.logic_conditional_plugin import (
    evaluate_condition,
)
from chaoscypher_core.settings import EngineSettings


@pytest.mark.parametrize(
    ("condition", "holds"),
    [
        (True, True),
        (0, False),
        ([1], True),
        (None, False),
        ("true", True),
        ("False", False),
        ("", False),
        ("5 > 3", True),
        ("1 < 2 < 2", False),
        ("-1 <= 0", True),
        ("'tea' == 'tea' and not 2 in [1, 3]", True),
        ("false or 'a' != 'a'", False),
        ("'false'", False),
        ("'False' and true", False),
        ("'false' or '0' or 'null' or ' '", False),
        ("not 'false' and 'true' and 'Paris'", True),
    ],
)
def test_a_condition(condition: Any, holds: bool) -> None:
    assert evaluate_condition(condition) is holds


@pytest.mark.parametrize(
    "condition", ["Paris", "5 >", "1 is 1", "'a' > 3", "__import__('os')", "(1).real"]
)
def test_text_that_is_no_condition_is_refused(condition: str) -> None:
    """Read as false, it would take the other branch without a word."""
    with pytest.raises(ValidationError, match="condition"):
        evaluate_condition(condition)


_RULE = {"field": "{{steps.s1.status}}", "operator": "equals", "value": "done"}


@pytest.mark.parametrize("condition", [_RULE, {"and": [_RULE, _RULE]}, {"or": [_RULE, _RULE]}])
def test_the_rules_of_the_old_builder_are_refused(condition: Any) -> None:
    """An object is there, so they held whatever the rules said."""
    with pytest.raises(ValidationError, match="Write it as text"):
        evaluate_condition(condition)


def test_any_other_object_counts_by_its_truth() -> None:
    assert evaluate_condition({"and": 1, "status": "done"}) is True
    assert evaluate_condition({}) is False


def _context(**kwargs: Any) -> ToolExecutionContext:
    return ToolExecutionContext(**{"graph_manager": MagicMock(), **kwargs})


@pytest.mark.asyncio
async def test_extract_json_answers_with_extracted_data() -> None:
    extractor = SimpleNamespace(
        extract_structured=AsyncMock(return_value={"city": "Lyon", "_metadata": {"attempts": 1}})
    )
    context = _context(
        llm_service=MagicMock(), settings=EngineSettings(), structured_extractor=extractor
    )

    answer = await ExtractJsonPlugin().execute({"text": "x", "json_schema": {}}, context)

    assert answer == {"extracted_data": {"city": "Lyon"}, "_metadata": {"attempts": 1}}


@pytest.mark.asyncio
async def test_embedding_a_node_saves_and_indexes_its_vector() -> None:
    node = SimpleNamespace(id="n1", label="Ada", properties={}, embedding=[0.1, 0.2])
    graph = MagicMock()
    graph.get_node.return_value = node
    search = MagicMock()
    provider = SimpleNamespace(
        model_name="m",
        batch_embed=AsyncMock(return_value=SimpleNamespace(embeddings=[[0.1, 0.2]])),
    )
    context = _context(graph_manager=graph, search_repository=search, embedding_provider=provider)

    answer = await EmbeddingPlugin().execute({"entity_id": "n1", "entity_type": "node"}, context)

    graph.update_node_embeddings_batch.assert_called_once_with({"n1": [0.1, 0.2]})
    search.index_nodes_batch.assert_called_once_with([node])
    assert (answer["success"], answer["embedding"], answer["model"]) == (True, [0.1, 0.2], "m")


@pytest.mark.asyncio
async def test_vector_search_reads_the_search_repository() -> None:
    nodes = [
        SimpleNamespace(id=f"n{i}", template_id=t, model_dump=lambda mode, i=i: {"id": f"n{i}"})
        for i, t in enumerate(["concept", "concept", "person"])
    ]
    graph = MagicMock()
    graph.get_nodes_batch.return_value = nodes
    search = SimpleNamespace(
        hybrid_search=AsyncMock(return_value=[("n0", 1.0), ("n1", 0.6), ("n2", 0.5)])
    )
    context = _context(graph_manager=graph, search_repository=search)

    answer = await SearchPlugin().execute(
        {"query": "ada", "limit": 1, "template_id": "person"}, context
    )

    assert answer == {"nodes": [{"id": "n2"}], "similarities": [0.5]}
    assert search.hybrid_search.await_args.kwargs["item_type"] == "node"
    assert search.hybrid_search.await_args.kwargs["k"] > 1
    graph.get_nodes_batch.assert_called_once_with(["n0", "n1", "n2"], include_embedding=False)


@pytest.mark.asyncio
async def test_vector_search_embeds_the_query_with_the_provider_it_is_given() -> None:
    provider = SimpleNamespace(embed=AsyncMock())
    search = SimpleNamespace(hybrid_search=AsyncMock(return_value=[]))
    settings = EngineSettings()
    build = MagicMock(return_value=provider)
    context = _context(search_repository=search, settings=settings, build_embedding_provider=build)

    await SearchPlugin().execute({"query": "ada"}, context)

    build.assert_called_once_with(settings)
    assert search.hybrid_search.await_args.kwargs["embedding_provider_callback"] is provider.embed


def _llm(*replies: str) -> Any:
    """A queue that answers each chat with the next reply."""
    settings = MagicMock()
    settings.llm.chat_provider = "ollama"
    settings.llm.ollama_chat_model = "a-model"
    settings.timeouts.llm_chat_wait = 1
    answers = [{"content": reply, "usage": {"total_tokens": 7}} for reply in replies]
    return SimpleNamespace(
        settings=settings,
        queue_operation=AsyncMock(return_value="task"),
        wait_for_result=AsyncMock(side_effect=answers),
    )


@pytest.mark.asyncio
async def test_a_prompt_names_its_model_and_counts_its_tokens() -> None:
    text = await PromptPlugin().execute({"prompt": "hi"}, _context(llm_service=_llm("hello")))
    assert text == {"result": "hello", "model": "a-model", "tokens_used": 7}

    parsed = await PromptPlugin().execute(
        {"prompt": "hi", "output_format": "json"}, _context(llm_service=_llm('{"a": 1}'))
    )
    assert (parsed["result"], parsed["a"]) == ({"a": 1}, 1)
    assert parsed["_metadata"] == {"model": "a-model", "tokens_used": 7}


@pytest.mark.asyncio
async def test_a_model_that_answers_success_false_does_not_fail_its_step() -> None:
    """The keys of a JSON answer are the model's; a failed step is retried and paid for again."""
    llm = _llm('{"success": false, "error": "no date in the text"}')

    answer = await execute_tool(
        "ai.prompt",
        {"prompt": "hi", "output_format": "json"},
        graph_manager=MagicMock(),
        llm_service=llm,
    )

    assert (answer["success"], answer["error"]) == (False, "no date in the text")
    llm.queue_operation.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replies", "expected"),
    [
        (
            ['{"summary": null, "x": [1]}', '{"summary": "s", "x": [2]}'],
            {"summary": "s", "x": [1, 2]},
        ),
        (["[1]", '{"a": 2}'], [1, {"a": 2}]),
    ],
)
async def test_chunked_json_takes_nulls_and_lists(replies: list[str], expected: Any) -> None:
    prompt = "Content:\n" + "\n\n".join(["a" * 30, "b" * 30])

    answer = await PromptPlugin().execute(
        {"prompt": prompt, "output_format": "json", "chunk_strategy": "full", "max_tokens": 10},
        _context(llm_service=_llm(*replies)),
    )

    assert answer["result"] == expected


@pytest.mark.asyncio
async def test_a_request_sends_a_list_as_json_and_waits_a_minute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    class _Client:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        @contextlib.asynccontextmanager
        async def stream(self, **kwargs: Any) -> AsyncIterator[httpx.Response]:
            seen.update(kwargs)
            yield httpx.Response(200, json=[])

    monkeypatch.setattr(http_request_plugin, "resolve_pinned_ip", lambda *_a, **_k: "203.0.113.5")
    monkeypatch.setattr(http_request_plugin.httpx, "AsyncClient", _Client)

    await RequestPlugin().execute(
        {"url": "https://example.com/", "method": "POST", "body": [1, 2]},
        _context(llm_service=_llm()),
    )

    assert seen["json"] == [1, 2]
    assert seen["timeout"].read == 60
