# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Bulk template operation handlers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import ChaosCypherException, OperationError, ValidationError
from chaoscypher_core.utils.tool_failure import discard_failed_work


if TYPE_CHECKING:
    from chaoscypher_core.operations.bulk.bulk_service import (
        BulkOperationsService,
    )
    from chaoscypher_core.services.graph.management.template import TemplateService


logger = structlog.get_logger(__name__)


def _run_operation(templates: TemplateService, operation: str | None, data: dict[str, Any]) -> str:
    """Do one operation through the template service; the template's id.

    The service holds the rules every way to a template shares: reserved
    names, built-in templates, a template in use (unless ``force``).

    Raises:
        ValidationError: If the operation is unknown or names no template.

    """
    from chaoscypher_core.models import TemplateCreate, TemplateUpdate

    if operation == "create":
        return str(templates.create_template(TemplateCreate(**data))["id"])
    if operation not in ("update", "delete"):
        msg = f"Unknown operation type: {operation}"
        raise ValidationError(msg, field="operation")

    template_id = data.get("id") or data.get("template_id")
    if not template_id:
        msg = f"Template ID required for {operation}"
        raise ValidationError(msg, field="id")
    if operation == "update":
        changes = {k: v for k, v in data.items() if k not in ("id", "template_id")}
        templates.update_template(template_id, TemplateUpdate(**changes))
    else:
        templates.delete_template(template_id, force=data.get("force") is True)
    return str(template_id)


def _reason(error: Exception) -> str:
    """What the caller is told: our own refusals in words, anything else in general."""
    return error.message if isinstance(error, ChaosCypherException) else "Operation failed"


async def bulk_templates_handler(
    service: BulkOperationsService,
    data: dict[str, Any],
    metadata: dict[str, Any] | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Execute bulk template operations, in order, each on its own.

    The templates given new words are embedded again by one job, queued last.

    Args:
        service: BulkOperationsService instance with graph_repository
        data: Task data containing operations list
        metadata: Task metadata
        task_id: Task ID for tracking

    Returns:
        Result dictionary with success/failed counts and details

    Raises:
        OperationError: If the graph repository is unavailable.

    """
    from chaoscypher_core.operations.queue_utils import queue_template_embeddings
    from chaoscypher_core.services.graph.management.template import TemplateService

    graph = service.graph_repository
    if not graph:
        msg = "Graph repository unavailable"
        raise OperationError(msg, operation="bulk")

    operations = data.get("operations", [])
    logger.info("bulk_templates_operation_executing", operation_count=len(operations))

    templates = TemplateService(graph)
    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for index, item in enumerate(operations):
        operation = item.get("operation")
        try:
            template_id = _run_operation(templates, operation, item.get("data") or {})
        except Exception as error:
            discard_failed_work(graph)
            logger.warning(
                "bulk_operation_failed",
                entity_type="template",
                operation=operation,
                operation_index=index,
                error_type=type(error).__name__,
                exc_info=not isinstance(error, ChaosCypherException),
            )
            errors.append({"operation_index": index, "error": _reason(error)})
        else:
            results.append({"operation": operation, "id": template_id})

    if service.settings is not None:
        await queue_template_embeddings(
            templates.take_reworded(),
            database_name=graph.database_name,
            settings=service.settings,
        )

    return {
        "success": len(results),
        "failed": len(errors),
        "results": results,
        "errors": errors,
    }
