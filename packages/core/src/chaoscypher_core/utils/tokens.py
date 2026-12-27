# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Token estimation utilities.

Provides simple heuristics for estimating token counts when exact counts
are not available (e.g., during streaming responses).

The 4 characters per token ratio is a commonly used approximation that
works reasonably well for English text across different tokenizers.
"""

from typing import Any


# Prose: most English text averages about four characters per token.
CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Estimate tokens using simple heuristic (4 chars per token).

    This approximation is based on the observation that most English text
    averages about 4 characters per token across common tokenizers (GPT,
    Claude, etc.).

    Args:
        text: Text to estimate tokens for

    Returns:
        Estimated token count (minimum 1 for non-empty text)

    Example:
        >>> estimate_tokens("Hello world")
        2
        >>> estimate_tokens("")
        0

    """
    if not text:
        return 0
    return max(1, len(text) // CHARS_PER_TOKEN)


# JSON-like content (tool results, tool-call arguments) tokenizes denser
# than prose: quoted keys, punctuation, UUIDs, and \uXXXX escapes fragment
# into more tokens. Measured live 2026-06-10 (qwen3.6 via Ollama): a
# 102,168-char tool-loop prompt occupied >=32,763 real tokens — a ratio of
# <=3.12 chars/token, vs the 4.0 prose heuristic.
DENSE_CHARS_PER_TOKEN = 3


def estimate_tokens_dense(text: str) -> int:
    """Estimate tokens for JSON-like content (3 chars per token).

    Use for tool results and tool-call argument JSON. Under-counting these
    with the prose heuristic lets oversized tool-loop prompts pass budget
    checks and silently overflow the provider's context window.

    Args:
        text: JSON-like text to estimate tokens for

    Returns:
        Estimated token count (minimum 1 for non-empty text)

    """
    if not text:
        return 0
    return max(1, len(text) // DENSE_CHARS_PER_TOKEN)


def estimate_message_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate tokens for a list of chat messages.

    Includes overhead for message structure (role, formatting).

    Args:
        messages: List of message dicts with 'content' field

    Returns:
        Estimated total token count

    Example:
        >>> msgs = [{"role": "user", "content": "Hello"}]
        >>> estimate_message_tokens(msgs)
        5

    """
    total = 0
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, str):
            total += estimate_tokens(content)
        # Add overhead for role and message formatting
        total += 4
    return total


__all__ = [
    "CHARS_PER_TOKEN",
    "DENSE_CHARS_PER_TOKEN",
    "estimate_message_tokens",
    "estimate_tokens",
    "estimate_tokens_dense",
]
