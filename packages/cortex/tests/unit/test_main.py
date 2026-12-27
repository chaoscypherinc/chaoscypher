# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Unit tests for the Cortex Click CLI entrypoint (``chaoscypher_cortex.main``).

Covers the ``start`` and ``status`` commands and the ``_HealthCheckFilter``
log filter. Heavy side effects — building the FastAPI app at import time,
launching uvicorn, initialising the database, and issuing the health-check
HTTP request — are all patched so nothing real is launched.

Importing ``chaoscypher_cortex.main`` runs ``create_app()`` at module scope.
We patch ``app_factory.create_app`` with a lightweight stub *before* the
first import so the module loads cheaply and deterministically.
"""

from __future__ import annotations

import importlib
import logging
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner


def _import_main():
    """Import ``chaoscypher_cortex.main`` with ``create_app`` stubbed.

    Returns the imported module. Safe to call repeatedly — if the module is
    already imported the stub patch is a harmless no-op for module scope.
    """
    with patch(
        "chaoscypher_cortex.app_factory.create_app",
        return_value=MagicMock(name="FastAPIApp"),
    ):
        return importlib.import_module("chaoscypher_cortex.main")


@pytest.fixture(scope="module")
def main_module():
    """The imported main module (shared across this file's tests)."""
    return _import_main()


# ---------------------------------------------------------------------------
# _HealthCheckFilter
# ---------------------------------------------------------------------------


def test_health_filter_drops_health_records(main_module) -> None:
    """Records mentioning /health are filtered out of the access log."""
    log_filter = main_module._HealthCheckFilter()
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='GET /health HTTP/1.1" 200',
        args=(),
        exc_info=None,
    )
    assert log_filter.filter(record) is False


def test_health_filter_drops_api_health_records(main_module) -> None:
    """The readiness probe path /api/v1/health is also suppressed."""
    log_filter = main_module._HealthCheckFilter()
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='GET /api/v1/health HTTP/1.1" 200',
        args=(),
        exc_info=None,
    )
    assert log_filter.filter(record) is False


def test_health_filter_keeps_non_health_records(main_module) -> None:
    """Ordinary access-log records pass through the filter."""
    log_filter = main_module._HealthCheckFilter()
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='GET /api/v1/nodes HTTP/1.1" 200',
        args=(),
        exc_info=None,
    )
    assert log_filter.filter(record) is True


# ---------------------------------------------------------------------------
# start command
# ---------------------------------------------------------------------------


def _make_settings(port: int = 8000, workers: int = 4) -> MagicMock:
    settings = MagicMock()
    settings.ports.web_ui_api = port
    settings.current_database = "default"
    settings.services.uvicorn_workers = workers
    settings.timeouts.health_check = 5
    return settings


@pytest.mark.parametrize(
    ("access", "account", "container", "named", "host", "dev_mode"),
    [
        ("unanswered", False, False, None, "127.0.0.1", False),
        ("unanswered", True, False, None, "0.0.0.0", False),  # from before the question
        ("this_computer", True, False, None, "127.0.0.1", False),
        ("home_network", True, False, None, "0.0.0.0", False),
        ("this_computer", True, True, None, "0.0.0.0", False),  # the published port decides
        ("this_computer", True, False, "0.0.0.0", "0.0.0.0", False),
        # DEV_MODE switches the sign-in check off, so the setting alone opens nothing.
        ("home_network", True, False, None, "127.0.0.1", True),
        ("home_network", True, False, "0.0.0.0", "0.0.0.0", True),
    ],
)
def test_start_listens_where_setup_said(
    main_module,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    access: str,
    account: bool,
    container: bool,
    named: str | None,
    host: str,
    dev_mode: bool,
) -> None:
    from chaoscypher_core.app_config import SecuritySettings
    from chaoscypher_core.utils import network_access

    settings = _make_settings()
    settings.security = SecuritySettings(network_access=access)
    settings.dev_mode = dev_mode
    settings.local_auth.credentials_path = tmp_path / "credentials.json"
    if account:
        settings.local_auth.credentials_path.touch()
    monkeypatch.setattr(network_access, "in_container", lambda: container)
    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch("chaoscypher_core.database.engine.init_database"),
        patch.object(main_module.uvicorn, "run") as run,
    ):
        result = CliRunner().invoke(
            main_module.cli, ["start", *(["--host", named] if named else [])]
        )
    assert result.exit_code == 0, result.output
    assert run.call_args.kwargs["host"] == host
    assert ("only this computer is let in" in result.output) is (
        named is not None and access == "this_computer"
    )
    assert ("DEV_MODE" in result.output) is (dev_mode and named is None)


