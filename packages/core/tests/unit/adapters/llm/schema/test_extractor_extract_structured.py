# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""End-to-end tests for StructuredExtractor.extract_structured and helpers.

These drive the async retry loop with a fake provider whose ``chat`` is an
async function returning a provider-style response dict (tool_calls /
content / usage / model). They cover:

- ``_extract_from_response`` (tool_calls dict / stringified / malformed;
  fallthrough to content parsing).
- ``_extract_from_content`` (parse; content-as-dict unwrap; empty ->
  ValueError; repair; truncated item recovery; was_truncated attr).
- ``extract_structured`` happy path; schema-validation retry then success;
  quality retry then accept; final return_with_errors; all-retries-exhausted
  -> RuntimeError; ModelCapabilityError re-raised; empty-response backoff
  invokes check_health (asyncio.sleep patched).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from chaoscypher_core.adapters.llm.schema.extractor import StructuredExtractor
from chaoscypher_core.exceptions import InvalidSchemaError, ModelCapabilityError


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeLLMSettings:
    """Minimal stand-in for settings.llm used by extract_structured."""

    def __init__(self) -> None:
        self.extraction_temperature = 0.1
        self.llm_max_retries = 3
        self.extraction_max_tokens = 1024
        self.chat_provider = "openai"
        self.thinking_for_extraction = False


class _FakeSettings:
    def __init__(self) -> None:
        self.llm = _FakeLLMSettings()


class _FakeProvider:
    """Fake chat provider.

    ``responses`` is a list of dicts returned in order from ``chat``; the
    last one is reused once exhausted. ``check_health`` returns ``healthy``.
    """

    def __init__(self, responses: list[Any], healthy: bool = True) -> None:
        self._responses = responses
        self._idx = 0
        self.healthy = healthy
        self.chat_calls: list[dict[str, Any]] = []
        self.health_calls = 0

    async def chat(self, **kwargs: Any) -> dict[str, Any]:
        self.chat_calls.append(kwargs)
        resp = self._responses[min(self._idx, len(self._responses) - 1)]
        self._idx += 1
        if isinstance(resp, Exception):
            raise resp
        return resp

    async def check_health(self) -> bool:
        self.health_calls += 1
        return self.healthy


class _FakeFactory:
    def __init__(self, provider: _FakeProvider, max_retries: int = 3) -> None:
        self.settings = _FakeSettings()
        self.settings.llm.llm_max_retries = max_retries
        self._provider = provider

    def get_chat_provider(self) -> _FakeProvider:
        return self._provider


def _tool_response(data: dict[str, Any], model: str = "test-model") -> dict[str, Any]:
    """Build a provider response carrying a tool call with dict arguments."""
    return {
        "tool_calls": [{"function": {"name": "ExtractStructuredData", "arguments": data}}],
        "content": "",
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        "model": model,
    }


def _make_extractor(provider: _FakeProvider, max_retries: int = 3) -> StructuredExtractor:
    return StructuredExtractor(_FakeFactory(provider, max_retries))


# A permissive schema that accepts entity/relationship style payloads.
_OPEN_SCHEMA: dict[str, Any] = {"type": "object"}

# A schema requiring a "name" string property at the root.
_REQUIRED_NAME_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"name": {"type": "string"}},
    "required": ["name"],
}


# ---------------------------------------------------------------------------
# _extract_from_response
# ---------------------------------------------------------------------------


def test_extract_from_response_tool_call_dict() -> None:
    ext = _make_extractor(_FakeProvider([]))
    result = _tool_response({"entities": [{"name": "A"}]})
    out = ext._extract_from_response(result, "ExtractStructuredData", "openai")
    assert out == {"entities": [{"name": "A"}]}


def test_extract_from_response_tool_call_unwraps_data_key() -> None:
    ext = _make_extractor(_FakeProvider([]))
    result = _tool_response({"data": {"entities": []}})
    out = ext._extract_from_response(result, "ExtractStructuredData", "openai")
    assert out == {"entities": []}


def test_extract_from_response_stringified_arguments() -> None:
    ext = _make_extractor(_FakeProvider([]))
    result = {
        "tool_calls": [{"function": {"arguments": '{"entities": [{"name": "B"}]}'}}],
        "content": "",
    }
    out = ext._extract_from_response(result, "ExtractStructuredData", "openai")
    assert out == {"entities": [{"name": "B"}]}


