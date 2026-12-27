# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Phase 6 Task 3: depth validation, and the removed empty-template fallback.

Tests:
- apply_depth_strategy raises ValidationError for invalid depth values.
- Valid depths ("quick", "full") still work correctly.
- DomainConfigModel refuses the removed allow_template_fallback key (spec 2026-10-07 § 3).
"""

from __future__ import annotations

import pytest

from chaoscypher_core.exceptions import ValidationError


class TestDepthValidation:
    """apply_depth_strategy rejects invalid depth strings."""

    def test_valid_depth_full_returns_all_groups(self) -> None:
        from chaoscypher_core.services.sources.engine.extraction.orchestration import (
            apply_depth_strategy,
        )

        groups = [{"id": i} for i in range(10)]
        result = apply_depth_strategy(groups, "full")
        assert result == groups

    def test_valid_depth_quick_returns_subset(self) -> None:
        from chaoscypher_core.services.sources.engine.extraction.orchestration import (
            apply_depth_strategy,
        )

        groups = [{"id": i} for i in range(20)]
        result = apply_depth_strategy(groups, "quick", quick_sample_size=5)
        assert len(result) == 5

    def test_invalid_depth_raises_validation_error(self) -> None:
        from chaoscypher_core.services.sources.engine.extraction.orchestration import (
            apply_depth_strategy,
        )

        with pytest.raises(ValidationError, match="Invalid extraction depth"):
            apply_depth_strategy([], "ful")  # typo

    def test_invalid_depth_with_trailing_space_raises(self) -> None:
        from chaoscypher_core.services.sources.engine.extraction.orchestration import (
            apply_depth_strategy,
        )

        with pytest.raises(ValidationError, match="Invalid extraction depth"):
            apply_depth_strategy([], "quick ")  # trailing space

    def test_invalid_depth_empty_string_raises(self) -> None:
        from chaoscypher_core.services.sources.engine.extraction.orchestration import (
            apply_depth_strategy,
        )

        with pytest.raises(ValidationError):
            apply_depth_strategy([], "")


class TestDomainConfigSchema:
    """``allow_template_fallback`` left the domain schema (spec 2026-10-07 § 3): the floor's templates always apply."""

    def test_allow_template_fallback_is_not_a_schema_field(self) -> None:
        from chaoscypher_core.services.sources.engine.extraction.domains.config_schema import (
            DomainConfigModel,
        )

        model = DomainConfigModel(name="test", role="pack", extends="core")
        assert "allow_template_fallback" not in DomainConfigModel.model_fields
        assert model.role == "pack"

    def test_allow_template_fallback_is_refused_in_a_config(self) -> None:
        import pytest
        from pydantic import ValidationError

        from chaoscypher_core.services.sources.engine.extraction.domains.config_schema import (
            DomainConfigModel,
        )

        with pytest.raises(ValidationError, match="allow_template_fallback"):
            DomainConfigModel.model_validate(
                {"name": "test", "role": "pack", "extends": "core", "allow_template_fallback": True}
            )