def test_setup_code_only_reads(main_module) -> None:
    """Made here, by root in a ``docker exec``, the server could not read its own code."""
    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.services.local_auth import CredentialsFile, SetupCode

    path = get_settings().local_auth.credentials_path
    none = CliRunner().invoke(main_module.cli, ["setup-code"])
    assert none.exit_code == 1
    assert SetupCode(path).read() is None
    made = SetupCode(path).ensure()
    assert CliRunner().invoke(main_module.cli, ["setup-code"]).output.strip() == made
    CredentialsFile(path).initialize("admin", "a-Password-1")
    assert made not in CliRunner().invoke(main_module.cli, ["setup-code"]).output


def test_network_access_is_the_way_back(main_module) -> None:
    from chaoscypher_core.app_config import get_settings

    shown = CliRunner().invoke(main_module.cli, ["network-access"])
    assert "Not answered yet" in shown.output
    changed = CliRunner().invoke(main_module.cli, ["network-access", "home-network"])
    assert changed.exit_code == 0
    assert "Restart the server" in changed.output
    assert get_settings().security.network_access == "home_network"


def test_network_access_as_root_leaves_no_file_the_server_cannot_read(
    main_module, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.app_config import network_access as command

    monkeypatch.setattr(command, "_would_leave_files_of_root", lambda folder: True)
    refused = CliRunner().invoke(main_module.cli, ["network-access", "home-network"])
    assert refused.exit_code == 1
    assert "docker exec -u appuser" in refused.output
    assert get_settings().security.network_access == "unanswered"


def test_start_runs_uvicorn_with_default_port(main_module, monkeypatch: pytest.MonkeyPatch) -> None:
    """``start`` resolves the port from settings and launches uvicorn."""
    # The address depends on the place, and the tests may run in a container themselves.
    monkeypatch.setattr("chaoscypher_core.utils.network_access.in_container", lambda: False)
    settings = _make_settings(port=8123, workers=3)

    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch("chaoscypher_core.database.engine.init_database") as mock_init,
        patch.object(main_module.uvicorn, "run") as mock_run,
    ):
        result = CliRunner().invoke(main_module.cli, ["start"])

    assert result.exit_code == 0, result.output
    mock_init.assert_called_once_with(
        "default",
        data_dir=settings.paths.data_dir,
        databases_subdir=settings.paths.databases_subdir,
        app_db_filename=settings.paths.app_db_filename,
        strict_schema_drift=settings.database.strict_schema_drift,
    )
    mock_run.assert_called_once()
    kwargs = mock_run.call_args.kwargs
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 8123
    assert kwargs["reload"] is False
    # workers come from settings when not reloading
    assert kwargs["workers"] == 3
    assert kwargs["server_header"] is False


def test_start_custom_port_overrides_settings(main_module) -> None:
    """An explicit --port overrides the settings-derived default."""
    settings = _make_settings(port=8000)

    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch("chaoscypher_core.database.engine.init_database"),
        patch.object(main_module.uvicorn, "run") as mock_run,
    ):
        result = CliRunner().invoke(main_module.cli, ["start", "--port", "9000"])

    assert result.exit_code == 0, result.output
    assert mock_run.call_args.kwargs["port"] == 9000


