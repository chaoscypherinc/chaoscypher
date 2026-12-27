# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for the compose command group (build / up / down / run).

All four subcommands shell out to ComposeService (an async helper in
chaoscypher_core). Every test mocks ComposeConfig.from_yaml and ComposeService
so no real async subprocess or network I/O occurs.

Coverage targets (per module):
  commands/compose/build.py   ≥ 85 %
  commands/compose/up.py      ≥ 85 %
  commands/compose/run.py     ≥ 85 %
  commands/compose/down.py    ≥ 85 %
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from click.testing import CliRunner

from chaoscypher_cli.commands.compose.build import build
from chaoscypher_cli.commands.compose.down import down
from chaoscypher_cli.commands.compose.run import run
from chaoscypher_cli.commands.compose.up import up
from chaoscypher_cli.utils.console import echo_wait


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_compose_config(
    name: str = "test-composition",
    package_count: int = 2,
    port: int = 8000,
) -> MagicMock:
    """Return a minimal ComposeConfig mock."""
    cfg = MagicMock()
    cfg.name = name
    cfg.packages = [MagicMock() for _ in range(package_count)]
    cfg.package_specs = cfg.packages
    cfg.settings = MagicMock()
    cfg.settings.merge_strategy = MagicMock()
    cfg.settings.merge_strategy.value = "namespace"
    cfg.settings.port = port
    cfg.resolved_output_dir = Path("/fake/output")
    return cfg


def _make_success_result(
    packages: list[str] | None = None,
    entities: int = 10,
    relationships: int = 5,
    output_dir: Path | None = None,
) -> MagicMock:
    """Return a successful CompositionResult mock."""
    result = MagicMock()
    result.success = True
    result.packages_included = packages or ["pkg-a", "pkg-b"]
    result.total_entities = entities
    result.total_relationships = relationships
    result.output_dir = output_dir or Path("/fake/output")
    result.errors = []
    result.warnings = []
    return result


def _make_failure_result(errors: list[str] | None = None) -> MagicMock:
    """Return a failed CompositionResult mock."""
    result = MagicMock()
    result.success = False
    result.errors = errors or ["Something went wrong"]
    result.packages_included = []
    return result


def _make_compose_error(message: str = "compose failed", details: dict | None = None) -> Any:
    """Return a ComposeError-like exception."""
    from chaoscypher_core.services.compose import ComposeError

    return ComposeError(message=message, stage="test", details=details)


# ---------------------------------------------------------------------------
# Shared patch targets
# ---------------------------------------------------------------------------

_BUILD_CONFIG = "chaoscypher_cli.commands.compose.build.ComposeConfig"
_BUILD_SERVICE = "chaoscypher_cli.commands.compose.build.ComposeService"
_BUILD_AUTH = "chaoscypher_cli.commands.compose.build.get_auth_config"
_BUILD_LEXICON = "chaoscypher_cli.commands.compose.build.get_lexicon_url"

_UP_CONFIG = "chaoscypher_cli.commands.compose.up.ComposeConfig"
_UP_SERVICE = "chaoscypher_cli.commands.compose.up.ComposeService"
_UP_AUTH = "chaoscypher_cli.commands.compose.up.get_auth_config"
_UP_LEXICON = "chaoscypher_cli.commands.compose.up.get_lexicon_url"

_DOWN_CONFIG = "chaoscypher_cli.commands.compose.down.ComposeConfig"
_DOWN_SERVICE = "chaoscypher_cli.commands.compose.down.ComposeService"

_RUN_CONFIG = "chaoscypher_cli.commands.compose.run.ComposeConfig"
_RUN_SERVICE = "chaoscypher_cli.commands.compose.run.ComposeService"


def _make_async(return_value: Any) -> AsyncMock:
    """Return an AsyncMock that resolves to return_value."""
    return AsyncMock(return_value=return_value)


# ---------------------------------------------------------------------------
# build command
# ---------------------------------------------------------------------------


