# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for SourceService.reextract_source (audit fix #F49).

Covers the explicit "Re-extract" action — distinct from Retry — that
discards any cached commit_payload and re-runs the LLM extraction. The
HTTP endpoint is a thin shim over the service method tested here.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chaoscypher_cortex.features.sources.service import REEXTRACTABLE_STATUSES, SourceService


# ---------------------------------------------------------------------------
# Helpers (mirror test_retry_endpoint.py shape)
# ---------------------------------------------------------------------------


def _settings() -> MagicMock:
    settings = MagicMock()
    settings.pagination.default_page_size = 50
    settings.pagination.max_page_size = 1000
    settings.pagination.extraction_tasks_page_size = 25
    settings.batching.template_name_cache_size = 100
    settings.priorities.background = 50
    settings.data_dir = "/tmp/cc-data"
    return settings


def _make_service(
    *,
    adapter: MagicMock | None = None,
    engine_service: MagicMock | None = None,
    graph_repository: MagicMock | None = None,
    database_name: str = "default",
) -> SourceService:
    if adapter is None:
        adapter = MagicMock()
    # Only set default if the test didn't already override it.
    # MagicMock auto-creates attribute mocks, so we sniff for an explicit
    # return_value override by checking whether get_system_state was already
    # configured.
    if not isinstance(adapter.get_system_state.return_value, dict):
        adapter.get_system_state.return_value = {"processing_paused": False}
    return SourceService(
        engine_service=engine_service or MagicMock(),
        database_name=database_name,
        settings=_settings(),
        storage_adapter=adapter,
        graph_repository=graph_repository,
    )


def _source_dict(
    source_id: str = "src-1",
    status: str = "committed",
    error_stage: str | None = None,
    is_paused: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "id": source_id,
        "database_name": "default",
        "filename": "doc.pdf",
        "filepath": "/data/uploads/doc.pdf",
        "file_type": "pdf",
        "status": status,
        "error_stage": error_stage,
        "error_message": None,
        "recovery_attempts": 0,
        "extraction_depth": "full",
        "is_paused": is_paused,
        "extraction_results": {},
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
        **extra,
    }


