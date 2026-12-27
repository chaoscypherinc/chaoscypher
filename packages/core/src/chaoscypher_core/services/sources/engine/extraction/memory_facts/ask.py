# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""One question to the extraction model, retried once when its answer is unusable.

The first try asks with the pinned decoding (temperature 0, the configured seed), so its
answer is reproducible. The completion cache never stores it: a memory is linked inside
``private_text()``, and a kept answer would outlive the memory's forget. An unusable answer is
asked again once, on the extraction retry ladder's temperature rung
(:func:`~chaoscypher_core.services.sources.engine.extraction.chunk_failures.decode_fallback`,
step 2 and up: a small temperature, the next seed, a repeat penalty):

- the ladder's first rung (same temperature, next seed) would give the same answer, since a
  model decoding at temperature 0 decodes greedily and the seed has no effect
  (``utils/decoding.py``);
- a corrective prompt would be pinned too, and fail the same way every time;
- a call above temperature 0 is sampled, and its seed moves on with each failed link of the memory
  (``recovery_attempts``), so every relink asks afresh.

The retry's answer is read when ``accept_retry`` takes it (an extraction answer with any
fact line, a check answer of any kind; a retry cut at the token cap loses its last line
first), else a second unusable answer raises
:class:`~chaoscypher_core.exceptions.FactAnswerUnusable`, naming why.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import FactAnswerUnusable
from chaoscypher_core.services.sources.engine.extraction.chunk_failures import (
    decode_fallback,
    decoding_applied,
    provider_seed_honoured,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.prompt import (
    SYSTEM_PROMPT,
)


if TYPE_CHECKING:
    from chaoscypher_core.settings import EngineSettings


logger = structlog.get_logger(__name__)

CLEAN_FINISH: frozenset[str | None] = frozenset({"stop", "unknown", None})
"""Finish reasons of an answer that may be read: ``stop``, and a provider that names none
(None) or says ``unknown``. ``length`` (cut at the token cap) and any other reason make the
answer unusable: it is asked again once."""
CUT_FINISH = "length"
"""The finish reason of an answer cut at the token cap: its last line is never read."""
RETRY_STEP = 2
"""The ladder step the retry asks at: the temperature rung (step 1 is the seed-only rung)."""


@dataclass(frozen=True)
class Answer:
    """A usable answer, and whether it took the retry."""

    text: str
    retried: bool


def _read(response: Any) -> tuple[str, str | None]:
    """``(content, finish_reason)`` of a provider's answer: a dict or a response model."""
    if isinstance(response, dict):
        return str(response.get("content") or ""), response.get("finish_reason")
    return str(getattr(response, "content", "") or ""), getattr(response, "finish_reason", None)


def without_last_line(text: str) -> str:
    """``text`` without its last non-blank line: the line a length cut may have cut.

    A cut line can look whole and still be cut in its words or its number ("|1" of "|12").
    """
    lines = text.rstrip().splitlines()
    return "\n".join(lines[:-1])


async def _chat(provider: Any, prompt: str, settings: EngineSettings, temperature: float) -> Any:
    """One non-streamed extraction call: the system prompt, then the prompt."""
    return await provider.chat(
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        tools=None,
        stream=False,
        temperature=temperature,
        max_tokens=settings.llm.extraction_max_tokens,
        enable_thinking=settings.llm.thinking_for_extraction,
    )


async def ask(
    provider: Any,
    prompt: str,
    *,
    settings: EngineSettings,
    usable: Callable[[str], bool],
    step: str,
    attempt: int = 0,
    accept_retry: Callable[[str], bool] | None = None,
) -> Answer:
    """The model's answer to ``prompt``: pinned first, once more on the temperature rung.

    Args:
        provider: The extraction provider (``chat`` as ``BaseLLMProvider`` has it).
        prompt: The user message.
        settings: The engine's settings (decoding, token cap).
        usable: Whether an answer can be read at all.
        step: ``extraction`` or ``check`` (what a failure names).
        attempt: How many links of this memory failed before (``recovery_attempts``).
        accept_retry: Whether the retry's answer is read even when ``usable`` refuses it
            or it did not finish cleanly (its bad parts are dropped by the reader).

    Raises:
        FactAnswerUnusable: Both answers were unusable (the retry's not accepted either).
    """
    pinned = float(settings.llm.extraction_temperature or 0.0)
    text, finish = _read(await _chat(provider, prompt, settings, pinned))
    if finish in CLEAN_FINISH and usable(text):
        return Answer(text, retried=False)
    fallback = decode_fallback(
        RETRY_STEP + max(0, attempt),
        seed=settings.llm.seed,
        temperature=pinned,
        seed_honoured=provider_seed_honoured(settings.llm),
    )
    temperature = fallback.temperature if fallback is not None else pinned
    logger.info("memory_fact_answer_retried", step=step, finish_reason=finish)
    with decoding_applied(fallback):
        text, finish = _read(await _chat(provider, prompt, settings, temperature))
    if finish == CUT_FINISH:
        text = without_last_line(text)
    if (finish in CLEAN_FINISH and usable(text)) or (accept_retry and accept_retry(text)):
        return Answer(text, retried=True)
    reason = "no readable answer" if finish in CLEAN_FINISH else f"finish_reason {finish}"
    raise FactAnswerUnusable(step, reason)


__all__ = ["CLEAN_FINISH", "CUT_FINISH", "RETRY_STEP", "Answer", "ask", "without_last_line"]
