# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for database deletion safety and cascade."""

import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chaoscypher_core.exceptions import InvalidStateError, NotFoundError, ValidationError


# ============================================================================
# DatabaseRepository Tests
# ============================================================================


def _make_repo(tmp_path):
    """Create DatabaseRepository with temp directory, patching PathSettings."""
    with patch("chaoscypher_core.app_config.PathSettings") as mock_ps:
        mock_ps.return_value.databases_subdir = "databases"
        mock_ps.return_value.app_db_filename = "app.db"
        from chaoscypher_core.database.repository import DatabaseRepository

        return DatabaseRepository(data_root=str(tmp_path))


def _create_db(repo, name: str) -> None:
    """Create a fake database directory with app.db."""
    db_dir = os.path.join(repo.databases_dir, name)
    os.makedirs(db_dir, exist_ok=True)
    Path(os.path.join(db_dir, "app.db")).touch()


class TestDatabaseRepositoryDelete:
    """Tests for DatabaseRepository.delete_database."""

    @pytest.fixture
    def repo(self, tmp_path):
        return _make_repo(tmp_path)

    def test_deletes_directory(self, repo) -> None:
        _create_db(repo, "test_db")
        assert os.path.exists(os.path.join(repo.databases_dir, "test_db"))
        result = repo.delete_database("test_db")
        assert result is True
        assert not os.path.exists(os.path.join(repo.databases_dir, "test_db"))

    def test_blocks_default_deletion(self, repo) -> None:
        _create_db(repo, "default")
        with pytest.raises(ValidationError, match="Cannot delete default"):
            repo.delete_database("default")
        assert os.path.exists(os.path.join(repo.databases_dir, "default"))

    def test_allow_default_override(self, repo) -> None:
        _create_db(repo, "default")
        result = repo.delete_database("default", allow_default=True)
        assert result is True
        assert not os.path.exists(os.path.join(repo.databases_dir, "default"))

    def test_raises_on_nonexistent(self, repo) -> None:
        with pytest.raises(ValidationError, match="does not exist"):
            repo.delete_database("ghost")

    def test_deletes_all_subdirectories(self, repo) -> None:
        _create_db(repo, "mydb")
        db_dir = os.path.join(repo.databases_dir, "mydb")
        os.makedirs(os.path.join(db_dir, "images", "src1"), exist_ok=True)
        Path(os.path.join(db_dir, "images", "src1", "page_1.png")).touch()
        repo.delete_database("mydb")
        assert not os.path.exists(db_dir)


class TestDatabaseRepositoryList:
    """Tests for DatabaseRepository.list_databases."""

    @pytest.fixture
    def repo(self, tmp_path):
        return _make_repo(tmp_path)

    def test_lists_databases(self, repo) -> None:
        _create_db(repo, "alpha")
        _create_db(repo, "beta")
        result = repo.list_databases()
        names = [db.name for db in result]
        assert "alpha" in names
        assert "beta" in names

    def test_empty_directory(self, repo) -> None:
        result = repo.list_databases()
        assert result == []

    def test_excludes_non_database_dirs(self, repo) -> None:
        os.makedirs(os.path.join(repo.databases_dir, "not_a_db"), exist_ok=True)
        result = repo.list_databases()
        assert result == []


# ============================================================================
# DatabasesService Tests
# ============================================================================


class TestDatabaseServiceDelete:
    """Tests for DatabasesService.delete_database."""

    @pytest.fixture
    def mock_repo(self):
        return MagicMock()

    @pytest.fixture
    def mock_settings(self):
        settings = MagicMock()
        settings.current_database = "default"
        return settings

    @pytest.fixture
    def service(self, mock_repo, mock_settings):
        from chaoscypher_cortex.features.databases.service import DatabasesService

        return DatabasesService(database_repository=mock_repo, settings=mock_settings)

    async def test_blocks_active_database_deletion(self, service, mock_repo, mock_settings) -> None:
        mock_settings.current_database = "active_db"
        with pytest.raises(ValidationError, match="currently active"):
            await service.delete_database("active_db")
        mock_repo.delete_database.assert_not_called()

    async def test_delegates_to_repository(self, service, mock_repo) -> None:
        await service.delete_database("other_db")
        mock_repo.delete_database.assert_called_once_with("other_db")

    async def test_repository_validation_error_propagates(self, service, mock_repo) -> None:
        """Core ValidationError from the repository reaches the caller unchanged."""
        mock_repo.delete_database.side_effect = ValidationError("does not exist")
        with pytest.raises(ValidationError, match="does not exist"):
            await service.delete_database("ghost")

    async def test_allows_non_active_database(self, service, mock_settings) -> None:
        mock_settings.current_database = "default"
        await service.delete_database("other_db")