def test_extract_from_response_malformed_string_args_repaired() -> None:
    ext = _make_extractor(_FakeProvider([]))
    # Trailing comma -> initial json.loads fails -> repaired to valid JSON.
    result = {
        "tool_calls": [{"function": {"arguments": '{"entities": [],}'}}],
        "content": "",
    }
    out = ext._extract_from_response(result, "ExtractStructuredData", "openai")
    assert out == {"entities": []}


@pytest.mark.parametrize("arguments", ["not json at all !!!", "[1]"])
def test_extract_from_response_falls_through_to_content(arguments: str) -> None:
    ext = _make_extractor(_FakeProvider([]))
    # Unrepairable string args, or no object -> fall through to content parsing.
    result = {
        "tool_calls": [{"function": {"arguments": arguments}}],
        "content": '{"entities": [{"name": "C"}]}',
    }
    out = ext._extract_from_response(result, "ExtractStructuredData", "openai")
    assert out == {"entities": [{"name": "C"}]}


def test_extract_from_response_no_tool_calls_uses_content() -> None:
    ext = _make_extractor(_FakeProvider([]))
    result = {"tool_calls": [], "content": '{"x": 1}'}
    out = ext._extract_from_response(result, "ExtractStructuredData", "openai")
    assert out == {"x": 1}


# ---------------------------------------------------------------------------
# _extract_from_content
# ---------------------------------------------------------------------------


def test_extract_from_content_parses_json() -> None:
    ext = _make_extractor(_FakeProvider([]))
    out = ext._extract_from_content({"content": '{"a": 1}'})
    assert out == {"a": 1}


def test_extract_from_content_unwraps_data() -> None:
    ext = _make_extractor(_FakeProvider([]))
    out = ext._extract_from_content({"content": '{"data": {"a": 1}}'})
    assert out == {"a": 1}


def test_extract_from_content_content_as_dict_unwrap() -> None:
    ext = _make_extractor(_FakeProvider([]))
    out = ext._extract_from_content({"content": {"content": '{"a": 9}'}})
    assert out == {"a": 9}


def test_extract_from_content_empty_raises_value_error() -> None:
    ext = _make_extractor(_FakeProvider([]))
    with pytest.raises(ValueError, match="empty response"):
        ext._extract_from_content({"content": ""})


def test_extract_from_content_repairs_malformed() -> None:
    ext = _make_extractor(_FakeProvider([]))
    # Trailing comma -> initial parse fails -> repair succeeds.
    out = ext._extract_from_content({"content": '{"a": 1,}'})
    assert out == {"a": 1}


def test_extract_from_content_truncated_item_recovery() -> None:
    ext = _make_extractor(_FakeProvider([]))
    # Truncated items array that standard repair cannot fully fix -> item
    # recovery extracts the complete items before the cut.
    content = '{"items": [{"a": 1}, {"b": 2}, {"c": "incomplete'
    out = ext._extract_from_content({"content": content})
    assert out == {"items": [{"a": 1}, {"b": 2}]}


def test_extract_from_content_was_truncated_attr_on_error() -> None:
    ext = _make_extractor(_FakeProvider([]))
    # Garbage that triggers truncation detection (unbalanced) and stays
    # invalid after repair; no "items" key so no recovery.
    content = '{"k": "v" "broken'  # odd quotes + unbalanced brace
    with pytest.raises(ValueError) as exc_info:
        ext._extract_from_content({"content": content})
    assert getattr(exc_info.value, "was_truncated", None) is True


# ---------------------------------------------------------------------------
# extract_structured - async retry loop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_extract_structured_happy_path() -> None:
    provider = _FakeProvider([_tool_response({"name": "Alice"})])
    ext = _make_extractor(provider)
    out = await ext.extract_structured(
        text="some text",
        json_schema=_REQUIRED_NAME_SCHEMA,
        enable_quality_check=False,
    )
    assert out["name"] == "Alice"
    assert out["_metadata"]["success"] is True
    assert out["_metadata"]["model"] == "test-model"
    assert provider.chat_calls  # provider was called


@pytest.mark.asyncio
async def test_extract_structured_schema_retry_then_success() -> None:
    # First response violates required "name", second is valid.
    provider = _FakeProvider(
        [
            _tool_response({"wrong": "field"}),
            _tool_response({"name": "Bob"}),
        ]
    )
    ext = _make_extractor(provider)
    out = await ext.extract_structured(
        text="t",
        json_schema=_REQUIRED_NAME_SCHEMA,
        enable_quality_check=False,
    )
    assert out["name"] == "Bob"
    assert out["_metadata"]["success"] is True
    assert out["_metadata"]["attempts"] == 2
    assert len(provider.chat_calls) == 2