def _patched_provider() -> Any:
    """Return a context-manager that stubs the LLM provider check."""
    return patch(
        "chaoscypher_core.llm_queue.get_provider_factory",
        new=MagicMock(return_value=MagicMock(get_chat_provider=MagicMock())),
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestReextractSource:
    """Unit tests for SourceService.reextract_source."""

    @pytest.mark.asyncio
    async def test_committed_source_uses_force_re_extract(self) -> None:
        """COMMITTED → force_re_extract (atomic graph release + reset), then the refresh, off the loop.

        The release and the identity resolution after it read the whole graph,
        so both run in a worker thread, never on Cortex's event loop.
        """
        adapter = MagicMock()
        graph_repo = MagicMock()
        engine = MagicMock()
        engine.get_source.side_effect = [
            _source_dict(status="committed"),
            _source_dict(status="indexed"),
        ]
        service = _make_service(adapter=adapter, engine_service=engine, graph_repository=graph_repo)

        threads: list[int] = []

        def on_thread(*_: Any, **__: Any) -> None:
            threads.append(threading.get_ident())

        with (
            patch(
                "chaoscypher_cortex.features.sources.service.force_re_extract",
                side_effect=lambda **_: on_thread() or released,
            ) as mock_fre,
            patch("chaoscypher_cortex.features.sources.service.queue_utils") as mock_queue,
            patch("chaoscypher_cortex.features.sources.service.event_bus"),
            patch(
                "chaoscypher_core.services.graph.management.release.refresh_after_release_sync",
                side_effect=on_thread,
            ) as refresh,
            _patched_provider(),
        ):
            released = MagicMock()
            mock_queue.queue_import_analysis = AsyncMock(return_value="t1")
            await service.reextract_source("src-1")

        mock_fre.assert_called_once_with(
            source_id="src-1",
            database_name="default",
            storage_adapter=adapter,
            settings=engine.settings,
        )
        # refreshed now: the reset commit counters make the next commit skip its cleanup
        refresh.assert_called_once()
        assert refresh.call_args.args[2] is released
        assert len(threads) == 2
        assert threading.get_ident() not in threads, "release ran on the event loop"
        # reset_for_retry must NOT be called for COMMITTED — force_re_extract
        # owns the atomic reset.
        adapter.reset_for_retry.assert_not_called()
        mock_queue.queue_import_analysis.assert_called_once()

    @pytest.mark.asyncio
    async def test_error_source_uses_reset_for_retry_with_clear(self) -> None:
        """ERROR → reset_for_retry(target=indexed, clear_commit_payload=True)."""
        adapter = MagicMock()
        engine = MagicMock()
        engine.get_source.side_effect = [
            _source_dict(status="error", error_stage="commit"),
            _source_dict(status="indexed"),
        ]
        service = _make_service(adapter=adapter, engine_service=engine)

        with (
            patch("chaoscypher_cortex.features.sources.service.queue_utils") as mock_queue,
            patch("chaoscypher_cortex.features.sources.service.event_bus"),
            _patched_provider(),
        ):
            mock_queue.queue_import_analysis = AsyncMock(return_value="t1")
            await service.reextract_source("src-1")

        adapter.reset_for_retry.assert_called_once_with(
            source_id="src-1",
            database_name="default",
            new_status="indexed",
            clear_commit_payload=True,
        )
        mock_queue.queue_import_analysis.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "prior_status",
        ["indexed", "extracted", "extracting", "mcp_extracting", "committing"],
    )
    async def test_force_reset_branch_via_state_machine(self, prior_status: str) -> None:
        """All five non-COMMITTED/non-ERROR branches: state-machine reset + clear_payload.

        The force-reset path applies to any source that has indexing
        artifacts but is not COMMITTED (no graph rows to delete) and is
        not ERROR (no error bookkeeping to clear via reset_for_retry).
        Each of these statuses must take the same teardown shape:

          - ``reset_to_indexed_for_re_extract`` flips status to INDEXED +
            clears extraction state + cancels any still-active extraction
            job (so a running run stops instead of being resumed) +
            clears any error fields (Phase 5 Task E state-machine method
            introduced to replace a bare ``update_file({"status": ...})``
            write; see ``SourceIndexingMixin.reset_to_indexed_for_re_extract``),
          - ``clear_source_commit_payload`` nulls the heavy column,
          - ``reset_for_retry`` is NOT called (it is the ERROR-branch path),
          - dispatch happens.
        """
        adapter = MagicMock()
        engine = MagicMock()
        # EXTRACTING/MCP_EXTRACTING/COMMITTING typically carry a job pointer;
        # include it on those rows so the test exercises the cancellation
        # clear too. INDEXED/EXTRACTED have no job pointer in flight.
        extra: dict[str, Any] = (
            {"current_extraction_job_id": "job-x"}
            if prior_status in {"extracting", "mcp_extracting", "committing"}
            else {}
        )
        engine.get_source.side_effect = [
            _source_dict(status=prior_status, **extra),
            _source_dict(status="indexed"),
        ]
        service = _make_service(adapter=adapter, engine_service=engine)

        with (
            patch("chaoscypher_cortex.features.sources.service.queue_utils") as mock_queue,
            patch("chaoscypher_cortex.features.sources.service.event_bus"),
            _patched_provider(),
        ):
            mock_queue.queue_import_analysis = AsyncMock(return_value="t1")
            await service.reextract_source("src-1")

        # Force-reset path: the state-machine method was invoked.
        adapter.reset_to_indexed_for_re_extract.assert_called_once_with("src-1")
        # update_file MUST NOT be used for SourceStatus transitions
        # (Phase 5 Task E discipline).
        adapter.update_file.assert_not_called()
        # And payload was explicitly cleared.
        adapter.clear_source_commit_payload.assert_called_once_with("src-1", "default")
        adapter.reset_for_retry.assert_not_called()
        mock_queue.queue_import_analysis.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "prior_status",
        ["indexed", "extracted", "extracting", "mcp_extracting", "committing"],
    )
    async def test_force_reset_branch_calls_reset_quality_counters(self, prior_status: str) -> None:
        """Re-extract from a non-COMMITTED state must call reset_quality_counters.

        This is a unit-level wiring guard: it patches the helper and asserts
        it was invoked with the correct arguments. The plan permitted this
        over an integration test because Task 2 already verifies the helper
        actually zeroes the right columns end-to-end (see
        test_reset_quality_counters_clears_vision_and_llm_metrics in
        test_counters.py). Together these two tests cover the same surface
        the plan's integration test would.
        """
        adapter = MagicMock()
        engine = MagicMock()
        extra: dict[str, Any] = (
            {"current_extraction_job_id": "job-x"}
            if prior_status in {"extracting", "mcp_extracting", "committing"}
            else {}
        )
        engine.get_source.side_effect = [
            _source_dict(status=prior_status, **extra),
            _source_dict(status="indexed"),
        ]
        service = _make_service(adapter=adapter, engine_service=engine)

        with (
            patch("chaoscypher_cortex.features.sources.service.queue_utils") as mock_queue,
            patch("chaoscypher_cortex.features.sources.service.event_bus"),
            patch(
                "chaoscypher_core.services.quality.counters.reset_quality_counters"
            ) as mock_reset,
            _patched_provider(),
        ):
            mock_queue.queue_import_analysis = AsyncMock(return_value="t1")
            await service.reextract_source("src-1")

        mock_reset.assert_called_once_with(adapter, "src-1", "default")

    @pytest.mark.asyncio
    async def test_pending_source_rejected(self) -> None:
        """PENDING → ValidationError (not eligible for re-extract)."""
        from chaoscypher_core.exceptions import ValidationError

        engine = MagicMock()
        engine.get_source.return_value = _source_dict(status="pending")
        service = _make_service(engine_service=engine)

        with pytest.raises(ValidationError) as exc_info:
            await service.reextract_source("src-1")

        assert "indexed" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_indexing_source_rejected(self) -> None:
        """INDEXING → ValidationError (still indexing, no extraction yet)."""
        from chaoscypher_core.exceptions import ValidationError

        engine = MagicMock()
        engine.get_source.return_value = _source_dict(status="indexing")
        service = _make_service(engine_service=engine)

        with pytest.raises(ValidationError):
            await service.reextract_source("src-1")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("prior_status", ["vision_pending", "awaiting_confirmation"])
    async def test_pre_extraction_status_rejected(self, prior_status: str) -> None:
        """VISION_PENDING / AWAITING_CONFIRMATION are refused, not forced to INDEXED.

        Vision tasks (or the domain-confirmation gate) are still in flight;
        a forced INDEXED would race them. Only the allowlist re-extracts.
        """
        from chaoscypher_core.exceptions import ValidationError

        adapter = MagicMock()
        engine = MagicMock()
        engine.get_source.return_value = _source_dict(status=prior_status)
        service = _make_service(adapter=adapter, engine_service=engine)

        with pytest.raises(ValidationError), _patched_provider():
            await service.reextract_source("src-1")

        adapter.reset_to_indexed_for_re_extract.assert_not_called()
        adapter.reset_for_retry.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error_stage", "last_failed_stage"),
        [
            ("indexing", None),
            ("url_fetch", None),
            (None, None),
            ("legacy-unknown", None),
            ("recovery_exhausted", "indexing"),
        ],
    )
    async def test_error_before_indexing_finished_rejected(
        self, error_stage: str | None, last_failed_stage: str | None
    ) -> None:
        """An indexing-stage ERROR has no chunks: refuse, leave it for Retry.

        Forcing INDEXED would run analysis on no chunks, which fails with
        error_stage=extraction and erases the stage Retry needs to restart
        at PENDING.
        """
        from chaoscypher_core.exceptions import ValidationError

        adapter = MagicMock()
        engine = MagicMock()
        engine.get_source.return_value = _source_dict(
            status="error", error_stage=error_stage, last_failed_stage=last_failed_stage
        )
        service = _make_service(adapter=adapter, engine_service=engine)

        with pytest.raises(ValidationError) as exc_info, _patched_provider():
            await service.reextract_source("src-1")

        assert "retry" in str(exc_info.value).lower()
        adapter.reset_for_retry.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error_stage", "last_failed_stage"),
        [
            ("extraction", None),
            ("commit", None),
            ("after_commit", None),
            ("recovery_exhausted", "extraction"),
        ],
    )
    async def test_error_after_indexing_is_re_extracted(
        self, error_stage: str, last_failed_stage: str | None
    ) -> None:
        """An ERROR from extraction / commit / after_commit (exhaustion resolved) re-extracts."""
        adapter = MagicMock()
        engine = MagicMock()
        engine.get_source.side_effect = [
            _source_dict(
                status="error", error_stage=error_stage, last_failed_stage=last_failed_stage
            ),
            _source_dict(status="indexed"),
        ]
        service = _make_service(adapter=adapter, engine_service=engine)

        with (
            patch("chaoscypher_cortex.features.sources.service.queue_utils") as mock_queue,
            patch("chaoscypher_cortex.features.sources.service.event_bus"),
            _patched_provider(),
        ):
            mock_queue.queue_import_analysis = AsyncMock(return_value="t1")
            await service.reextract_source("src-1")

        adapter.reset_for_retry.assert_called_once()
        mock_queue.queue_import_analysis.assert_called_once()

    @pytest.mark.asyncio
    async def test_missing_source_raises_404(self) -> None:
        from chaoscypher_core.exceptions import NotFoundError

        engine = MagicMock()
        engine.get_source.return_value = None
        service = _make_service(engine_service=engine)

        with pytest.raises(NotFoundError):
            await service.reextract_source("nope")

    @pytest.mark.asyncio
    async def test_paused_source_rejected(self) -> None:
        """is_paused=True → ConflictError."""
        from chaoscypher_core.exceptions import ConflictError

        engine = MagicMock()
        engine.get_source.return_value = _source_dict(status="committed", is_paused=True)
        service = _make_service(engine_service=engine)

        with pytest.raises(ConflictError) as exc_info:
            await service.reextract_source("src-1")

        assert "paused" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_system_paused_rejected(self) -> None:
        """processing_paused=True → ConflictError."""
        from chaoscypher_core.exceptions import ConflictError

        adapter = MagicMock()
        adapter.get_system_state.return_value = {"processing_paused": True}
        engine = MagicMock()
        engine.get_source.return_value = _source_dict(status="committed")
        service = _make_service(adapter=adapter, engine_service=engine)

        with pytest.raises(ConflictError):
            await service.reextract_source("src-1")

    @pytest.mark.asyncio
    async def test_committed_without_graph_repo_still_releases(self) -> None:
        """COMMITTED needs no injected graph repository: force_re_extract builds its own.

        It releases on a repository over the adapter's session (#795), so the
        request no longer fails with OperationError when none was injected.
        """
        adapter = MagicMock()
        engine = MagicMock()
        engine.get_source.side_effect = [
            _source_dict(status="committed"),
            _source_dict(status="indexed"),
        ]
        service = _make_service(adapter=adapter, engine_service=engine, graph_repository=None)

        with (
            patch("chaoscypher_cortex.features.sources.service.force_re_extract") as mock_fre,
            patch("chaoscypher_cortex.features.sources.service.queue_utils") as mock_queue,
            patch("chaoscypher_cortex.features.sources.service.event_bus"),
            _patched_provider(),
        ):
            mock_queue.queue_import_analysis = AsyncMock(return_value="t1")
            await service.reextract_source("src-1")

        mock_fre.assert_called_once()

    @pytest.mark.asyncio
    async def test_event_emitted_with_correct_payload(self) -> None:
        """reextract_source emits source_reextract_requested with prior_status."""
        adapter = MagicMock()
        engine = MagicMock()
        engine.get_source.side_effect = [
            _source_dict(status="extracted"),
            _source_dict(status="indexed"),
        ]
        service = _make_service(adapter=adapter, engine_service=engine)

        with (
            patch("chaoscypher_cortex.features.sources.service.queue_utils") as mock_queue,
            patch("chaoscypher_cortex.features.sources.service.event_bus") as mock_bus,
            _patched_provider(),
        ):
            mock_queue.queue_import_analysis = AsyncMock(return_value="t1")
            await service.reextract_source("src-1")

        mock_bus.emit.assert_called_once()
        call_kwargs = mock_bus.emit.call_args.kwargs
        assert call_kwargs["details"]["source_id"] == "src-1"
        assert call_kwargs["details"]["prior_status"] == "extracted"