class TestDatabaseDeleteStopsItsJobs:
    """A job left behind ran on the next database of that name and brought a source back."""

    @pytest.fixture
    def queue(self, monkeypatch):
        """The app's queue client, on an empty server."""
        from fakeredis import aioredis

        from chaoscypher_core.queue import queue_client

        monkeypatch.setattr(queue_client, "client", aioredis.FakeRedis())
        monkeypatch.setattr(queue_client, "_connected", True)
        monkeypatch.setattr(queue_client, "_enabled", True)
        # Script handles belong to one server.
        for name in [n for n in vars(queue_client) if n.endswith("_sha")]:
            monkeypatch.setattr(queue_client, name, None)
        monkeypatch.setattr(queue_client, "_persist_cancellation_to_db", MagicMock())
        return queue_client

    @pytest.fixture
    def repo(self, tmp_path):
        repo = _make_repo(tmp_path)
        for name in ("default", "work", "work-2"):
            _create_db(repo, name)
        return repo

    @pytest.fixture
    def service(self, repo):
        from chaoscypher_cortex.features.databases.service import DatabasesService

        return DatabasesService(repo, MagicMock(current_database="default"))

    @staticmethod
    async def _import_url(database_name: str) -> str:
        """A URL import: its job makes the source row itself, in whatever database it finds."""
        from chaoscypher_core.operations.queue_utils import queue_fetch_url

        return await queue_fetch_url("https://example.com", options={}, database_name=database_name)

    @staticmethod
    async def _waiting(queue) -> set[str]:
        raw = await queue.client.zrange("queue:operations:pending", 0, -1)
        return {task_id.decode() for task_id in raw}

    async def test_a_database_made_again_gets_no_job_of_the_deleted_one(
        self, service, repo, queue
    ) -> None:
        old = await self._import_url("work")
        kept = {await self._import_url("work-2"), await self._import_url("default")}

        assert await service.delete_database("work") is True
        _create_db(repo, "work")

        assert await self._waiting(queue) == kept
        assert (await queue.get_task(old))["status"] == "cancelled"
        new = await self._import_url("work")
        assert await self._waiting(queue) == kept | {new}

    async def test_a_running_job_holds_the_delete_until_it_ends(self, service, repo, queue) -> None:
        """Its handler still writes, and would write to a new database of the same name."""
        job = await self._import_url("work")
        waiting = await self._import_url("work")
        await queue.guarded_status_write(
            job, new_status="running", allowed_from=("queued",), extra_fields={"started_at": "now"}
        )
        await queue.set_heartbeat(job, ttl_seconds=30)

        for _ in range(2):
            with pytest.raises(InvalidStateError, match="Try again"):
                await service.delete_database("work")
            assert repo.get_database("work") is not None
        assert await queue.is_task_cancelled(job)
        assert (await queue.get_task(waiting))["status"] == "cancelled"

        await queue.complete_task_atomic("operations", job)
        assert await service.delete_database("work") is True
        assert repo.get_database("work") is None

    @pytest.mark.parametrize(("current", "name"), [("work", "default"), ("work", "work")])
    async def test_a_refused_delete_cancels_nothing(self, repo, queue, current, name) -> None:
        from chaoscypher_cortex.features.databases.service import DatabasesService

        job = await self._import_url(name)
        with pytest.raises(ValidationError):
            await DatabasesService(repo, MagicMock(current_database=current)).delete_database(name)
        assert await self._waiting(queue) == {job}

    @pytest.mark.parametrize("fault", ["not_connected", "gone"])
    async def test_a_queue_that_does_not_answer_does_not_stop_the_delete(
        self, service, repo, queue, monkeypatch, fault
    ) -> None:
        """Cortex runs without a queue; the caller is told, so that it can say so."""
        if fault == "not_connected":
            monkeypatch.setattr(queue, "client", None)
        else:
            broken = MagicMock()
            broken.scan_iter.side_effect = ConnectionError("gone")
            monkeypatch.setattr(queue, "client", broken)

        assert await service.delete_database("work") is False
        assert repo.get_database("work") is None

    async def test_with_queueing_off_there_is_nothing_to_warn_of(
        self, service, queue, monkeypatch
    ) -> None:
        monkeypatch.setattr(queue, "client", None)
        monkeypatch.setattr(queue, "_enabled", False)
        assert await service.delete_database("work") is True

    @pytest.mark.parametrize("answered", [True, False])
    async def test_the_event_says_when_jobs_may_be_left(self, monkeypatch, answered) -> None:
        from chaoscypher_cortex.features.databases import api

        bus = MagicMock()
        monkeypatch.setattr(api, "event_bus", bus)
        service = MagicMock(delete_database=AsyncMock(return_value=answered))

        response = await api.delete_database("user", "work", service)

        assert response.status_code == 204
        action = bus.emit.call_args.kwargs["action"]
        assert action.startswith("Database deleted: work")
        assert ("jobs were not cancelled" in action) is not answered