class TestBuildHappyPath:
    """compose build succeeds — asserts output and service interactions."""

    def test_happy_path_exits_0(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.build = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(build, ["--config", str(config_file)])

        assert result.exit_code == 0, result.output

    def test_happy_path_calls_service_build(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.build = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance) as mock_svc_cls,
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            runner.invoke(build, ["--config", str(config_file)])
            mock_svc_cls.assert_called_once()
            # The documented default: a bare `compose build` is a full
            # rebuild, matching ComposeService.build/GraphMerger.merge.
            mock_service_instance.build.assert_called_once_with(
                compose_cfg, clean=True, replace_unmarked=False
            )

    def test_happy_path_output_mentions_composition_name(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config(name="my-test-composition")
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.build = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(build, ["--config", str(config_file)])

        assert "my-test-composition" in result.output

    def test_clean_flag_forwarded_to_service(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.build = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            runner.invoke(build, ["--config", str(config_file), "--clean"])
            mock_service_instance.build.assert_called_once_with(
                compose_cfg, clean=True, replace_unmarked=False
            )

    def test_no_clean_flag_forwarded_to_service(self, tmp_path: Path) -> None:
        """`--no-clean` is the only way to get the upsert build."""
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.build = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            runner.invoke(build, ["--config", str(config_file), "--no-clean"])
            mock_service_instance.build.assert_called_once_with(
                compose_cfg, clean=False, replace_unmarked=False
            )

    def test_with_auth_creates_service_with_credentials(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_auth = MagicMock()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.build = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance) as mock_svc_cls,
            patch(_BUILD_AUTH, return_value=mock_auth),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            runner.invoke(build, ["--config", str(config_file)])
            mock_svc_cls.assert_called_once_with(
                auth=mock_auth, lexicon_url="https://lexicon.example.com", say=echo_wait
            )

    def test_warnings_printed_when_present(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_result.warnings = ["deprecated package version", "slow merge detected"]
        mock_service_instance = MagicMock()
        mock_service_instance.build = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(build, ["--config", str(config_file)])

        assert "deprecated package version" in result.output
        assert result.exit_code == 0


class TestBuildFailurePath:
    """compose build failure paths — result.success=False or ComposeError."""

    def test_service_failure_exits_1(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_failure_result(errors=["Package not found in hub"])
        mock_service_instance = MagicMock()
        mock_service_instance.build = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(build, ["--config", str(config_file)])

        assert result.exit_code == 1

    def test_service_failure_prints_errors(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_failure_result(errors=["Package not found in hub"])
        mock_service_instance = MagicMock()
        mock_service_instance.build = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(build, ["--config", str(config_file)])

        assert "Package not found in hub" in result.output

    def test_compose_error_exits_1(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        err = _make_compose_error("network timeout during resolve")
        mock_service_instance = MagicMock()
        mock_service_instance.build = AsyncMock(side_effect=err)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(build, ["--config", str(config_file)])

        assert result.exit_code == 1
        assert "network timeout during resolve" in result.output

    def test_compose_error_with_details_printed(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        err = _make_compose_error(
            "resolve error", details={"package": "my-pkg", "hint": "check name"}
        )
        mock_service_instance = MagicMock()
        mock_service_instance.build = AsyncMock(side_effect=err)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(build, ["--config", str(config_file)])

        assert result.exit_code == 1

    def test_config_load_exception_exits_1(self, tmp_path: Path) -> None:
        """ComposeConfig.from_yaml raising a non-FileNotFoundError exits 1."""
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("broken: yaml: !!!\n")

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.side_effect = ValueError("invalid schema")
            result = runner.invoke(build, ["--config", str(config_file)])

        assert result.exit_code == 1
        assert "Failed to load config" in result.output

    def test_internal_file_not_found_exits_1(self, tmp_path: Path) -> None:
        """ComposeConfig.from_yaml raises FileNotFoundError with existing file → exits 1."""
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")  # file exists so Click passes

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.side_effect = FileNotFoundError("referenced resource missing")
            result = runner.invoke(build, ["--config", str(config_file)])

        assert result.exit_code == 1
        assert "not found" in result.output.lower()

    def test_config_file_not_found_exits_2(self, tmp_path: Path) -> None:
        """Missing config file: click's exists=True gate fires first → exit 2."""
        runner = CliRunner()
        result = runner.invoke(build, ["--config", str(tmp_path / "missing.yaml")])
        # Click raises UsageError when exists=True and file is absent → exit 2
        assert result.exit_code == 2


class TestBuildCommandMeta:
    """Command registration / --help."""

    def test_build_cmd_name(self) -> None:
        assert build.name == "build"

    def test_help_exits_0(self) -> None:
        runner = CliRunner()
        result = runner.invoke(build, ["--help"])
        assert result.exit_code == 0

    def test_help_mentions_clean(self) -> None:
        runner = CliRunner()
        result = runner.invoke(build, ["--help"])
        assert "clean" in result.output.lower()

    def test_help_mentions_config(self) -> None:
        runner = CliRunner()
        result = runner.invoke(build, ["--help"])
        assert "config" in result.output.lower()


# ---------------------------------------------------------------------------
# up command
# ---------------------------------------------------------------------------


class TestUpHappyPath:
    """compose up — foreground and detached modes."""

    def test_happy_path_exits_0(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.up = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(up, ["--config", str(config_file)])

        assert result.exit_code == 0, result.output

    def test_detach_flag_forwarded(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.up = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            runner.invoke(up, ["--config", str(config_file), "--detach"])
            mock_service_instance.up.assert_called_once_with(
                compose_cfg, rebuild=False, detach=True
            )

    def test_build_flag_forwarded(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.up = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            runner.invoke(up, ["--config", str(config_file), "--build"])
            mock_service_instance.up.assert_called_once_with(
                compose_cfg, rebuild=True, detach=False
            )

    def test_port_override_applied(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config(port=8000)
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.up = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            runner.invoke(up, ["--config", str(config_file), "--port", "9999"])

        # The settings.port should be updated by the command
        assert compose_cfg.settings.port == 9999

    def test_detach_success_message(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config(port=8500)
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.up = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(up, ["--config", str(config_file), "--detach"])

        assert "background" in result.output.lower() or "started" in result.output.lower()

    def test_foreground_stopped_message(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.up = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(up, ["--config", str(config_file)])

        assert "stopped" in result.output.lower() or "composition" in result.output.lower()

    def test_no_auth_note_printed(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.up = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(up, ["--config", str(config_file)])

        assert "not logged in" in result.output.lower() or "login" in result.output.lower()


class TestComposeAuthHint:
    """Not-logged-in hint must name the real command: chaoscypher lexicon login.

    There is no top-level `chaoscypher login` command — the login command
    is registered under the `lexicon` group only.
    """

    def test_up_not_logged_in_hint_names_lexicon_login(self, tmp_path: Path) -> None:
        """Compose up without auth prints the lexicon login hint."""
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.up = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(up, ["--config", str(config_file)])

        assert "Run 'chaoscypher lexicon login' to authenticate." in result.output

    def test_build_not_logged_in_hint_names_lexicon_login(self, tmp_path: Path) -> None:
        """Compose build without auth prints the lexicon login hint."""
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_success_result()
        mock_service_instance = MagicMock()
        mock_service_instance.build = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(build, ["--config", str(config_file)])

        assert "Run 'chaoscypher lexicon login' to authenticate." in result.output


class TestUpFailurePath:
    """compose up failure paths."""

    def test_service_failure_exits_1(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_result = _make_failure_result(errors=["server port in use"])
        mock_service_instance = MagicMock()
        mock_service_instance.up = _make_async(mock_result)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(up, ["--config", str(config_file)])

        assert result.exit_code == 1
        assert "server port in use" in result.output

    def test_compose_error_exits_1(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        err = _make_compose_error("failed to start: disk full")
        mock_service_instance = MagicMock()
        mock_service_instance.up = AsyncMock(side_effect=err)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(up, ["--config", str(config_file)])

        assert result.exit_code == 1
        assert "failed to start: disk full" in result.output

    def test_compose_error_with_details(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        err = _make_compose_error("start error", details={"port": "8000", "hint": "check firewall"})
        mock_service_instance = MagicMock()
        mock_service_instance.up = AsyncMock(side_effect=err)

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(up, ["--config", str(config_file)])

        assert result.exit_code == 1

    def test_config_load_exception_exits_1(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("broken: yaml\n")

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.side_effect = RuntimeError("yaml parse error")
            result = runner.invoke(up, ["--config", str(config_file)])

        assert result.exit_code == 1

    def test_keyboard_interrupt_handled(self, tmp_path: Path) -> None:
        """KeyboardInterrupt during foreground up prints shutdown message."""
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_service_instance = MagicMock()
        mock_service_instance.up = AsyncMock(side_effect=KeyboardInterrupt())

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(up, ["--config", str(config_file)])

        assert "shutting down" in result.output.lower()

    def test_internal_file_not_found_exits_1(self, tmp_path: Path) -> None:
        """ComposeConfig.from_yaml raises FileNotFoundError with existing file → exits 1."""
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")  # file exists so Click passes

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.side_effect = FileNotFoundError("referenced file missing")
            result = runner.invoke(up, ["--config", str(config_file)])

        assert result.exit_code == 1
        assert "not found" in result.output.lower()

    def test_missing_config_file_exits_2(self, tmp_path: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(up, ["--config", str(tmp_path / "missing.yaml")])
        assert result.exit_code == 2


class TestUpCommandMeta:
    """Command registration / --help."""

    def test_up_cmd_name(self) -> None:
        assert up.name == "up"

    def test_help_exits_0(self) -> None:
        runner = CliRunner()
        result = runner.invoke(up, ["--help"])
        assert result.exit_code == 0

    def test_help_mentions_detach(self) -> None:
        runner = CliRunner()
        result = runner.invoke(up, ["--help"])
        assert "detach" in result.output.lower()

    def test_help_mentions_port(self) -> None:
        runner = CliRunner()
        result = runner.invoke(up, ["--help"])
        assert "port" in result.output.lower()

    def test_help_mentions_build(self) -> None:
        runner = CliRunner()
        result = runner.invoke(up, ["--help"])
        assert "build" in result.output.lower()


# ---------------------------------------------------------------------------
# run command
# ---------------------------------------------------------------------------


class TestRunHappyPath:
    """compose run — runs a command in composition context."""

    def test_happy_path_exits_service_exit_code(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_service_instance = MagicMock()
        mock_service_instance.run = _make_async(0)  # exit code 0

        runner = CliRunner()
        with (
            patch(_RUN_CONFIG) as mock_cfg_cls,
            patch(_RUN_SERVICE, return_value=mock_service_instance),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(run, ["--config", str(config_file), "python", "script.py"])

        assert result.exit_code == 0, result.output

    def test_nonzero_service_exit_code_propagated(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_service_instance = MagicMock()
        mock_service_instance.run = _make_async(42)  # non-zero exit

        runner = CliRunner()
        with (
            patch(_RUN_CONFIG) as mock_cfg_cls,
            patch(_RUN_SERVICE, return_value=mock_service_instance),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(run, ["--config", str(config_file), "pytest", "tests/"])

        assert result.exit_code == 42

    def test_command_argv_forwarded_to_service(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_service_instance = MagicMock()
        mock_service_instance.run = _make_async(0)

        runner = CliRunner()
        with (
            patch(_RUN_CONFIG) as mock_cfg_cls,
            patch(_RUN_SERVICE, return_value=mock_service_instance),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            # Use '--' to prevent Click from interpreting flags like -m as options
            runner.invoke(
                run,
                ["--config", str(config_file), "--", "python", "script.py"],
            )
            mock_service_instance.run.assert_called_once_with(compose_cfg, ["python", "script.py"])

    def test_output_mentions_command(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config(name="my-comp")
        mock_service_instance = MagicMock()
        mock_service_instance.run = _make_async(0)

        runner = CliRunner()
        with (
            patch(_RUN_CONFIG) as mock_cfg_cls,
            patch(_RUN_SERVICE, return_value=mock_service_instance),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(run, ["--config", str(config_file), "pytest", "tests/"])

        assert "pytest" in result.output or "my-comp" in result.output


class TestRunFailurePath:
    """compose run failure paths."""

    def test_compose_error_exits_1(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        err = _make_compose_error("env setup failed")
        mock_service_instance = MagicMock()
        mock_service_instance.run = AsyncMock(side_effect=err)

        runner = CliRunner()
        with (
            patch(_RUN_CONFIG) as mock_cfg_cls,
            patch(_RUN_SERVICE, return_value=mock_service_instance),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(run, ["--config", str(config_file), "python", "script.py"])

        assert result.exit_code == 1
        assert "env setup failed" in result.output

    def test_config_load_exception_exits_1(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("bad: yaml\n")

        runner = CliRunner()
        with (
            patch(_RUN_CONFIG) as mock_cfg_cls,
        ):
            mock_cfg_cls.from_yaml.side_effect = ValueError("bad schema")
            result = runner.invoke(run, ["--config", str(config_file), "python", "x.py"])

        assert result.exit_code == 1

    def test_missing_config_file_exits_2(self, tmp_path: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(run, ["--config", str(tmp_path / "missing.yaml"), "python", "x.py"])
        assert result.exit_code == 2

    def test_config_file_not_found_error_exits_1(self, tmp_path: Path) -> None:
        """ComposeConfig.from_yaml raises FileNotFoundError → exits 1 with message."""
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        runner = CliRunner()
        with (
            patch(_RUN_CONFIG) as mock_cfg_cls,
        ):
            mock_cfg_cls.from_yaml.side_effect = FileNotFoundError("yaml gone")
            result = runner.invoke(run, ["--config", str(config_file), "python", "x.py"])

        assert result.exit_code == 1
        assert "not found" in result.output.lower()


class TestRunCommandMeta:
    """Command registration / --help."""

    def test_run_cmd_name(self) -> None:
        assert run.name == "run"

    def test_help_exits_0(self) -> None:
        runner = CliRunner()
        result = runner.invoke(run, ["--help"])
        assert result.exit_code == 0

    def test_help_mentions_config(self) -> None:
        runner = CliRunner()
        result = runner.invoke(run, ["--help"])
        assert "config" in result.output.lower()

    def test_options_after_the_command_belong_to_the_command(self, tmp_path: Path) -> None:
        """``--yes`` after the command's first word reaches the command, not ``compose run``."""
        config_file = tmp_path / "my.yaml"
        config_file.write_text("name: x\n")
        ctx = run.make_context(
            "run", ["-c", str(config_file), "chaoscypher", "db", "migrate", "apply", "--yes"]
        )
        assert ctx.params["config"] == str(config_file)
        assert ctx.params["command"] == ("chaoscypher", "db", "migrate", "apply", "--yes")


# ---------------------------------------------------------------------------
# down command
# ---------------------------------------------------------------------------


class TestDownHappyPath:
    """compose down — stops composition."""

    def test_happy_path_exits_0(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_service_instance = MagicMock()
        mock_service_instance.down = _make_async(None)

        runner = CliRunner()
        with (
            patch(_DOWN_CONFIG) as mock_cfg_cls,
            patch(_DOWN_SERVICE, return_value=mock_service_instance),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(down, ["--config", str(config_file)])

        assert result.exit_code == 0, result.output

    def test_service_down_called_with_config(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        mock_service_instance = MagicMock()
        mock_service_instance.down = _make_async(None)

        runner = CliRunner()
        with (
            patch(_DOWN_CONFIG) as mock_cfg_cls,
            patch(_DOWN_SERVICE, return_value=mock_service_instance),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            runner.invoke(down, ["--config", str(config_file)])
            mock_service_instance.down.assert_called_once_with(compose_cfg)

    def test_success_message_printed(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config(name="test-comp")
        mock_service_instance = MagicMock()
        mock_service_instance.down = _make_async(None)

        runner = CliRunner()
        with (
            patch(_DOWN_CONFIG) as mock_cfg_cls,
            patch(_DOWN_SERVICE, return_value=mock_service_instance),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(down, ["--config", str(config_file)])

        assert "stopped" in result.output.lower() or "test-comp" in result.output.lower()


class TestDownFailurePath:
    """compose down failure paths."""

    def test_nothing_running_is_reported_not_claimed_stopped(self, tmp_path: Path) -> None:
        """Down must not print "stopped" when the service found nothing to stop."""
        runner = CliRunner()
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test-comp\n")
        compose_cfg = _make_compose_config(name="test-comp")
        mock_service_instance = MagicMock()
        mock_service_instance.down = _make_async(False)

        with (
            patch(_DOWN_CONFIG) as mock_cfg_cls,
            patch(_DOWN_SERVICE, return_value=mock_service_instance),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(down, ["--config", str(config_file)])

        assert result.exit_code == 0, result.output
        assert "No running composition server found" in result.output
        assert "Composition stopped" not in result.output

    def test_compose_error_exits_1(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        compose_cfg = _make_compose_config()
        err = _make_compose_error("server not running")
        mock_service_instance = MagicMock()
        mock_service_instance.down = AsyncMock(side_effect=err)

        runner = CliRunner()
        with (
            patch(_DOWN_CONFIG) as mock_cfg_cls,
            patch(_DOWN_SERVICE, return_value=mock_service_instance),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = runner.invoke(down, ["--config", str(config_file)])

        assert result.exit_code == 1
        assert "server not running" in result.output

    def test_config_load_exception_exits_1(self, tmp_path: Path) -> None:
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("bad: yaml\n")

        runner = CliRunner()
        with (
            patch(_DOWN_CONFIG) as mock_cfg_cls,
        ):
            mock_cfg_cls.from_yaml.side_effect = RuntimeError("corrupt yaml")
            result = runner.invoke(down, ["--config", str(config_file)])

        assert result.exit_code == 1
        assert "Failed to load config" in result.output

    def test_config_file_not_found_error_exits_1(self, tmp_path: Path) -> None:
        """ComposeConfig.from_yaml raises FileNotFoundError → exits 1."""
        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")

        runner = CliRunner()
        with (
            patch(_DOWN_CONFIG) as mock_cfg_cls,
        ):
            mock_cfg_cls.from_yaml.side_effect = FileNotFoundError("yaml gone")
            result = runner.invoke(down, ["--config", str(config_file)])

        assert result.exit_code == 1
        assert "not found" in result.output.lower()

    def test_missing_config_file_exits_2(self, tmp_path: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(down, ["--config", "totally_absent.yaml"])
        assert result.exit_code == 2


class TestDownCommandMeta:
    """Command registration / --help."""

    def test_down_cmd_name(self) -> None:
        assert down.name == "down"

    def test_help_exits_0(self) -> None:
        runner = CliRunner()
        result = runner.invoke(down, ["--help"])
        assert result.exit_code == 0

    def test_help_mentions_config(self) -> None:
        runner = CliRunner()
        result = runner.invoke(down, ["--help"])
        assert "config" in result.output.lower()


# ---------------------------------------------------------------------------
# hub-unreachable hints (build / up)
# ---------------------------------------------------------------------------


class TestComposeHubUnreachable:
    """A plain ExternalServiceError from resolution prints the hint, not a traceback."""

    def _write_config(self, tmp_path: Path) -> Path:
        cfg = tmp_path / "axiomatize.yaml"
        cfg.write_text("name: test\n")
        return cfg

    def test_build_hub_unreachable_prints_hint(self, tmp_path: Path) -> None:
        from chaoscypher_core.exceptions import ExternalServiceError

        cfg_path = self._write_config(tmp_path)
        mock_service_instance = MagicMock()
        mock_service_instance.build = AsyncMock(
            side_effect=ExternalServiceError("Lexicon", "Connection refused")
        )

        runner = CliRunner()
        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=mock_service_instance),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = _make_compose_config()
            result = runner.invoke(build, ["--config", str(cfg_path)])

        assert result.exit_code == 1
        assert "Cannot reach Lexicon Hub" in result.output
        assert "Traceback" not in result.output

    def test_up_hub_unreachable_prints_hint(self, tmp_path: Path) -> None:
        from chaoscypher_core.exceptions import ExternalServiceError

        cfg_path = self._write_config(tmp_path)
        mock_service_instance = MagicMock()
        mock_service_instance.up = AsyncMock(
            side_effect=ExternalServiceError("Lexicon", "Connection refused")
        )

        runner = CliRunner()
        with (
            patch(_UP_CONFIG) as mock_cfg_cls,
            patch(_UP_SERVICE, return_value=mock_service_instance),
            patch(_UP_AUTH, return_value=None),
            patch(_UP_LEXICON, return_value="https://lexicon.example.com"),
        ):
            mock_cfg_cls.from_yaml.return_value = _make_compose_config()
            result = runner.invoke(up, ["--config", str(cfg_path)])

        assert result.exit_code == 1
        assert "Cannot reach Lexicon Hub" in result.output
        assert "Traceback" not in result.output


# ---------------------------------------------------------------------------
# database failures end with one plain line
# ---------------------------------------------------------------------------


def _real_missing_table_error(tmp_path: Path) -> Exception:
    """A real SQLAlchemy OperationalError: ``no such table: sources`` on an empty file."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import OperationalError

    engine = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT id FROM sources"))
    except OperationalError as exc:
        return exc
    finally:
        engine.dispose()
    raise AssertionError("the query against an empty database should have failed")


def _last_line(output: str) -> str:
    return [line for line in output.splitlines() if line.strip()][-1]


def _run_failed_build(tmp_path: Path, errors: list[str]) -> Any:
    config_file = tmp_path / "axiomatize.yaml"
    config_file.write_text("name: test\n")
    service = MagicMock()
    service.build = _make_async(_make_failure_result(errors=errors))
    with (
        patch(_BUILD_CONFIG) as mock_cfg_cls,
        patch(_BUILD_SERVICE, return_value=service),
        patch(_BUILD_AUTH, return_value=None),
        patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
    ):
        mock_cfg_cls.from_yaml.return_value = _make_compose_config()
        return CliRunner().invoke(build, ["--config", str(config_file)])


class TestDatabaseFailureLastLine:
    """A caller that keeps only the last line of output must learn what failed.

    Tsukumo's nightly build kept the tail of ``compose build``'s output, which was
    SQLAlchemy's ``(Background on this error at: https://sqlalche.me/...)`` link.
    """

    def test_compose_build_failure_ends_with_one_plain_line(self, tmp_path: Path) -> None:
        from chaoscypher_core.services.compose.merger import NamespaceMerger

        merger = NamespaceMerger(output_dir=tmp_path / "out")
        exc = _real_missing_table_error(tmp_path)
        assert "sqlalche.me" in str(exc)  # what used to be printed
        error = merger.package_failure_message("pack-a", exc)

        result = _run_failed_build(tmp_path, [error])

        assert result.exit_code == 1
        last = _last_line(result.output)
        assert last.startswith("Build failed:"), result.output
        assert "pack-a" in last
        assert str(merger.database_file) in last
        assert "importing package" in last
        assert "[SQL:" not in result.output
        assert "sqlalche.me" not in result.output

    def test_non_database_error_message_unchanged(self, tmp_path: Path) -> None:
        from chaoscypher_core.services.compose.merger import NamespaceMerger

        merger = NamespaceMerger(output_dir=tmp_path / "out")
        error = merger.package_failure_message("pack-a", ValueError("manifest is missing"))
        assert error == "Failed to merge pack-a: manifest is missing"

        result = _run_failed_build(tmp_path, [error])

        assert result.exit_code == 1
        assert "  ✗ Failed to merge pack-a: manifest is missing" in result.output.splitlines()
        assert (
            _last_line(result.output) == "Build failed: Failed to merge pack-a: manifest is missing"
        )

    def test_uncaught_database_error_in_any_command_prints_plain_line(
        self, tmp_path: Path, monkeypatch: Any
    ) -> None:
        import sys

        from chaoscypher_cli.__main__ import main

        config_file = tmp_path / "axiomatize.yaml"
        config_file.write_text("name: test\n")
        argv = ["compose", "build", "--config", str(config_file)]
        monkeypatch.setattr(sys, "argv", ["chaoscypher", *argv])
        monkeypatch.setattr("chaoscypher_cli.engine_config.is_setup_completed", lambda: True)
        service = MagicMock()
        service.build = AsyncMock(side_effect=_real_missing_table_error(tmp_path))

        with (
            patch(_BUILD_CONFIG) as mock_cfg_cls,
            patch(_BUILD_SERVICE, return_value=service),
            patch(_BUILD_AUTH, return_value=None),
            patch(_BUILD_LEXICON, return_value="https://lexicon.example.com"),
            patch("chaoscypher_cli.__main__.logger") as logger,
        ):
            mock_cfg_cls.from_yaml.return_value = _make_compose_config()
            result = CliRunner().invoke(main, argv)

        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit)
        last = _last_line(result.output)
        assert last.startswith('Error: the database has no "sources" table'), result.output
        assert "while running chaoscypher compose" in last
        # The line is an error: it goes to stderr, where it is also the last line.
        assert _last_line(result.stderr) == last
        assert "Error:" not in result.stdout
        for stream in (result.output, result.stderr):
            assert "Traceback" not in stream
            assert "[SQL:" not in stream
            assert "sqlalche.me" not in stream
        # The full exception goes to the debug log instead.
        logger.debug.assert_called_once()
        assert logger.debug.call_args.kwargs.get("exc_info") is True


# ===========================================================================
# init command
# ===========================================================================


class TestComposeInit:
    """compose init — writes a starter axiomatize.yaml."""

    def test_writes_template_with_packages(self, tmp_path: Path) -> None:
        from chaoscypher_cli.commands.compose.init import init

        target = tmp_path / "axiomatize.yaml"
        result = CliRunner().invoke(
            init, ["--name", "research", "-c", str(target), "./a.ccx", "acme/eu-ai-act:1.2.0"]
        )

        assert result.exit_code == 0, result.output
        text = target.read_text(encoding="utf-8")
        assert "name: research" in text
        assert "  - ./a.ccx" in text
        assert "  - acme/eu-ai-act:1.2.0" in text
        assert "output_dir: ./output" in text
        # The file must be loadable by the real config model.
        from chaoscypher_core.services.compose import ComposeConfig

        cfg = ComposeConfig.from_yaml(target)
        assert cfg.name == "research"
        assert cfg.packages == ["./a.ccx", "acme/eu-ai-act:1.2.0"]

    def test_without_packages_writes_commented_example(self, tmp_path: Path) -> None:
        from chaoscypher_cli.commands.compose.init import init

        target = tmp_path / "axiomatize.yaml"
        result = CliRunner().invoke(init, ["-c", str(target)])

        assert result.exit_code == 0, result.output
        assert "# - ./research.ccx" in target.read_text(encoding="utf-8")
        assert "edit" in result.output

    def test_refuses_to_overwrite_without_force(self, tmp_path: Path) -> None:
        from chaoscypher_cli.commands.compose.init import init

        target = tmp_path / "axiomatize.yaml"
        target.write_text("name: keep\n", encoding="utf-8")

        result = CliRunner().invoke(init, ["-c", str(target)])
        assert result.exit_code == 1
        # the console wraps a long path, and the words after it, at its width
        assert "already exists" in " ".join(result.output.split())
        assert target.read_text(encoding="utf-8") == "name: keep\n"

        result = CliRunner().invoke(init, ["-c", str(target), "--force", "./x.ccx"])
        assert result.exit_code == 0, result.output
        assert "./x.ccx" in target.read_text(encoding="utf-8")


# ===========================================================================
# mcp command
# ===========================================================================


_MCP_CONFIG = "chaoscypher_cli.commands.compose.mcp.ComposeConfig"
_MCP_SERVICE = "chaoscypher_cli.commands.compose.mcp.ComposeService"


class TestComposeMcp:
    """compose mcp — build if needed, then exec into `chaoscypher mcp`."""

    def test_a_half_built_database_is_built_again(self, tmp_path: Path) -> None:
        from chaoscypher_cli.commands.compose.mcp import mcp

        compose_cfg = _make_compose_config(name="test-comp")
        compose_cfg.resolved_output_dir = tmp_path / "out"
        (tmp_path / "out" / "databases" / "default").mkdir(parents=True)
        service = MagicMock(build=_make_async(_make_success_result()))
        with (
            patch(_MCP_CONFIG) as mock_cfg_cls,
            patch(_MCP_SERVICE, return_value=service),
            patch("chaoscypher_cli.commands.compose.mcp.os.execve"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            result = CliRunner().invoke(mcp, ["-c", str(self._config_file(tmp_path))])
        assert result.exit_code == 0, result.output
        assert service.build.await_args.kwargs == {"clean": False, "only_if_needed": True}

    def _config_file(self, tmp_path: Path) -> Path:
        cfg = tmp_path / "axiomatize.yaml"
        cfg.write_text("name: test-comp\n", encoding="utf-8")
        return cfg

    def test_execs_into_mcp_with_composition_env_when_built(self, tmp_path: Path) -> None:
        from chaoscypher_cli.commands.compose.mcp import mcp

        cfg_file = self._config_file(tmp_path)
        compose_cfg = _make_compose_config(name="test-comp")
        compose_cfg.resolved_output_dir = tmp_path / "out"
        (tmp_path / "out" / "databases" / "default").mkdir(parents=True)
        (tmp_path / "out" / "composition.json").write_text("{}", encoding="utf-8")

        with (
            patch(_MCP_CONFIG) as mock_cfg_cls,
            patch(_MCP_SERVICE) as service_cls,
            patch("chaoscypher_cli.commands.compose.mcp.os.execve") as execve,
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            service_cls._composition_env.return_value = {
                "CHAOSCYPHER_DATA_DIR": str(tmp_path / "out"),
                "CHAOSCYPHER_DATABASE": "default",
            }
            result = CliRunner().invoke(mcp, ["-c", str(cfg_file), "--mode", "write"])

        assert result.exit_code == 0, result.output
        service_cls.return_value.build.assert_not_called()
        execve.assert_called_once()
        _exe, args, env = execve.call_args.args
        assert args[1:4] == ["-m", "chaoscypher_cli", "mcp"]
        assert args[args.index("--database") + 1] == "default"
        assert args[args.index("--mode") + 1] == "write"
        assert env["CHAOSCYPHER_DATA_DIR"] == str(tmp_path / "out")
        assert env["CHAOSCYPHER_DATABASE"] == "default"

    def test_builds_first_when_database_is_missing(self, tmp_path: Path) -> None:
        from chaoscypher_cli.commands.compose.mcp import mcp

        cfg_file = self._config_file(tmp_path)
        compose_cfg = _make_compose_config(name="test-comp")
        compose_cfg.resolved_output_dir = tmp_path / "out"
        service = MagicMock()
        service.build = _make_async(_make_success_result())

        with (
            patch(_MCP_CONFIG) as mock_cfg_cls,
            patch(_MCP_SERVICE) as service_cls,
            patch("chaoscypher_cli.commands.compose.mcp.get_auth_config", return_value=None),
            patch(
                "chaoscypher_cli.commands.compose.mcp.get_lexicon_url", return_value="http://hub"
            ),
            patch("chaoscypher_cli.commands.compose.mcp.os.execve") as execve,
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            service_cls.return_value = service
            service_cls._composition_env.return_value = {"CHAOSCYPHER_DATABASE": "default"}
            result = CliRunner().invoke(mcp, ["-c", str(cfg_file)])

        assert result.exit_code == 0, result.output
        service.build.assert_awaited_once()
        execve.assert_called_once()
        assert "--mode" not in execve.call_args.args[1]

    def test_build_failure_does_not_exec(self, tmp_path: Path) -> None:
        from chaoscypher_cli.commands.compose.mcp import mcp

        cfg_file = self._config_file(tmp_path)
        compose_cfg = _make_compose_config(name="test-comp")
        compose_cfg.resolved_output_dir = tmp_path / "out"
        service = MagicMock()
        service.build = _make_async(_make_failure_result(["package not found"]))

        with (
            patch(_MCP_CONFIG) as mock_cfg_cls,
            patch(_MCP_SERVICE) as service_cls,
            patch("chaoscypher_cli.commands.compose.mcp.get_auth_config", return_value=None),
            patch(
                "chaoscypher_cli.commands.compose.mcp.get_lexicon_url", return_value="http://hub"
            ),
            patch("chaoscypher_cli.commands.compose.mcp.os.execve") as execve,
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            service_cls.return_value = service
            result = CliRunner().invoke(mcp, ["-c", str(cfg_file)])

        assert result.exit_code == 1
        assert "package not found" in result.output
        execve.assert_not_called()

    def test_everything_before_exec_goes_to_stderr(self, tmp_path: Path) -> None:
        from chaoscypher_cli.commands.compose.mcp import mcp

        cfg_file = self._config_file(tmp_path)
        compose_cfg = _make_compose_config(name="test-comp")
        compose_cfg.resolved_output_dir = tmp_path / "out"
        (tmp_path / "out" / "databases" / "default").mkdir(parents=True)
        (tmp_path / "out" / "composition.json").write_text("{}", encoding="utf-8")

        with (
            patch(_MCP_CONFIG) as mock_cfg_cls,
            patch(_MCP_SERVICE) as service_cls,
            patch("chaoscypher_cli.commands.compose.mcp.os.execve"),
        ):
            mock_cfg_cls.from_yaml.return_value = compose_cfg
            service_cls._composition_env.return_value = {}
            result = CliRunner().invoke(mcp, ["-c", str(cfg_file)])

        assert result.exit_code == 0, result.output
        assert result.stdout == ""
        assert "Serving composition" in result.stderr