@pytest.mark.asyncio
async def test_extract_structured_quality_retry_then_accept() -> None:
    # First response has many entities with empty descriptions (issue ratio
    # over the 0.3 threshold) -> quality retry. Second is clean -> accept.
    bad_entities = {
        "entities": [{"name": f"E{i}", "type": "T", "description": ""} for i in range(5)],
        "relationships": [],
    }
    good_entities = {
        "entities": [
            {
                "name": "Solid",
                "type": "Concept",
                "description": "A complete and well punctuated description here.",
            }
        ],
        "relationships": [],
    }
    provider = _FakeProvider([_tool_response(bad_entities), _tool_response(good_entities)])
    ext = _make_extractor(provider)
    out = await ext.extract_structured(
        text="t",
        json_schema=_OPEN_SCHEMA,
        enable_quality_check=True,
    )
    assert out["_metadata"]["success"] is True
    assert len(provider.chat_calls) == 2
    assert out["entities"][0]["name"] == "Solid"


@pytest.mark.asyncio
async def test_extract_structured_final_return_with_errors() -> None:
    # Always invalid against required schema; max_retries small so the final
    # attempt returns the data with success=False rather than raising.
    provider = _FakeProvider([_tool_response({"wrong": "x"})])
    ext = _make_extractor(provider, max_retries=1)
    out = await ext.extract_structured(
        text="t",
        json_schema=_REQUIRED_NAME_SCHEMA,
        enable_quality_check=False,
    )
    assert out["_metadata"]["success"] is False
    assert out["_metadata"]["validation_errors"]
    # initial attempt + 1 retry = 2 chat calls.
    assert len(provider.chat_calls) == 2


@pytest.mark.asyncio
async def test_a_schema_no_answer_can_fit_is_not_asked_for_twice() -> None:
    provider = _FakeProvider([_tool_response({"name": "Alice"})])
    with pytest.raises(InvalidSchemaError, match="refers to itself"):
        await _make_extractor(provider).extract_structured(text="t", json_schema={"$ref": "#"})
    assert len(provider.chat_calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("schema", [{"type": "no-such-type"}, {"properties": "name"}, None])
async def test_a_malformed_schema_costs_no_model_call(schema: Any) -> None:
    provider = _FakeProvider([_tool_response({"name": "Alice"})])
    with pytest.raises(InvalidSchemaError, match="is not valid"):
        await _make_extractor(provider).extract_structured(text="t", json_schema=schema)
    assert provider.chat_calls == []


@pytest.mark.asyncio
async def test_extract_structured_all_retries_exhausted_raises_runtime() -> None:
    # Every attempt raises a non-capability, non-empty error -> after retries
    # exhausted, RuntimeError is raised.
    provider = _FakeProvider([ValueError("boom parse error")])
    ext = _make_extractor(provider, max_retries=1)
    with pytest.raises(RuntimeError, match="Failed to extract valid JSON"):
        await ext.extract_structured(
            text="t",
            json_schema=_OPEN_SCHEMA,
            enable_quality_check=False,
        )
    assert len(provider.chat_calls) == 2


@pytest.mark.asyncio
async def test_extract_structured_capability_error_reraised() -> None:
    err = ModelCapabilityError("model cannot do tools")
    provider = _FakeProvider([err])
    ext = _make_extractor(provider, max_retries=3)
    with pytest.raises(ModelCapabilityError):
        await ext.extract_structured(
            text="t",
            json_schema=_OPEN_SCHEMA,
            enable_quality_check=False,
        )
    # No retry on capability error -> exactly one chat call.
    assert len(provider.chat_calls) == 1


@pytest.mark.asyncio
async def test_extract_structured_empty_response_backoff_calls_check_health() -> None:
    # First response is empty content (no tool calls) -> ValueError("empty
    # response...") -> backoff path invokes check_health. Provider healthy ->
    # brief pause (asyncio.sleep patched). Second response succeeds.
    empty = {"tool_calls": [], "content": "", "usage": {}, "model": "m"}
    provider = _FakeProvider([empty, _tool_response({"name": "Recovered"})], healthy=True)
    ext = _make_extractor(provider)
    with patch(
        "chaoscypher_core.adapters.llm.schema.extractor.asyncio.sleep",
        new=AsyncMock(),
    ) as sleep_mock:
        out = await ext.extract_structured(
            text="t",
            json_schema=_REQUIRED_NAME_SCHEMA,
            enable_quality_check=False,
        )
    assert out["name"] == "Recovered"
    assert provider.health_calls == 1
    sleep_mock.assert_awaited()


@pytest.mark.asyncio
async def test_extract_structured_empty_response_unhealthy_backoff() -> None:
    # Provider reports unhealthy -> exponential backoff branch taken.
    empty = {"tool_calls": [], "content": "", "usage": {}, "model": "m"}
    provider = _FakeProvider([empty, _tool_response({"name": "Late"})], healthy=False)
    ext = _make_extractor(provider)
    with patch(
        "chaoscypher_core.adapters.llm.schema.extractor.asyncio.sleep",
        new=AsyncMock(),
    ) as sleep_mock:
        out = await ext.extract_structured(
            text="t",
            json_schema=_REQUIRED_NAME_SCHEMA,
            enable_quality_check=False,
        )
    assert out["name"] == "Late"
    assert provider.health_calls == 1
    sleep_mock.assert_awaited()


@pytest.mark.asyncio
async def test_extract_structured_resolves_settings_defaults() -> None:
    # temperature/max_retries/max_tokens default from settings.llm; verify the
    # chat call received the capped temperature and the configured max_tokens.
    provider = _FakeProvider([_tool_response({"name": "Z"})])
    ext = _make_extractor(provider)
    await ext.extract_structured(
        text="t",
        json_schema=_REQUIRED_NAME_SCHEMA,
        enable_quality_check=False,
    )
    call = provider.chat_calls[0]
    assert call["max_tokens"] == 1024
    assert call["temperature"] == 0.1
    assert call["stream"] is False


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))