class TestDatabaseServiceSwitch:
    """Tests for DatabasesService.switch_database."""

    @pytest.fixture
    def mock_repo(self):
        repo = MagicMock()
        db_info = MagicMock()
        db_info.model_dump.return_value = {
            "name": "new_db",
            "path": "/tmp/new_db",
            "exists": True,
            "size": 1024,
            "last_modified": None,
        }
        repo.get_database.return_value = db_info
        return repo

    @pytest.fixture
    def mock_settings(self):
        settings = MagicMock()
        settings.current_database = "default"
        return settings

    @pytest.fixture
    def service(self, mock_repo, mock_settings):
        from chaoscypher_cortex.features.databases.service import DatabasesService

        return DatabasesService(database_repository=mock_repo, settings=mock_settings)

    @pytest.fixture(autouse=True)
    def opened(self, monkeypatch) -> MagicMock:
        """What the upgrade gate says of the database once it is opened."""
        state = MagicMock(ready=True)
        monkeypatch.setattr(
            "chaoscypher_cortex.features.databases.service.serving_state", lambda _path: state
        )
        return state

    @patch("chaoscypher_cortex.features.databases.service.get_config_manager")
    @patch("chaoscypher_cortex.features.databases.service.init_database")
    def test_a_database_that_waits_on_an_upgrade_is_not_switched_to(
        self,
        _mock_init,  # noqa: PT019 - @patch param, not fixture
        mock_config,
        service,
        opened,
    ) -> None:
        """The switch went through, and every page became the Maintenance page."""
        opened.ready, opened.message, opened.blocked_on = False, "It was put back.", ["0030"]
        with pytest.raises(InvalidStateError, match="It was put back"):
            service.switch_database("new_db")
        mock_config.return_value.update_settings.assert_not_called()

    @patch("chaoscypher_cortex.features.databases.service.get_config_manager")
    @patch("chaoscypher_cortex.features.databases.service.init_database")
    def test_opens_the_database_then_saves_the_choice(
        self, mock_init, mock_config, service
    ) -> None:
        """One an older version last opened is upgraded here, not left behind the schema."""
        result = service.switch_database("new_db")
        mock_init.assert_called_once_with("new_db")
        assert result.success is True
        assert result.database == "new_db"
        mock_config.return_value.update_settings.assert_called_once_with(
            {"current_database": "new_db"}
        )

    def test_raises_on_nonexistent_database(self, service, mock_repo) -> None:
        mock_repo.get_database.return_value = None
        with pytest.raises(NotFoundError):
            service.switch_database("ghost")

    @patch("chaoscypher_cortex.features.databases.service.get_config_manager")
    @patch(
        "chaoscypher_cortex.features.databases.service.init_database",
        side_effect=RuntimeError("disk full"),
    )
    def test_a_database_that_does_not_open_is_not_switched_to(
        self,
        _mock_init,  # noqa: PT019 - @patch param, not fixture
        mock_config,
        service,
    ) -> None:
        with pytest.raises(RuntimeError, match="disk full"):
            service.switch_database("new_db")
        mock_config.return_value.update_settings.assert_not_called()

    def test_the_saved_choice_and_the_running_one_agree(
        self, service, tmp_path, monkeypatch
    ) -> None:
        """Nothing runs after the save that could fail and leave the two apart."""
        import yaml

        from chaoscypher_core import app_config
        from chaoscypher_core.app_config.manager import ConfigManager

        manager = ConfigManager(str(tmp_path / "settings.yaml"))
        monkeypatch.setattr(
            "chaoscypher_cortex.features.databases.service.get_config_manager", lambda: manager
        )
        monkeypatch.setattr(
            "chaoscypher_cortex.features.databases.service.init_database", lambda _name: None
        )
        before = app_config.get_settings()
        try:
            service.switch_database("new_db")
            assert app_config.get_settings().current_database == "new_db"
        finally:
            app_config.set_settings(before)
        saved = yaml.safe_load((tmp_path / "settings.yaml").read_text(encoding="utf-8"))
        assert saved["current_database"] == "new_db"