@pytest.mark.unit
class TestReextractPerCallOverrides:
    """`POST /sources/{id}/re_extract` accepts optional per-call setting overrides.

    Before 2026-08-04 the handler declared no body model, so FastAPI silently
    discarded any JSON: a client sending ``{"filtering_mode": "strict"}`` got
    ``202`` and a full, token-costing re-extraction under the *old* settings.
    """

    @staticmethod
    def _service_and_queue() -> tuple[Any, Any, Any]:
        adapter = MagicMock()
        engine = MagicMock()
        engine.get_source.side_effect = [
            _source_dict(status="indexed"),
            _source_dict(status="indexed"),
        ]
        service = _make_service(adapter=adapter, engine_service=engine)
        return service, adapter, engine

    @pytest.mark.asyncio
    async def test_supplied_overrides_reach_the_extraction_payload(self) -> None:
        """A supplied override must land in the file_info the worker reads."""
        service, _adapter, _engine = self._service_and_queue()

        with (
            patch("chaoscypher_cortex.features.sources.service.queue_utils") as mock_queue,
            patch("chaoscypher_cortex.features.sources.service.event_bus"),
            _patched_provider(),
        ):
            mock_queue.queue_import_analysis = AsyncMock(return_value="t1")
            await service.reextract_source(
                "src-1",
                overrides={"filtering_mode": "strict", "content_filtering": False},
            )

        file_info = mock_queue.queue_import_analysis.call_args.kwargs["file_info"]
        assert file_info["filtering_mode"] == "strict"
        assert file_info["content_filtering"] is False

    @pytest.mark.asyncio
    async def test_no_overrides_leaves_the_payload_untouched(self) -> None:
        """Sending no body must be byte-identical to the previous behaviour.

        Load-bearing for backwards compatibility: `content_filtering` keeps its
        hardcoded True and no `filtering_mode` key is injected, so the worker
        falls through to the persisted row exactly as before.
        """
        service, _adapter, _engine = self._service_and_queue()

        with (
            patch("chaoscypher_cortex.features.sources.service.queue_utils") as mock_queue,
            patch("chaoscypher_cortex.features.sources.service.event_bus"),
            _patched_provider(),
        ):
            mock_queue.queue_import_analysis = AsyncMock(return_value="t1")
            await service.reextract_source("src-1")

        file_info = mock_queue.queue_import_analysis.call_args.kwargs["file_info"]
        assert "filtering_mode" not in file_info
        assert file_info["content_filtering"] is True

    @pytest.mark.asyncio
    async def test_empty_override_dict_is_a_no_op(self) -> None:
        """A body with every field omitted dumps to {} and must change nothing."""
        service, _adapter, _engine = self._service_and_queue()

        with (
            patch("chaoscypher_cortex.features.sources.service.queue_utils") as mock_queue,
            patch("chaoscypher_cortex.features.sources.service.event_bus"),
            _patched_provider(),
        ):
            mock_queue.queue_import_analysis = AsyncMock(return_value="t1")
            await service.reextract_source("src-1", overrides={})

        file_info = mock_queue.queue_import_analysis.call_args.kwargs["file_info"]
        assert "filtering_mode" not in file_info
        assert file_info["content_filtering"] is True


INTERFACE_SOURCE_TYPES = (
    Path(__file__).resolve().parents[5] / "interface" / "src" / "types" / "source.ts"
)


@pytest.mark.unit
def test_the_interface_offers_re_extract_on_the_same_statuses() -> None:
    """One allowlist in two languages: the interface's ``REEXTRACTABLE_STATUSES`` is the service's."""
    source = INTERFACE_SOURCE_TYPES.read_text(encoding="utf-8")
    table = source[source.index("export const REEXTRACTABLE_STATUSES") :]
    table = table[: table.index("]);")]
    assert set(re.findall(r"'([a-z_]+)'", table)) == {str(s) for s in REEXTRACTABLE_STATUSES}