# ---------------------------------------------------------------------------
# What a repair lost
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "truncated", "dropped"),
    [
        ('{"items": [{"name": "A"}]}', False, 0),
        ('{"items": [{"name": "A"}, {"name": "B"', True, 1),
        ('{"items": [{"name": "A"}, {"name" "B" oops}, {"name": "C"}, {"na', True, 2),
    ],
)
async def test_the_metadata_says_what_a_repair_lost(
    content: str, truncated: bool, dropped: int
) -> None:
    """A repaired truncated answer was reported as a full success."""
    response = {"content": content, "usage": {}, "model": "m", "finish_reason": "stop"}
    out = await _make_extractor(_FakeProvider([response]), 0).extract_structured(
        "text", _OPEN_SCHEMA, enable_quality_check=False
    )
    assert out["_metadata"]["truncated"] is truncated
    assert out["_metadata"]["items_dropped"] == dropped


@pytest.mark.asyncio
async def test_an_answer_the_token_limit_cut_is_reported_truncated() -> None:
    response = {**_tool_response({"name": "A"}), "finish_reason": "length"}
    out = await _make_extractor(_FakeProvider([response]), 0).extract_structured(
        "text", _OPEN_SCHEMA, enable_quality_check=False
    )
    assert out["_metadata"]["truncated"] is True


# ---------------------------------------------------------------------------
# An answer that was cut off
# ---------------------------------------------------------------------------

_PEOPLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "people": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "city": {"type": "string"}},
                "required": ["name"],
            },
        }
    },
    "required": ["people"],
}
_WHOLE = '{"people": [{"name": "A", "city": "X"}, {"name": "B", "city": "Y"}]}'
_CUT_AT_TWO = '{"people": [{"name": "A", "city": "X"}, {"name": "B", "ci'
_CUT_AT_ONE = '{"people": [{"name": "A", "ci'
_CUT_AND_UNFIT = '{"peo'


