# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Find the template a graph command names, by its ID or its exact name."""

from typing import TYPE_CHECKING, Any

from chaoscypher_core.exceptions import NotFoundError, ValidationError


if TYPE_CHECKING:
    from chaoscypher_core.models import ElementKind


_PAGE_SIZE = 200
"""How many templates one read of the list asks for."""


def find_template(
    template_service: Any, named: str, kind: ElementKind
) -> tuple[str, dict[str, Any]]:
    """Return the ID and the record of the template that ``named`` means.

    An ID wins over a name. A name must match exactly. Only templates of
    ``kind`` count, for an ID too: a node and an edge template may share a name.

    A caller passes on whatever the person gave, an empty text included: as a
    filter, a value that names nothing must not come to mean "all of them".

    Args:
        template_service: The template service of the CLI context.
        named: What the person typed: a template's ID or its name.
        kind: Whether the command works on nodes or on links.

    Returns:
        The template's ID and its record.

    Raises:
        NotFoundError: If no template of ``kind`` has the ID or the name.
        ValidationError: If ``named`` is empty, or several templates have the
            name; it lists their IDs.
    """
    if not named.strip():
        msg = "The template is empty. Give its ID or its exact name."
        raise ValidationError(msg, field="template")
    other_kind = None
    try:
        template = template_service.get_template(named)
    except NotFoundError:
        pass
    else:
        if template["template_type"] == kind:
            return named, template
        other_kind = template["template_type"]

    found = _templates_named(template_service, named, kind)
    if not found:
        hint = (
            f"That is the ID of a template of type {other_kind}. "
            if other_kind
            else "A template of a disabled source is found by its ID only. "
        )
        raise NotFoundError(
            "Template",
            named,
            message=(
                f"Template not found: {named}. {hint}'chaoscypher graph template list "
                f"--type {kind}' shows the IDs and names."
            ),
        )
    if len(found) > 1:
        ids = ", ".join(template["id"] for template in found)
        msg = f"{len(found)} {kind} templates are named '{named}'. Use the ID of one: {ids}"
        raise ValidationError(msg, field="template")
    return found[0]["id"], found[0]


def _templates_named(template_service: Any, name: str, kind: ElementKind) -> list[dict[str, Any]]:
    """Every template of ``kind`` with exactly this name, from all pages of the list."""
    found: list[dict[str, Any]] = []
    page = 1
    while True:
        result = template_service.list_templates(
            template_type=kind, page=page, page_size=_PAGE_SIZE, include_usage=False
        )
        found.extend(template for template in result["data"] if template["name"] == name)
        if not result["pagination"]["has_next"]:
            return found
        page += 1
