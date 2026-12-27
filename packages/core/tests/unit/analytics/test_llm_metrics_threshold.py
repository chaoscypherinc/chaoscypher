# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Which calls ``compute_metrics_summary`` counts as outliers: slower than two standard deviations."""

from __future__ import annotations

import pytest

from chaoscypher_core.analytics.llm_metrics import compute_metrics_summary


@pytest.mark.parametrize(
    ("durations", "outliers"),
    [([100] * 9 + [1000], 1), ([100, 200, 300, 400, 500], 0), ([100, 1000], 0)],
)
def test_outliers(durations: list[int], outliers: int) -> None:
    summary = compute_metrics_summary(
        attempts=[
            {
                "success": True,
                "was_retry": False,
                "input_tokens": 1,
                "output_tokens": 1,
                "duration_ms": duration,
            }
            for duration in durations
        ],
        provider="ollama",
        model="test",
    )
    assert summary["outlier_count"] == outliers
