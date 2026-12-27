# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A PATCH body cannot null a column that cannot be null.

Every field of an update model is ``X | None`` so it can be left out, and
``model_dump(exclude_unset=True)`` passes an explicit ``null`` on to the write.
``PATCH /triggers/{id} {"filters": null}`` answered 500, committed JSON ``null``
and left the trigger unreadable (and matching every event); steps and user tools
did the same with ``configuration``. ``PatchModel.not_nullable`` names the fields
that refuse null, and this file pins each model's set to its table's columns, so
a column added to one and not the other fails here.
"""

import re
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlmodel import SQLModel

import chaoscypher_cortex
from chaoscypher_core.adapters.sqlite import models as tables
from chaoscypher_cortex.features.tools.models import UserToolUpdate
from chaoscypher_cortex.features.triggers.models import TriggerUpdate
from chaoscypher_cortex.features.workflows.models import WorkflowStepUpdate, WorkflowUpdate
from chaoscypher_cortex.shared.api.models import PatchModel


PATCH_MODELS: list[tuple[type[PatchModel], type[SQLModel]]] = [
    (TriggerUpdate, tables.Trigger),
    (UserToolUpdate, tables.UserTool),
    (WorkflowUpdate, tables.Workflow),
    (WorkflowStepUpdate, tables.WorkflowStep),
]

# Nullable in the table, but the code that reads the column needs a value.
READ_AS_REQUIRED: dict[type[PatchModel], set[str]] = {
    # JSON columns are created nullable; the response models and the engine
    # read these three as dicts.
    TriggerUpdate: {"filters"},
    UserToolUpdate: {"configuration"},
    WorkflowUpdate: {"input_schema"},
    WorkflowStepUpdate: {"configuration"},
}


@pytest.mark.parametrize(("model", "table"), PATCH_MODELS, ids=lambda m: m.__name__)
def test_not_nullable_is_the_tables_not_null_columns(
    model: type[PatchModel], table: type[SQLModel]
) -> None:
    assert issubclass(model, PatchModel)
    columns = table.__table__.columns  # type: ignore[attr-defined]
    missing = set(model.model_fields) - set(columns.keys())
    assert not missing, f"{model.__name__} has fields {missing} that {table.__name__} lacks"
    required = {name for name in model.model_fields if not columns[name].nullable}
    assert model.not_nullable == required | READ_AS_REQUIRED[model]


@pytest.mark.parametrize(("model", "table"), PATCH_MODELS, ids=lambda m: m.__name__)
def test_an_explicit_null_is_refused_only_where_it_cannot_be_stored(
    model: type[PatchModel], table: type[SQLModel]
) -> None:
    del table
    for name in model.model_fields:
        if name in model.not_nullable:
            with pytest.raises(ValidationError, match=f"{name} cannot be null"):
                model.model_validate({name: None})
        else:
            assert model.model_validate({name: None}).model_dump(exclude_unset=True) == {name: None}
    # Left out is not null: an empty patch changes nothing and is fine.
    assert model.model_validate({}).model_dump(exclude_unset=True) == {}


def test_every_route_that_forwards_unset_aware_patches_uses_a_patch_model() -> None:
    """The guard for the next update model: found by how the route dumps it."""
    features = Path(chaoscypher_cortex.__file__).parent / "features"
    dumped = re.compile(r"(\w+)\.model_dump\(exclude_unset=True\)")
    annotated = r"\b{name}: (\w+)"
    patch_models = {m.__name__ for m, _ in PATCH_MODELS}
    create_models = {"TriggerCreate"}  # required fields are typed non-optional
    seen: set[str] = set()
    for api in sorted(features.glob("*/*api*.py")):
        source = api.read_text(encoding="utf-8")
        for name in dumped.findall(source):
            match = re.search(annotated.format(name=name), source)
            assert match, f"{api.name}: no annotation found for {name}"
            seen.add(match.group(1))
    assert seen - create_models == patch_models