def _cut_or_not(content: str) -> dict[str, Any]:
    return {"content": content, "usage": {}, "model": "m", "finish_reason": "stop"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answers", "calls", "names", "truncated", "dropped"),
    [
        pytest.param([_CUT_AT_TWO, _WHOLE], 2, ["A", "B"], False, 0, id="first"),
        pytest.param(["no", _CUT_AT_TWO, _WHOLE], 3, ["A", "B"], False, 0, id="middle"),
        pytest.param(["no", "no", _CUT_AT_TWO], 3, ["A", "B"], True, 1, id="last"),
        pytest.param([_CUT_AT_TWO, "no", "no"], 3, ["A", "B"], True, 1, id="then-none"),
        pytest.param([_CUT_AT_TWO, "{}", "{}"], 3, ["A", "B"], True, 1, id="then-unfit"),
        # A second cut answer that is no fuller ends it: more tries would be cut as well.
        pytest.param([_CUT_AT_TWO, _CUT_AT_TWO], 2, ["A", "B"], True, 1, id="cut-again"),
        pytest.param([_CUT_AT_TWO, _CUT_AT_ONE], 2, ["A", "B"], True, 1, id="cut-sooner"),
        pytest.param([_CUT_AT_TWO, _CUT_AND_UNFIT], 2, ["A", "B"], True, 1, id="cut-unfit"),
        pytest.param([_CUT_AT_ONE, _CUT_AT_TWO, _WHOLE], 3, ["A", "B"], False, 0, id="cut-later"),
        # A whole answer wins unless the cut one held more.
        pytest.param([_CUT_AT_TWO, '{"people": []}'], 2, ["A", "B"], True, 1, id="whole-empty"),
        pytest.param(
            [_CUT_AT_TWO, '{"people": [{"name": "A", "city": "X"}]}'],
            2,
            ["A", "B"],
            True,
            1,
            id="whole-shorter",
        ),
        pytest.param(
            [_CUT_AT_TWO, '{"people": [{"name": "A", "city": "X"}, {"name": "C"}]}'],
            2,
            ["A", "C"],
            False,
            0,
            id="whole-as-full",
        ),
    ],
)
async def test_a_cut_answer_is_asked_for_again_while_tries_are_left(
    answers: list[str], calls: int, names: list[str], truncated: bool, dropped: int
) -> None:
    provider = _FakeProvider([_cut_or_not(answer) for answer in answers])
    out = await _make_extractor(provider, 2).extract_structured("text", _PEOPLE_SCHEMA)
    assert len(provider.chat_calls) == calls
    assert [person["name"] for person in out["people"]] == names
    metadata = out["_metadata"]
    assert (metadata["success"], metadata["truncated"]) == (True, truncated)
    assert metadata["items_dropped"] == dropped
    assert metadata["validation_errors"] == []


@pytest.mark.asyncio
async def test_cut_answers_that_never_fit_the_schema_cost_two_calls() -> None:
    provider = _FakeProvider([_cut_or_not(_CUT_AND_UNFIT)])
    out = await _make_extractor(provider, 3).extract_structured("text", _PEOPLE_SCHEMA)
    assert len(provider.chat_calls) == 2
    assert (out["_metadata"]["success"], out["_metadata"]["truncated"]) == (False, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("last", ['{"entities": [{"na', "no"])
async def test_an_answer_sent_back_for_quality_and_returned_says_what_was_wrong(last: str) -> None:
    sent_back = '{"entities": [{"name": "A"}]}'
    provider = _FakeProvider([_cut_or_not(sent_back), _cut_or_not(last)])
    out = await _make_extractor(provider, 1).extract_structured("text", _OPEN_SCHEMA)
    assert out["entities"] == [{"name": "A"}]
    assert out["_metadata"]["truncated"] is False
    assert out["_metadata"]["validation_errors"] == [
        "Entity 'A' has empty description",
        "Entity 'A' missing 'type' field",
    ]


@pytest.mark.asyncio
async def test_a_retry_after_a_cut_answer_asks_for_every_item() -> None:
    """It asked for the most important ones only: a shorter answer that said nothing was lost."""
    provider = _FakeProvider([_cut_or_not("{"), _cut_or_not(_CUT_AT_TWO), _cut_or_not(_WHOLE)])
    await _make_extractor(provider, 2).extract_structured("text", _PEOPLE_SCHEMA)
    assert len(provider.chat_calls) == 3
    for call in provider.chat_calls[1:]:
        asked = call["messages"][-1]["content"]
        assert asked.count("incomplete/truncated") == 1
        assert "every item" in asked
        assert "MOST IMPORTANT" not in asked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        _cut_or_not('{"people": [{"name": "A"},'),
        _cut_or_not('{"people": [{"name": "A"}], "ci'),
        {**_tool_response({"people": [{"name": "A"}]}), "finish_reason": "length"},
    ],
)
async def test_a_cut_that_shows_no_half_written_item_leaves_the_count_unknown(
    response: dict[str, Any],
) -> None:
    out = await _make_extractor(_FakeProvider([response]), 0).extract_structured(
        "text", _PEOPLE_SCHEMA
    )
    assert out["people"] == [{"name": "A"}]
    assert out["_metadata"]["truncated"] is True
    assert out["_metadata"]["items_dropped"] is None
