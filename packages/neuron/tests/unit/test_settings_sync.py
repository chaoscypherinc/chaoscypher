# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for settings change listener and hot-reload logic.

Covers reload_llm_provider with mock context, connection error handling,
and the asyncio lock preventing concurrent reloads.
"""

import asyncio
import contextlib
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chaoscypher_core.testing.waiting import until
from chaoscypher_neuron.settings_sync import (
    _apply_logging_level,
    listen_for_settings_changes,
    reload_llm_provider,
)


# ============================================================================
# Helpers
# ============================================================================


async def _listen_to_the_end(ctx, valkey: MagicMock) -> None:
    """Run the listener until it has read every message and closed ``valkey``, then stop it."""
    task = asyncio.create_task(listen_for_settings_changes(ctx))
    await until(lambda: valkey.aclose.await_count > 0)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def _make_worker_context(**overrides):
    """Build a minimal WorkerContext dict for testing reload_llm_provider."""
    mock_settings = MagicMock()
    mock_settings.llm.chat_provider = "ollama"
    mock_settings.llm.ollama_chat_model = "llama3"
    mock_settings.llm.ollama_extraction_model = "llama3"
    mock_settings.llm.ollama_instances = []
    mock_settings.embedding.model = "all-MiniLM-L6-v2"
    mock_settings.search.vector_dimensions = 384
    mock_settings.current_database = "test_db"

    mock_config_manager = MagicMock()
    mock_config_manager.get_settings.return_value = mock_settings
    mock_config_manager.invalidate_cache = MagicMock()

    mock_search_repo = MagicMock()
    mock_search_repo.vector_dim = 384

    ctx = {
        "config_manager": mock_config_manager,
        "settings": mock_settings,
        "llm_provider": MagicMock(),
        "llm_service": MagicMock(),
        "engine_settings": MagicMock(),
        "graph_repository": MagicMock(),
        "search_repository": mock_search_repo,
        "current_database": "test_db",
        "storage_adapter": MagicMock(),
    }
    ctx.update(overrides)
    return ctx


@contextlib.contextmanager
def _patch_reload_deps():
    """Patch all function-local imports used by reload_llm_provider at their source."""
    with (
        patch("chaoscypher_core.app_config.engine_factory.build_engine_settings") as mock_build,
        patch("chaoscypher_core.llm_queue.LLMProvider") as mock_llm_cls,
        patch("chaoscypher_core.llm_queue.queue_service.LLMQueueService") as mock_svc_cls,
        patch(
            "chaoscypher_neuron.setup.llm_handlers.setup_llm_handlers",
            new_callable=AsyncMock,
        ) as mock_llm_setup,
        patch(
            "chaoscypher_neuron.setup.ops_handlers.setup_operations_handlers",
            new_callable=AsyncMock,
        ) as mock_ops_setup,
        patch("chaoscypher_core.app_config.get_settings") as mock_get_settings,
        patch("chaoscypher_core.app_config.set_settings"),
    ):
        mock_get_settings.cache_clear = MagicMock()
        yield {
            "build": mock_build,
            "llm_cls": mock_llm_cls,
            "svc_cls": mock_svc_cls,
            "llm_setup": mock_llm_setup,
            "ops_setup": mock_ops_setup,
        }


# ============================================================================
# reload_llm_provider
# ============================================================================


class TestReloadLlmProvider:
    """Tests for reload_llm_provider."""

    @pytest.mark.asyncio
    async def test_reload_creates_new_provider(self) -> None:
        """reload_llm_provider creates a new LLMProvider with fresh settings."""
        ctx = _make_worker_context()

        with _patch_reload_deps() as patches:
            mock_new_provider = MagicMock()
            patches["llm_cls"].return_value = mock_new_provider
            mock_new_service = MagicMock()
            patches["svc_cls"].return_value = mock_new_service

            result = await reload_llm_provider(ctx)

        # A successful reload reports success so callers can advance state.
        assert result is True

        # Config manager had its cache invalidated
        ctx["config_manager"].invalidate_cache.assert_called_once()

        # New provider was created and placed in context
        assert ctx["llm_provider"] is mock_new_provider
        assert ctx["llm_service"] is mock_new_service

    @pytest.mark.asyncio
    async def test_a_changed_embedding_model_replaces_the_workers_embedder(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The worker's one embedder was never cleared: it embedded with the old model till a restart.

        And it is cleared before the handlers are registered again, since they take it then.
        """
        from chaoscypher_core.repo_factories import embedding_factory
        from chaoscypher_core.settings import EngineSettings

        old = EngineSettings()
        old.embedding.model = "old"
        new = old.model_copy(deep=True)
        new.embedding.model = "new"
        embedder = MagicMock()
        monkeypatch.setattr(embedding_factory, "_embedding_service", embedder)
        monkeypatch.setattr(
            embedding_factory, "_built_from", embedding_factory.provider_inputs(old)
        )
        at_setup: list[object] = []

        with _patch_reload_deps() as patches:
            patches["ops_setup"].side_effect = lambda _ctx: at_setup.append(
                embedding_factory._embedding_service
            )
            patches["build"].return_value = old.model_copy(deep=True)
            assert await reload_llm_provider(_make_worker_context()) is True
            patches["build"].return_value = new
            assert await reload_llm_provider(_make_worker_context()) is True

        # Untouched by the save that left the embedder alone, gone after the one that did not.
        assert at_setup == [embedder, None]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("fails", ["llm_setup", "ops_setup"])
    async def test_a_failed_reload_puts_the_embedder_back(
        self, monkeypatch: pytest.MonkeyPatch, fails: str
    ) -> None:
        """The old handlers hold it: a second one, built from the new settings, would embed beside it."""
        from chaoscypher_core.repo_factories import embedding_factory
        from chaoscypher_core.settings import EngineSettings

        old = EngineSettings()
        new = old.model_copy(deep=True)
        new.embedding.model = "new"
        embedder = MagicMock()
        built_from = embedding_factory.provider_inputs(old)
        monkeypatch.setattr(embedding_factory, "_embedding_service", embedder)
        monkeypatch.setattr(embedding_factory, "_built_from", built_from)

        with _patch_reload_deps() as patches:
            patches["build"].return_value = new
            patches[fails].side_effect = RuntimeError("handlers")
            assert await reload_llm_provider(_make_worker_context()) is False

        assert embedding_factory.embedding_service_state() == (embedder, built_from)

    @pytest.mark.asyncio
    async def test_the_handlers_re_register_with_the_fresh_graphrag_settings(self) -> None:
        """A graphrag change on disk reaches the re-registered handlers (the chat reads ctx["settings"]).

        The chat-context switch (``graphrag.include_unevidenced_edges``) is read by
        the chat handler from the settings it was registered with; the reload puts
        the fresh settings in the context before it re-registers the handlers.
        """
        ctx = _make_worker_context()
        ctx["settings"].graphrag.include_unevidenced_edges = False
        fresh = MagicMock()
        ctx["config_manager"].get_settings.return_value = fresh
        fresh.llm = ctx["settings"].llm
        fresh.embedding = ctx["settings"].embedding
        fresh.search = ctx["settings"].search
        fresh.current_database = "test_db"
        fresh.graphrag.include_unevidenced_edges = True
        seen: list[bool] = []

        with _patch_reload_deps() as patches:
            patches["llm_setup"].side_effect = lambda c: seen.append(
                c["settings"].graphrag.include_unevidenced_edges
            )
            assert await reload_llm_provider(ctx) is True

        assert seen == [True]
        assert ctx["settings"] is fresh

    @pytest.mark.asyncio
    async def test_vector_search_turned_off_drops_the_shared_embedder(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Chat and extraction embed with it: the old one would ignore the switch turned off."""
        from chaoscypher_core.repo_factories import embedding_factory
        from chaoscypher_core.settings import EngineSettings

        on = EngineSettings()
        off = on.model_copy(deep=True)
        off.search.enable_vector_search = False
        monkeypatch.setattr(embedding_factory, "_embedding_service", MagicMock())
        monkeypatch.setattr(embedding_factory, "_built_from", embedding_factory.provider_inputs(on))

        with _patch_reload_deps() as patches:
            patches["build"].return_value = off
            assert await reload_llm_provider(_make_worker_context()) is True

        assert embedding_factory._embedding_service is None

    @pytest.mark.asyncio
    async def test_reload_skips_when_no_config_manager(self) -> None:
        """reload_llm_provider returns early if config_manager is missing."""
        ctx = _make_worker_context()
        ctx["config_manager"] = None  # Explicitly None

        original_settings = ctx["settings"]
        result = await reload_llm_provider(ctx)

        # A skipped reload reports failure, not success.
        assert result is False

        # Settings should be unchanged (nothing happened)
        assert ctx["settings"] is original_settings

    @pytest.mark.asyncio
    async def test_reload_restores_context_on_failure(self) -> None:
        """On failure, reload_llm_provider restores previous context values."""
        ctx = _make_worker_context()
        original_settings = ctx["settings"]
        original_provider = ctx["llm_provider"]
        original_service = ctx["llm_service"]
        original_engine_settings = ctx["engine_settings"]

        with (
            patch(
                "chaoscypher_core.app_config.engine_factory.build_engine_settings",
                side_effect=RuntimeError("conversion failed"),
            ),
            patch("chaoscypher_core.app_config.get_settings") as mock_gs,
            patch("chaoscypher_core.app_config.set_settings"),
        ):
            mock_gs.cache_clear = MagicMock()
            result = await reload_llm_provider(ctx)

        # A rolled-back reload reports failure so callers don't advance state.
        assert result is False

        # Previous context values are restored
        assert ctx["settings"] is original_settings
        assert ctx["llm_provider"] is original_provider
        assert ctx["llm_service"] is original_service
        assert ctx["engine_settings"] is original_engine_settings

    @pytest.mark.asyncio
    async def test_reload_re_registers_handlers(self) -> None:
        """reload_llm_provider re-registers both LLM and operations handlers."""
        ctx = _make_worker_context()

        with _patch_reload_deps() as patches:
            await reload_llm_provider(ctx)

        patches["llm_setup"].assert_called_once_with(ctx)
        patches["ops_setup"].assert_called_once_with(ctx)

    @pytest.mark.asyncio
    async def test_reload_recreates_search_repo_on_dimension_change(self) -> None:
        """When vector dimensions change, search repository is recreated."""
        ctx = _make_worker_context()
        ctx["search_repository"].vector_dim = 384  # Old dimensions

        # New settings have different dimensions
        new_settings = MagicMock()
        new_settings.search.vector_dimensions = 768  # Changed!
        new_settings.embedding.model = "new-model"
        new_settings.llm.chat_provider = "ollama"
        new_settings.llm.ollama_chat_model = "llama3"
        new_settings.llm.ollama_extraction_model = "llama3"
        new_settings.llm.ollama_instances = []
        new_settings.current_database = "test_db"

        ctx["config_manager"].get_settings.return_value = new_settings

        mock_new_search_repo = MagicMock()

        with (
            _patch_reload_deps(),
            patch(
                "chaoscypher_core.adapters.sqlite.repos.SearchRepository",
                return_value=mock_new_search_repo,
            ),
            patch("chaoscypher_core.database.engine.get_engine"),
        ):
            await reload_llm_provider(ctx)

        assert ctx["search_repository"] is mock_new_search_repo


# ============================================================================
# Lock Prevents Concurrent Reloads
# ============================================================================


class TestReloadLock:
    """Tests that the asyncio lock prevents concurrent reloads."""

    @pytest.mark.asyncio
    async def test_lock_serializes_concurrent_reloads(self) -> None:
        """Two concurrent reload calls are serialized by the lock."""
        call_order = []

        async def slow_llm_setup(*args, **kwargs):
            call_order.append("start")
            await asyncio.sleep(0.05)
            call_order.append("end")

        ctx = _make_worker_context()

        with (
            patch("chaoscypher_core.app_config.engine_factory.build_engine_settings"),
            patch("chaoscypher_core.llm_queue.LLMProvider"),
            patch("chaoscypher_core.llm_queue.queue_service.LLMQueueService"),
            patch(
                "chaoscypher_neuron.setup.llm_handlers.setup_llm_handlers",
                side_effect=slow_llm_setup,
            ),
            patch(
                "chaoscypher_neuron.setup.ops_handlers.setup_operations_handlers",
                new_callable=AsyncMock,
            ),
            patch("chaoscypher_core.app_config.get_settings") as mock_gs,
            patch("chaoscypher_core.app_config.set_settings"),
        ):
            mock_gs.cache_clear = MagicMock()
            await asyncio.gather(
                reload_llm_provider(ctx),
                reload_llm_provider(ctx),
            )

        # Both reloads completed
        assert call_order.count("start") == 2
        assert call_order.count("end") == 2
        # Serialized: first end must come before second start
        assert call_order == ["start", "end", "start", "end"]


# ============================================================================
# Settings Listener
# ============================================================================


class TestListenForSettingsChanges:
    """Tests for listen_for_settings_changes."""

    @pytest.mark.asyncio
    async def test_listener_exits_when_no_queue_client(self) -> None:
        """listen_for_settings_changes returns immediately if queue client is None."""
        ctx = _make_worker_context()

        with patch("chaoscypher_neuron.settings_sync.queue_client") as mock_qc:
            mock_qc.client = None
            await listen_for_settings_changes(ctx)

    @pytest.mark.asyncio
    async def test_listener_exits_when_no_settings(self) -> None:
        """listen_for_settings_changes returns if settings are not in context."""
        ctx = _make_worker_context()
        ctx["settings"] = None  # type: ignore[assignment]

        with patch("chaoscypher_neuron.settings_sync.queue_client") as mock_qc:
            mock_qc.client = MagicMock()
            await listen_for_settings_changes(ctx)


# ============================================================================
# Logging Level Application
# ============================================================================


class TestApplyLoggingLevel:
    """Tests for _apply_logging_level."""

    def test_applies_debug_level(self) -> None:
        """_apply_logging_level sets root logger to DEBUG."""
        root = logging.getLogger()
        old_level = root.level

        try:
            _apply_logging_level("DEBUG")
            assert root.level == logging.DEBUG
        finally:
            root.setLevel(old_level)

    def test_applies_warning_level(self) -> None:
        """_apply_logging_level sets root logger to WARNING."""
        root = logging.getLogger()
        old_level = root.level

        try:
            _apply_logging_level("WARNING")
            assert root.level == logging.WARNING
        finally:
            root.setLevel(old_level)

    def test_case_insensitive(self) -> None:
        """_apply_logging_level handles lowercase input."""
        root = logging.getLogger()
        old_level = root.level

        try:
            _apply_logging_level("error")
            assert root.level == logging.ERROR
        finally:
            root.setLevel(old_level)

    def test_ignores_invalid_level(self) -> None:
        """_apply_logging_level ignores invalid level strings."""
        root = logging.getLogger()
        old_level = root.level

        _apply_logging_level("NOT_A_VALID_LEVEL")

        assert root.level == old_level


# ============================================================================
# Message Versioning
# ============================================================================


class TestMessageVersioning:
    """Tests for pub/sub message versioning (v1: prefix gate)."""

    @pytest.mark.asyncio
    async def test_subscriber_parses_v1_logging_level(self) -> None:
        """Subscriber correctly handles a v1:logging_level:<level> message."""
        ctx = _make_worker_context()

        # Two messages: a v1 logging_level, then cancel
        messages = [
            {"type": "subscribe", "data": 1},
            {"type": "message", "data": b"v1:logging_level:DEBUG"},
        ]

        async def _gen():
            for m in messages:
                yield m

        mock_pubsub = MagicMock()
        mock_pubsub.subscribe = AsyncMock()
        mock_pubsub.listen.return_value = _gen()

        mock_valkey_instance = MagicMock()
        mock_valkey_instance.pubsub.return_value = mock_pubsub
        mock_valkey_instance.aclose = AsyncMock()

        root = logging.getLogger()
        old_level = root.level
        root.setLevel(logging.WARNING)

        try:
            with (
                patch("chaoscypher_neuron.settings_sync.queue_client") as mock_qc,
                patch(
                    "chaoscypher_neuron.settings_sync._create_pubsub_client",
                    return_value=mock_valkey_instance,
                ),
                patch(
                    "chaoscypher_neuron.settings_sync.reload_llm_provider",
                    new_callable=AsyncMock,
                ) as mock_reload,
            ):
                mock_qc.client = MagicMock()

                await _listen_to_the_end(ctx, mock_valkey_instance)

            # Level was changed to DEBUG — subscriber parsed v1: payload correctly
            assert root.level == logging.DEBUG
            # reload_llm_provider was NOT called for a logging_level message
            mock_reload.assert_not_called()
        finally:
            root.setLevel(old_level)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "message",
        [b"v1:llm_settings_updated", b"v1:settings_updated:graphrag", b"v1:cache_settings_updated"],
    )
    async def test_subscriber_parses_v1_llm_settings_updated(self, message: bytes) -> None:
        """Subscriber reloads for a settings change: llm, and a graphrag or cache section change."""
        ctx = _make_worker_context()

        messages = [
            {"type": "subscribe", "data": 1},
            {"type": "message", "data": message},
        ]

        async def _gen():
            for m in messages:
                yield m

        mock_pubsub = MagicMock()
        mock_pubsub.subscribe = AsyncMock()
        mock_pubsub.listen.return_value = _gen()

        mock_valkey_instance = MagicMock()
        mock_valkey_instance.pubsub.return_value = mock_pubsub
        mock_valkey_instance.aclose = AsyncMock()

        with (
            patch("chaoscypher_neuron.settings_sync.queue_client") as mock_qc,
            patch(
                "chaoscypher_neuron.settings_sync._create_pubsub_client",
                return_value=mock_valkey_instance,
            ),
            patch(
                "chaoscypher_neuron.settings_sync.reload_llm_provider",
                new_callable=AsyncMock,
            ) as mock_reload,
        ):
            mock_qc.client = MagicMock()

            await _listen_to_the_end(ctx, mock_valkey_instance)

        mock_reload.assert_called_once_with(ctx)

    @pytest.mark.asyncio
    async def test_subscriber_skips_unknown_version(self) -> None:
        """Subscriber logs a warning and skips messages without a v1: prefix."""
        ctx = _make_worker_context()

        messages = [
            {"type": "subscribe", "data": 1},
            # Bare (unversioned) message — the format before v1 was added
            {"type": "message", "data": b"logging_level:DEBUG"},
            # Future version — must also be skipped
            {"type": "message", "data": b"v2:something_new"},
        ]

        async def _gen():
            for m in messages:
                yield m

        mock_pubsub = MagicMock()
        mock_pubsub.subscribe = AsyncMock()
        mock_pubsub.listen.return_value = _gen()

        mock_valkey_instance = MagicMock()
        mock_valkey_instance.pubsub.return_value = mock_pubsub
        mock_valkey_instance.aclose = AsyncMock()

        root = logging.getLogger()
        old_level = root.level
        root.setLevel(logging.WARNING)

        try:
            with (
                patch("chaoscypher_neuron.settings_sync.queue_client") as mock_qc,
                patch(
                    "chaoscypher_neuron.settings_sync._create_pubsub_client",
                    return_value=mock_valkey_instance,
                ),
                patch(
                    "chaoscypher_neuron.settings_sync.reload_llm_provider",
                    new_callable=AsyncMock,
                ) as mock_reload,
            ):
                mock_qc.client = MagicMock()

                await _listen_to_the_end(ctx, mock_valkey_instance)

            # Level must NOT have changed — bare message was skipped
            assert root.level == logging.WARNING
            # reload_llm_provider must NOT have been called — v2 was skipped
            mock_reload.assert_not_called()
        finally:
            root.setLevel(old_level)


# ============================================================================
# Version Counter Reconciliation (Task 7.4)
# ============================================================================


class TestVersionReconciliation:
    """Tests for durable version counter reconciliation on connect."""

    @pytest.mark.asyncio
    async def test_subscriber_catches_up_when_known_version_behind(self) -> None:
        """On connect, if live version > known version, subscriber reloads settings."""
        ctx = _make_worker_context()

        # Only a subscribe confirmation — no real messages, task will be cancelled.
        messages = [{"type": "subscribe", "data": 1}]

        async def _gen():
            for m in messages:
                yield m

        mock_pubsub = MagicMock()
        mock_pubsub.subscribe = AsyncMock()
        mock_pubsub.listen.return_value = _gen()

        # Valkey GET returns version=5; our known version is 3 (behind).
        mock_valkey_instance = MagicMock()
        mock_valkey_instance.pubsub.return_value = mock_pubsub
        mock_valkey_instance.aclose = AsyncMock()
        mock_valkey_instance.get = AsyncMock(return_value=b"5")

        with (
            patch("chaoscypher_neuron.settings_sync.queue_client") as mock_qc,
            patch(
                "chaoscypher_neuron.settings_sync._create_pubsub_client",
                return_value=mock_valkey_instance,
            ),
            patch(
                "chaoscypher_neuron.settings_sync.reload_llm_provider",
                new_callable=AsyncMock,
            ) as mock_reload,
        ):
            mock_qc.client = MagicMock()

            # Inject a known_version of 3 so we're behind live=5.
            with patch("chaoscypher_neuron.settings_sync._known_version", 3):
                await _listen_to_the_end(ctx, mock_valkey_instance)

        # Should have triggered a reload because live (5) > known (3).
        mock_reload.assert_called_once_with(ctx)

    @pytest.mark.asyncio
    async def test_subscriber_no_catchup_when_at_latest(self) -> None:
        """If known_version == live version, no reload on connect."""
        ctx = _make_worker_context()

        messages = [{"type": "subscribe", "data": 1}]

        async def _gen():
            for m in messages:
                yield m

        mock_pubsub = MagicMock()
        mock_pubsub.subscribe = AsyncMock()
        mock_pubsub.listen.return_value = _gen()

        # Live version=5, known_version=5 — already current.
        mock_valkey_instance = MagicMock()
        mock_valkey_instance.pubsub.return_value = mock_pubsub
        mock_valkey_instance.aclose = AsyncMock()
        mock_valkey_instance.get = AsyncMock(return_value=b"5")

        with (
            patch("chaoscypher_neuron.settings_sync.queue_client") as mock_qc,
            patch(
                "chaoscypher_neuron.settings_sync._create_pubsub_client",
                return_value=mock_valkey_instance,
            ),
            patch(
                "chaoscypher_neuron.settings_sync.reload_llm_provider",
                new_callable=AsyncMock,
            ) as mock_reload,
        ):
            mock_qc.client = MagicMock()

            with patch("chaoscypher_neuron.settings_sync._known_version", 5):
                await _listen_to_the_end(ctx, mock_valkey_instance)

        mock_reload.assert_not_called()

    @pytest.mark.asyncio
    async def test_subscriber_no_catchup_when_version_missing(self) -> None:
        """First-time connect with no version key (GET returns None) treats live=0; no reload."""
        ctx = _make_worker_context()

        messages = [{"type": "subscribe", "data": 1}]

        async def _gen():
            for m in messages:
                yield m

        mock_pubsub = MagicMock()
        mock_pubsub.subscribe = AsyncMock()
        mock_pubsub.listen.return_value = _gen()

        # Key doesn't exist yet — GET returns None.
        mock_valkey_instance = MagicMock()
        mock_valkey_instance.pubsub.return_value = mock_pubsub
        mock_valkey_instance.aclose = AsyncMock()
        mock_valkey_instance.get = AsyncMock(return_value=None)

        with (
            patch("chaoscypher_neuron.settings_sync.queue_client") as mock_qc,
            patch(
                "chaoscypher_neuron.settings_sync._create_pubsub_client",
                return_value=mock_valkey_instance,
            ),
            patch(
                "chaoscypher_neuron.settings_sync.reload_llm_provider",
                new_callable=AsyncMock,
            ) as mock_reload,
        ):
            mock_qc.client = MagicMock()

            # known_version=0, live=0 (missing key) — no catchup needed.
            with patch("chaoscypher_neuron.settings_sync._known_version", 0):
                await _listen_to_the_end(ctx, mock_valkey_instance)

        mock_reload.assert_not_called()


# ============================================================================
# Version Counter Reconciliation — held back on reload failure (Task B3)
# ============================================================================


class TestVersionReconciliationOnReloadFailure:
    """``_reconcile_version`` must not advance ``_known_version`` on a failed reload.

    Before this fix, ``_reconcile_version`` advanced ``_known_version`` to the
    live value unconditionally, regardless of whether ``reload_llm_provider``
    actually succeeded. A transient failure (Ollama momentarily down, a new
    database file unopenable) permanently pinned the worker to stale settings
    — or the wrong database file on a database switch — until restart, because
    the next reconcile pass saw ``known == live`` and never retried.
    """

    @pytest.mark.asyncio
    async def test_known_version_not_advanced_on_reload_failure(self) -> None:
        """A failed reload leaves ``_known_version`` behind so the next reconcile retries."""
        from chaoscypher_neuron import settings_sync
        from chaoscypher_neuron.settings_sync import _reconcile_version

        mock_client = MagicMock()
        mock_client.get = AsyncMock(return_value=b"5")

        with (
            patch(
                "chaoscypher_neuron.settings_sync.reload_llm_provider",
                new_callable=AsyncMock,
                return_value=False,
            ) as mock_reload,
            patch("chaoscypher_neuron.settings_sync._known_version", 3),
        ):
            await _reconcile_version(mock_client, {})
            # Reload failed — known_version must remain held back at 3, not
            # jump to the live value of 5.
            assert settings_sync._known_version == 3

            # Because known_version was held back, a second reconcile pass
            # sees live (5) > known (3) again and retries the reload.
            await _reconcile_version(mock_client, {})

        assert mock_reload.call_count == 2

    @pytest.mark.asyncio
    async def test_known_version_advances_on_reload_success(self) -> None:
        """A successful reload advances ``_known_version`` to the live value."""
        from chaoscypher_neuron import settings_sync
        from chaoscypher_neuron.settings_sync import _reconcile_version

        mock_client = MagicMock()
        mock_client.get = AsyncMock(return_value=b"5")

        with (
            patch(
                "chaoscypher_neuron.settings_sync.reload_llm_provider",
                new_callable=AsyncMock,
                return_value=True,
            ) as mock_reload,
            patch("chaoscypher_neuron.settings_sync._known_version", 3),
        ):
            await _reconcile_version(mock_client, {})
            assert settings_sync._known_version == 5

        mock_reload.assert_called_once()