def test_start_reload_forces_single_worker(main_module) -> None:
    """--reload forces workers=1 (mutually exclusive with multi-worker)."""
    settings = _make_settings(workers=8)

    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch("chaoscypher_core.database.engine.init_database"),
        patch.object(main_module.uvicorn, "run") as mock_run,
    ):
        result = CliRunner().invoke(main_module.cli, ["start", "--reload"])

    assert result.exit_code == 0, result.output
    kwargs = mock_run.call_args.kwargs
    assert kwargs["reload"] is True
    assert kwargs["workers"] == 1


def test_start_registers_health_filter(main_module) -> None:
    """``start`` attaches the _HealthCheckFilter to the uvicorn.access logger."""
    settings = _make_settings()
    access_logger = logging.getLogger("uvicorn.access")
    before = list(access_logger.filters)

    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch("chaoscypher_core.database.engine.init_database"),
        patch.object(main_module.uvicorn, "run"),
    ):
        result = CliRunner().invoke(main_module.cli, ["start"])

    assert result.exit_code == 0, result.output
    added = [f for f in access_logger.filters if f not in before]
    assert any(isinstance(f, main_module._HealthCheckFilter) for f in added)
    # Clean up the filter we added so we don't leak state into other tests.
    for f in added:
        access_logger.removeFilter(f)


def test_start_refuses_pre_squash_database_lineage(main_module) -> None:
    """A pre-squash database exits with the guided message, never a traceback.

    ``init_database`` raises ``UnsupportedDatabaseLineageError`` when the
    database is stamped at a revision from the retired pre-2026-06-02
    lineage. ``start`` must print that guidance and exit non-zero *cleanly*
    — uvicorn must never be reached, and the operator must not have to read
    a stack trace to learn what to do.
    """
    from chaoscypher_core.exceptions import UnsupportedDatabaseLineageError

    settings = _make_settings()
    exc = UnsupportedDatabaseLineageError("0044")

    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch("chaoscypher_core.database.engine.init_database", side_effect=exc),
        patch.object(main_module.uvicorn, "run") as mock_run,
    ):
        result = CliRunner().invoke(main_module.cli, ["start"])

    assert result.exit_code != 0
    assert result.exception is None or isinstance(result.exception, SystemExit), (
        f"start leaked a traceback instead of exiting cleanly: {result.exception!r}"
    )
    mock_run.assert_not_called()
    assert "0044" in result.output
    assert "2026-06-02" in result.output


# ---------------------------------------------------------------------------
# status command
# ---------------------------------------------------------------------------


def test_status_healthy(main_module) -> None:
    """A 200 from /health prints the healthy message and exits 0."""
    settings = _make_settings(port=8000)
    response = MagicMock()
    response.status_code = 200

    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch("httpx.get", return_value=response) as mock_get,
    ):
        result = CliRunner().invoke(main_module.cli, ["status"])

    assert result.exit_code == 0, result.output
    assert "healthy" in result.output
    mock_get.assert_called_once()


def test_status_connection_error_aborts(main_module) -> None:
    """A connection error reports the failure and aborts (non-zero exit)."""
    settings = _make_settings(port=8000)

    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch("httpx.get", side_effect=ConnectionError("refused")),
    ):
        result = CliRunner().invoke(main_module.cli, ["status"])

    assert result.exit_code != 0
    assert "not responding" in result.output


def test_status_unexpected_status_aborts(main_module) -> None:
    """A non-200 response falls through to the 'unexpected status' abort."""
    settings = _make_settings(port=8000)
    response = MagicMock()
    response.status_code = 503

    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch("httpx.get", return_value=response),
    ):
        result = CliRunner().invoke(main_module.cli, ["status"])

    assert result.exit_code != 0
    assert "unexpected status" in result.output
