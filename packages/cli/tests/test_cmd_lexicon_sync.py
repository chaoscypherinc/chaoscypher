# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for lexicon hub commands: search, list, pull, push, remove.

Covers all five lexicon CLI commands through Click's CliRunner with all
network/filesystem I/O mocked.  The test matrix is:
  - search: results found / empty results / client error
  - list:   no packages dir / empty dir / table/json/simple formats / --all flag
  - pull:   happy path / file-exists-no-force / not-found error / with extract /
            not-authed warning / hub-unreachable hint
  - push:   ccx file happy path / not-logged-in / non-ccx file / directory rejected /
            invalid-ccx validation failure / cancelled confirmation / client error /
            hub-unreachable hint / private flag / message
  - remove: ccx file / directory package / version-not-found / not-found /
            with --force / confirm-cancelled / user-scoped path / remove --all /
            path-traversal rejection
  - paths:  list and remove resolve the SAME canonical packages dir
            (CHAOSCYPHER_DATA_DIR honored)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import ccx
import pytest
from ccx.signing import generate_ed25519_keypair
from click.testing import CliRunner

from chaoscypher_cli.commands.lexicon.list import list_packages
from chaoscypher_cli.commands.lexicon.pull import pull
from chaoscypher_cli.commands.lexicon.push import push
from chaoscypher_cli.commands.lexicon.remove import remove
from chaoscypher_cli.commands.lexicon.search import format_downloads, search
from chaoscypher_core.services.export.ccx_mapping import source_records
from chaoscypher_core.services.export.file_names import file_named_documents


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _make_pkg(
    name: str = "test-pkg",
    owner: str = "testuser",
    version: str = "1.0.0",
    description: str = "A test package",
    download_count: int = 42,
) -> MagicMock:
    """Return a mock PackageInfo object."""
    pkg = MagicMock()
    pkg.name = name
    pkg.owner_username = owner
    pkg.version = version
    pkg.description = description
    pkg.download_count = download_count
    pkg.full_name = f"{owner}/{name}"
    return pkg


def _make_upload_result(name: str = "testuser/test-pkg", version: str = "1.0.0") -> MagicMock:
    """Return a mock upload result."""
    result = MagicMock()
    result.name = name
    result.version = version
    return result


def _make_lexicon_client_ctx(search_result=None, download_bytes=b"PKG_DATA", upload_result=None):
    """Return a context manager mock for LexiconClient that can be used in `async with`."""
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)

    # search returns (packages, total)
    pkgs = search_result if search_result is not None else []
    client.search = AsyncMock(return_value=(pkgs, len(pkgs)))

    # pull / download helpers
    pkg_info = MagicMock()
    pkg_info.version = "1.0.0"
    client.get_package_info = AsyncMock(return_value=pkg_info)
    client.download = AsyncMock(return_value=download_bytes)

    # push helper
    if upload_result is None:
        upload_result = _make_upload_result()
    client.upload = AsyncMock(return_value=upload_result)

    return client


# ---------------------------------------------------------------------------
# format_downloads unit tests (pure function — no Click)
# ---------------------------------------------------------------------------


def test_format_downloads_below_thousand() -> None:
    assert format_downloads(0) == "0"
    assert format_downloads(999) == "999"


def test_format_downloads_thousands() -> None:
    assert format_downloads(1000) == "1.0k"
    assert format_downloads(15300) == "15.3k"


# ---------------------------------------------------------------------------
# search command
# ---------------------------------------------------------------------------


class TestSearchCommand:
    """Tests for `chaoscypher lexicon search`."""

    def _invoke(
        self,
        args: list[str],
        auth_config: Any = None,
        search_result: list[Any] | None = None,
        lexicon_url: str = "https://lexicon.test",
    ) -> Any:
        runner = CliRunner()
        client_mock = _make_lexicon_client_ctx(search_result=search_result)

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.search.get_auth_config",
                return_value=auth_config,
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.search.get_lexicon_url",
                return_value=lexicon_url,
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.search.get_settings",
            ) as mock_settings,
            patch(
                "chaoscypher_cli.commands.lexicon.search.LexiconClient",
                return_value=client_mock,
            ),
        ):
            mock_settings.return_value.cli.search_default_limit = 20
            return runner.invoke(search, args)

    def test_search_with_results_prints_table(self) -> None:
        pkg = _make_pkg(name="medical-ontology", owner="john", download_count=2500)
        result = self._invoke(["medical ontology"], search_result=[pkg])
        assert result.exit_code == 0, result.output
        assert "medical-ontology" in result.output
        assert "john" in result.output

    def test_search_empty_results_prints_no_packages_message(self) -> None:
        result = self._invoke(["nonexistent"], search_result=[])
        assert result.exit_code == 0, result.output
        assert "No packages found" in result.output

    def test_search_shows_install_hint(self) -> None:
        pkg = _make_pkg(name="my-pkg", owner="alice")
        result = self._invoke(["my-pkg"], search_result=[pkg])
        assert result.exit_code == 0, result.output
        assert "chaoscypher pull" in result.output
        assert "alice/my-pkg" in result.output

    def test_search_with_tag_filter(self) -> None:
        pkg = _make_pkg(name="bio-pkg", owner="bob")
        result = self._invoke(
            ["research", "--tag", "biomedical", "--limit", "5"],
            search_result=[pkg],
        )
        assert result.exit_code == 0, result.output
        assert "bio-pkg" in result.output

    def test_search_with_author_filter_matches(self) -> None:
        pkg = _make_pkg(name="pkg1", owner="alice")
        result = self._invoke(["query", "--author", "alice"], search_result=[pkg])
        assert result.exit_code == 0, result.output
        assert "pkg1" in result.output

    def test_search_with_author_filter_no_match(self) -> None:
        pkg = _make_pkg(name="pkg1", owner="alice")
        result = self._invoke(["query", "--author", "bob"], search_result=[pkg])
        assert result.exit_code == 0, result.output
        assert "No packages found" in result.output

    def test_search_sort_option(self) -> None:
        pkg = _make_pkg(download_count=5000)
        result = self._invoke(["nlp", "--sort", "downloads"], search_result=[pkg])
        assert result.exit_code == 0, result.output

    def test_search_long_description_truncated(self) -> None:
        long_desc = "A" * 100
        pkg = _make_pkg(description=long_desc)
        result = self._invoke(["test"], search_result=[pkg])
        assert result.exit_code == 0, result.output

    def test_search_client_error_exits_1(self) -> None:
        runner = CliRunner()
        from chaoscypher_core.services.lexicon import LexiconClientError

        client_mock = MagicMock()
        client_mock.__aenter__ = AsyncMock(return_value=client_mock)
        client_mock.__aexit__ = AsyncMock(return_value=False)
        client_mock.search = AsyncMock(side_effect=LexiconClientError(500, "Server error"))

        with (
            patch("chaoscypher_cli.commands.lexicon.search.get_auth_config", return_value=None),
            patch(
                "chaoscypher_cli.commands.lexicon.search.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.search.get_settings",
            ) as mock_settings,
            patch(
                "chaoscypher_cli.commands.lexicon.search.LexiconClient",
                return_value=client_mock,
            ),
        ):
            mock_settings.return_value.cli.search_default_limit = 20
            result = runner.invoke(search, ["query"])

        assert result.exit_code == 1
        assert "Search failed" in result.output


# ---------------------------------------------------------------------------
# list command
# ---------------------------------------------------------------------------


class TestListCommand:
    """Tests for `chaoscypher lexicon list`."""

    def test_list_no_packages_dir(self, tmp_path: Path) -> None:
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        # Do NOT create packages_dir so it doesn't exist
        with patch(
            "chaoscypher_cli.commands.lexicon.list.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(list_packages, [])
        assert result.exit_code == 0, result.output
        assert "No packages installed" in result.output
        assert "chaoscypher pull" in result.output

    def test_list_empty_packages_dir(self, tmp_path: Path) -> None:
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()
        with patch(
            "chaoscypher_cli.commands.lexicon.list.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(list_packages, [])
        assert result.exit_code == 0, result.output
        assert "No packages found" in result.output

    def test_list_table_format(self, tmp_path: Path) -> None:
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()
        ccx = packages_dir / "my-pkg.ccx"
        ccx.write_bytes(b"FAKE_PKG_DATA_12345")
        with patch(
            "chaoscypher_cli.commands.lexicon.list.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(list_packages, [])
        assert result.exit_code == 0, result.output
        assert "my-pkg" in result.output
        assert "Total:" in result.output

    def test_list_simple_format(self, tmp_path: Path) -> None:
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()
        ccx = packages_dir / "alpha.ccx"
        ccx.write_bytes(b"DATA")
        with patch(
            "chaoscypher_cli.commands.lexicon.list.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(list_packages, ["--format", "simple"])
        assert result.exit_code == 0, result.output
        assert "alpha" in result.output

    def test_list_json_format(self, tmp_path: Path) -> None:
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()
        ccx = packages_dir / "beta.ccx"
        ccx.write_bytes(b"JSON_DATA")
        with patch(
            "chaoscypher_cli.commands.lexicon.list.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(list_packages, ["--format", "json"])
        assert result.exit_code == 0, result.output
        # Rich may wrap long path lines; verify the key fields appear in output
        output = result.output
        assert '"name": "beta"' in output
        assert '"size": 9' in output

    def test_list_show_all_flag(self, tmp_path: Path) -> None:
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()
        sub = packages_dir / "sub"
        sub.mkdir()
        ccx = sub / "nested.ccx"
        ccx.write_bytes(b"NESTED")
        with patch(
            "chaoscypher_cli.commands.lexicon.list.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(list_packages, ["--all"])
        assert result.exit_code == 0, result.output
        assert "nested" in result.output

    def test_list_large_file_size_kb(self, tmp_path: Path) -> None:
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()
        ccx = packages_dir / "large.ccx"
        ccx.write_bytes(b"X" * 2048)
        with patch(
            "chaoscypher_cli.commands.lexicon.list.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(list_packages, [])
        assert result.exit_code == 0, result.output
        assert "KB" in result.output


# ---------------------------------------------------------------------------
# pull command
# ---------------------------------------------------------------------------


class TestPullCommand:
    """Tests for `chaoscypher lexicon pull`.

    pull.py uses deferred (local) imports inside the function body, so all
    patches must target the SOURCE module, not the pull module namespace.
      - get_auth_config / get_lexicon_url  → chaoscypher_cli.commands.lexicon.login
      - LexiconClient / LexiconClientError → chaoscypher_core.services.lexicon.client
      - extract_archive / format_size      → chaoscypher_core.services.package.archive.*
    """

    def _mock_lexicon_client(self, download_bytes=b"ARCHIVE_BYTES", version="1.0.0"):
        """Build a LexiconClient context-manager mock."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        pkg_info = MagicMock()
        pkg_info.version = version
        client.get_package_info = AsyncMock(return_value=pkg_info)
        client.download = AsyncMock(return_value=download_bytes)
        return client

    def test_pull_happy_path_writes_file(self, tmp_path: Path) -> None:
        runner = CliRunner()
        client_mock = self._mock_lexicon_client(download_bytes=b"REAL_ARCHIVE")

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
            patch(
                "chaoscypher_core.services.package.format_size",
                return_value="12 B",
            ),
        ):
            result = runner.invoke(pull, ["testuser/test-pkg", "--output", str(tmp_path)])

        assert result.exit_code == 0, result.output
        assert "test-pkg" in result.output
        ccx_files = list(tmp_path.glob("*.ccx"))
        assert len(ccx_files) == 1
        assert ccx_files[0].read_bytes() == b"REAL_ARCHIVE"

    def test_pull_no_auth_shows_warning(self, tmp_path: Path) -> None:
        runner = CliRunner()
        client_mock = self._mock_lexicon_client()

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=None,
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
            patch(
                "chaoscypher_core.services.package.format_size",
                return_value="8 B",
            ),
        ):
            result = runner.invoke(pull, ["public-pkg", "--output", str(tmp_path)])

        assert result.exit_code == 0, result.output
        assert "Not logged in" in result.output or "Warning" in result.output

    def test_pull_file_exists_exits_1_without_force(self, tmp_path: Path) -> None:
        runner = CliRunner()
        existing = tmp_path / "testuser-test-pkg.ccx"
        existing.write_bytes(b"OLD")

        client_mock = self._mock_lexicon_client()

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
        ):
            result = runner.invoke(pull, ["testuser/test-pkg", "--output", str(tmp_path)])

        assert result.exit_code == 1
        assert "already exists" in result.output

    def test_pull_force_overwrites_existing_file(self, tmp_path: Path) -> None:
        runner = CliRunner()
        existing = tmp_path / "testuser-test-pkg.ccx"
        existing.write_bytes(b"OLD_DATA")

        client_mock = self._mock_lexicon_client(download_bytes=b"NEW_DATA")

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
            patch(
                "chaoscypher_core.services.package.format_size",
                return_value="8 B",
            ),
        ):
            result = runner.invoke(
                pull, ["testuser/test-pkg", "--output", str(tmp_path), "--force"]
            )

        assert result.exit_code == 0, result.output
        assert existing.read_bytes() == b"NEW_DATA"

    def test_pull_with_version_uses_versioned_filename(self, tmp_path: Path) -> None:
        runner = CliRunner()
        client_mock = self._mock_lexicon_client(download_bytes=b"V2DATA", version="2.0.0")

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
            patch(
                "chaoscypher_core.services.package.format_size",
                return_value="6 B",
            ),
        ):
            result = runner.invoke(
                pull,
                ["testuser/test-pkg", "--version", "2.0.0", "--output", str(tmp_path)],
            )

        assert result.exit_code == 0, result.output
        versioned = tmp_path / "testuser-test-pkg-2.0.0.ccx"
        assert versioned.exists()

    def test_pull_extract_flag_calls_extract_archive(self, tmp_path: Path) -> None:
        runner = CliRunner()
        client_mock = self._mock_lexicon_client(download_bytes=b"ARCHIVE")

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
            patch(
                "chaoscypher_core.services.package.format_size",
                return_value="7 B",
            ),
            patch("chaoscypher_core.services.package.extract_archive") as mock_extract,
        ):
            result = runner.invoke(
                pull,
                ["testuser/test-pkg", "--output", str(tmp_path), "--extract"],
            )

        assert result.exit_code == 0, result.output
        mock_extract.assert_called_once()
        assert "Extracting" in result.output
        # The load hint must name the .ccx archive: the importer cannot read
        # the extracted directory.
        # (Rich hard-wraps the long tmp path, so join lines before matching.)
        flat = result.output.replace("\n", "")
        assert re.search(r"package load \S+\.ccx(\s|$)", flat), result.output

    def test_pull_client_error_exits_1(self, tmp_path: Path) -> None:
        runner = CliRunner()
        from chaoscypher_core.services.lexicon import LexiconClientError

        client_mock = MagicMock()
        client_mock.__aenter__ = AsyncMock(return_value=client_mock)
        client_mock.__aexit__ = AsyncMock(return_value=False)
        client_mock.get_package_info = AsyncMock(
            side_effect=LexiconClientError(404, "Package not found")
        )

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
        ):
            result = runner.invoke(pull, ["missing/pkg", "--output", str(tmp_path)])

        assert result.exit_code == 1
        assert "Download failed" in result.output

    def test_pull_hub_unreachable_prints_hint_not_traceback(self, tmp_path: Path) -> None:
        """A plain ExternalServiceError (hub down) yields a friendly one-line hint."""
        runner = CliRunner()
        from chaoscypher_core.exceptions import ExternalServiceError

        client_mock = MagicMock()
        client_mock.__aenter__ = AsyncMock(return_value=client_mock)
        client_mock.__aexit__ = AsyncMock(return_value=False)
        client_mock.get_package_info = AsyncMock(
            side_effect=ExternalServiceError("Lexicon", "Connection refused")
        )

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
        ):
            result = runner.invoke(pull, ["testuser/test-pkg", "--output", str(tmp_path)])

        assert result.exit_code == 1
        assert "Cannot reach Lexicon Hub" in result.output
        assert "lexicon.test" in result.output
        assert "Traceback" not in result.output
        # The command exited via sys.exit, not an unhandled exception
        assert isinstance(result.exception, SystemExit)

    def test_pull_simple_package_name_no_slash(self, tmp_path: Path) -> None:
        """Package name without '/' sets owner_username to empty string."""
        runner = CliRunner()
        client_mock = self._mock_lexicon_client(download_bytes=b"SIMPLE")

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
            patch(
                "chaoscypher_core.services.package.format_size",
                return_value="6 B",
            ),
        ):
            result = runner.invoke(pull, ["simple-pkg", "--output", str(tmp_path)])

        assert result.exit_code == 0, result.output
        assert (tmp_path / "simple-pkg.ccx").exists()


# ---------------------------------------------------------------------------
# push command
# ---------------------------------------------------------------------------


class TestPushCommand:
    """Tests for `chaoscypher lexicon push`.

    The push contract is now: accept a PRE-BUILT CCX 3.0 ``.ccx`` file,
    validate it via ``ccx.open_package(path).validate()``, read display
    metadata from ``pkg.manifest`` and upload the file bytes. A directory is
    no longer a supported input (build the .ccx with
    ``chaoscypher graph package export`` first).

    push.py uses deferred (local) imports inside the function body, so all
    patches must target the SOURCE module, not the push module namespace.
      - get_auth_config / get_lexicon_url  → chaoscypher_cli.commands.lexicon.login
      - LexiconClient / LexiconClientError → chaoscypher_core.services.lexicon.client
      - format_size                        → chaoscypher_core.services.package (re-export)
    Validation uses real CCX 3.0 packages built with ``ccx.PackageBuilder``.
    """

    def _make_ccx(
        self,
        tmp_path: Path,
        filename: str = "my-pkg.ccx",
        name: str = "my-pkg",
        version: str = "1.0.0",
    ) -> Path:
        """Write a real, valid CCX 3.0 package to ``tmp_path/filename``."""
        builder = ccx.PackageBuilder(
            name=name,
            package_version=version,
            license="CC-BY-4.0",
        )
        builder.add_graph("ccx", "knowledge", {"@graph": []}, role="default")
        path = tmp_path / filename
        path.write_bytes(builder.build())
        return path

    def _make_client_mock(self, upload_result=None):
        upload_result = upload_result or _make_upload_result()
        client_mock = MagicMock()
        client_mock.__aenter__ = AsyncMock(return_value=client_mock)
        client_mock.__aexit__ = AsyncMock(return_value=False)
        client_mock.upload = AsyncMock(return_value=upload_result)
        return client_mock

    def test_push_not_logged_in_exits_1(self, tmp_path: Path) -> None:
        runner = CliRunner()
        package = self._make_ccx(tmp_path)

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=None,
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
        ):
            result = runner.invoke(push, [str(package)])

        assert result.exit_code == 1
        assert "Not logged in" in result.output

    def test_push_ccx_file_happy_path(self, tmp_path: Path) -> None:
        runner = CliRunner()
        package = self._make_ccx(tmp_path, name="my-pkg", version="1.0.0")
        upload_result = _make_upload_result(name="testuser/my-pkg", version="1.0.0")
        client_mock = self._make_client_mock(upload_result)

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
        ):
            result = runner.invoke(push, [str(package), "--force"])

        assert result.exit_code == 0, result.output
        client_mock.upload.assert_called_once()
        # Metadata comes from the package manifest, not the filename.
        assert "my-pkg" in result.output
        assert "1.0.0" in result.output

    def _push_with_file_names(self, tmp_path: Path, *args: str) -> tuple[str, list[str], bytes]:
        """Push a package of 22 untitled documents: the output, their names, the sent bytes."""
        names = [f"scan [{n}].pdf" for n in range(22)]
        builder = ccx.PackageBuilder(name="my-pkg", package_version="1.0.0", license="CC-BY-4.0")
        builder.add_graph("ccx", "knowledge", {"@graph": []}, role="default")
        for n, name in enumerate(names):
            builder.add_source(source_records({"id": f"s{n}", "filename": name}, [], None)[0])
        path = tmp_path / "named.ccx"
        path.write_bytes(builder.build())
        output, sent = self._push(path, *args)
        return output, names, sent

    def _push(self, path: Path, *args: str) -> tuple[str, bytes]:
        """Push ``path`` and say yes: the output and the sent bytes."""
        client = self._make_client_mock()
        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch("chaoscypher_core.services.lexicon.LexiconClient", return_value=client),
        ):
            result = CliRunner().invoke(push, [str(path), *args], input="y\n")
        assert result.exit_code == 0, result.output
        return result.output, client.upload.call_args.kwargs["archive_data"]

    @staticmethod
    def _older_package(tmp_path: Path, *, signed: bool) -> Path:
        """A package as 0.8 wrote it: the file name on an entity of a titled document."""
        builder = ccx.PackageBuilder(name="my-pkg", package_version="1.0.0", license="CC-BY-4.0")
        entity = {"@id": "ccx:node/1", "label": "Moscow", "source_document_name": "layoffs.pdf"}
        builder.add_graph("ccx", "knowledge", {"@graph": [entity]}, role="default")
        builder.add_source({"@id": "ccx:source/1", "@type": "ccx:Source", "title": "Plans"})
        path = tmp_path / "older.ccx"
        if signed:
            builder.sign(generate_ed25519_keypair()[0])
        path.write_bytes(builder.build())
        return path

    @pytest.mark.parametrize("args", [(), ("--no-file-names",)])
    def test_push_always_takes_the_file_names_off_an_older_packages_entities(
        self, tmp_path: Path, args: tuple[str, ...]
    ) -> None:
        path = self._older_package(tmp_path, signed=False)
        output, sent = self._push(path, *args)
        package = ccx.open_package(sent)
        assert not any(
            b"layoffs.pdf" in package.container.read(n) for n in package.container.names()
        )
        assert [record["title"] for record in package.sources()] == ["Plans"]
        assert "removed from its entities: 1" in output
        assert "without a title" not in output

    @staticmethod
    def _older_upload(tmp_path: Path, *, signed: bool) -> Path:
        """A package as 0.8 wrote it: an upload with no entities, so only its title names it."""
        builder = ccx.PackageBuilder(name="my-pkg", package_version="1.0.0", license="CC-BY-4.0")
        builder.add_graph("ccx", "knowledge", {"@graph": []}, role="default")
        record = {"@id": "ccx:source/1", "@type": "ccx:Source", "sourceType": "pdf"}
        builder.add_source({**record, "title": "layoffs.pdf"})
        path = tmp_path / "older.ccx"
        if signed:
            builder.sign(generate_ed25519_keypair()[0])
        path.write_bytes(builder.build())
        return path

    def test_push_leaves_out_a_file_name_no_entity_of_an_older_package_carries(
        self, tmp_path: Path
    ) -> None:
        path = self._older_upload(tmp_path, signed=False)
        output, sent = self._push(path)
        assert sent == path.read_bytes()
        assert "1 document without a title" in output and "layoffs.pdf" in output

        output, sent = self._push(path, "--no-file-names")
        package = ccx.open_package(sent)
        assert not any(
            b"layoffs.pdf" in package.container.read(n) for n in package.container.names()
        )
        assert "File names left out: 1" in output and "layoffs.pdf" not in output

    def test_push_refuses_to_leave_file_names_out_of_a_signed_package(self, tmp_path: Path) -> None:
        path = self._older_upload(tmp_path, signed=True)
        client = self._make_client_mock()
        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch("chaoscypher_core.services.lexicon.LexiconClient", return_value=client),
        ):
            result = CliRunner().invoke(push, [str(path), "--no-file-names", "--force"])
        assert result.exit_code == 1
        assert "signed" in result.output and "export it again" in result.output
        client.upload.assert_not_called()

    def test_push_lists_the_file_names_a_signed_older_package_keeps(self, tmp_path: Path) -> None:
        path = self._older_package(tmp_path, signed=True)
        output, sent = self._push(path)
        assert sent == path.read_bytes()
        assert "layoffs.pdf" in output and "signed" in output and "Export it again" in output
        assert output.index("layoffs.pdf") < output.index("Proceed with upload?")

    @pytest.mark.parametrize("args", [(), ("--force",)])
    def test_push_lists_the_documents_named_by_their_file(
        self, tmp_path: Path, args: tuple[str, ...]
    ) -> None:
        output, names, sent = self._push_with_file_names(tmp_path, *args)
        assert "22 documents" in output and "and 2 more" in output
        assert [name for name in names if name in output] == names[:20]
        if not args:
            assert output.index(names[0]) < output.index("Proceed with upload?")
        assert len(file_named_documents(ccx.open_package(sent))) == 22

    def test_push_leaves_the_file_names_out_when_told(self, tmp_path: Path) -> None:
        output, names, sent = self._push_with_file_names(tmp_path, "--no-file-names")
        assert "File names left out: 22" in output
        assert not any(name in output for name in names)
        assert len(ccx.open_package(sent).sources()) == 22
        assert file_named_documents(ccx.open_package(sent)) == []
        assert not any("title" in record for record in ccx.open_package(sent).sources())

    def test_push_non_ccx_file_exits_1(self, tmp_path: Path) -> None:
        runner = CliRunner()
        txt = tmp_path / "file.txt"
        txt.write_bytes(b"text")

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
        ):
            result = runner.invoke(push, [str(txt)])

        assert result.exit_code == 1
        assert ".ccx" in result.output

    def test_push_directory_rejected_with_export_hint(self, tmp_path: Path) -> None:
        """A directory is no longer pushable: error and point to export."""
        runner = CliRunner()
        pkg_dir = tmp_path / "mypkg"
        pkg_dir.mkdir()

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
        ):
            result = runner.invoke(push, [str(pkg_dir)])

        assert result.exit_code == 1
        assert "directory" in result.output.lower()
        assert "graph package export" in result.output

    def test_push_invalid_ccx_validation_failure_exits_1(self, tmp_path: Path) -> None:
        """A file that is not a valid CCX package fails validation."""
        runner = CliRunner()
        bad = tmp_path / "broken.ccx"
        bad.write_bytes(b"NOT_A_REAL_CCX_ZIP")

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
        ):
            result = runner.invoke(push, [str(bad)])

        assert result.exit_code == 1
        assert (
            "Invalid .ccx package" in result.output or "validation failed" in result.output.lower()
        )

    def test_push_confirmation_cancelled(self, tmp_path: Path) -> None:
        runner = CliRunner()
        package = self._make_ccx(tmp_path)
        client_mock = self._make_client_mock()

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
        ):
            result = runner.invoke(push, [str(package)], input="n\n")

        assert result.exit_code == 0, result.output
        assert "cancelled" in result.output.lower()
        client_mock.upload.assert_not_called()

    def test_push_client_error_exits_1(self, tmp_path: Path) -> None:
        runner = CliRunner()
        package = self._make_ccx(tmp_path)
        from chaoscypher_core.services.lexicon import LexiconClientError

        client_mock = MagicMock()
        client_mock.__aenter__ = AsyncMock(return_value=client_mock)
        client_mock.__aexit__ = AsyncMock(return_value=False)
        client_mock.upload = AsyncMock(
            side_effect=LexiconClientError(401, "Authentication required")
        )

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
        ):
            result = runner.invoke(push, [str(package), "--force"])

        assert result.exit_code == 1
        assert "Upload failed" in result.output

    def test_push_hub_unreachable_prints_hint_not_traceback(self, tmp_path: Path) -> None:
        """A plain ExternalServiceError (hub down) yields a friendly one-line hint."""
        runner = CliRunner()
        package = self._make_ccx(tmp_path)
        from chaoscypher_core.exceptions import ExternalServiceError

        client_mock = MagicMock()
        client_mock.__aenter__ = AsyncMock(return_value=client_mock)
        client_mock.__aexit__ = AsyncMock(return_value=False)
        client_mock.upload = AsyncMock(
            side_effect=ExternalServiceError("Lexicon", "Connection refused")
        )

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
        ):
            result = runner.invoke(push, [str(package), "--force"])

        assert result.exit_code == 1
        assert "Cannot reach Lexicon Hub" in result.output
        assert "lexicon.test" in result.output
        assert "Traceback" not in result.output
        # The command exited via sys.exit, not an unhandled exception
        assert isinstance(result.exception, SystemExit)

    def test_push_private_flag(self, tmp_path: Path) -> None:
        runner = CliRunner()
        package = self._make_ccx(tmp_path)
        client_mock = self._make_client_mock()

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
        ):
            result = runner.invoke(push, [str(package), "--private", "--force"])

        assert result.exit_code == 0, result.output
        assert "Private" in result.output

    def test_push_with_message(self, tmp_path: Path) -> None:
        runner = CliRunner()
        package = self._make_ccx(tmp_path)
        client_mock = self._make_client_mock()

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
        ):
            result = runner.invoke(push, [str(package), "--message", "Initial release", "--force"])

        assert result.exit_code == 0, result.output
        assert "Initial release" in result.output


# ---------------------------------------------------------------------------
# remove command
# ---------------------------------------------------------------------------


class TestRemoveCommand:
    """Tests for `chaoscypher lexicon remove`."""

    def test_remove_package_not_found_exits_1(self, tmp_path: Path) -> None:
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()

        with patch(
            "chaoscypher_cli.commands.lexicon.remove.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(remove, ["nonexistent-pkg"])

        assert result.exit_code == 1
        assert "not found" in result.output.lower()

    def test_remove_ccx_file_with_force(self, tmp_path: Path) -> None:
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()
        ccx = packages_dir / "mypkg.ccx"
        ccx.write_bytes(b"DATA")

        with patch(
            "chaoscypher_cli.commands.lexicon.remove.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(remove, ["mypkg.ccx", "--force"])

        assert result.exit_code == 0, result.output
        assert not ccx.exists()
        assert "removed" in result.output.lower()

    def test_remove_confirmation_cancelled(self, tmp_path: Path) -> None:
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()
        ccx = packages_dir / "mypkg.ccx"
        ccx.write_bytes(b"DATA")

        with patch(
            "chaoscypher_cli.commands.lexicon.remove.get_packages_dir",
            return_value=packages_dir,
        ):
            # Input "n" to cancel the Confirm prompt
            result = runner.invoke(remove, ["mypkg.ccx"], input="n\n")

        assert result.exit_code == 0, result.output
        assert ccx.exists()  # file was NOT removed
        assert "Cancelled" in result.output

    @pytest.mark.parametrize(
        "bad_name",
        [
            "..",
            "../x",
            "..\\..\\x",
            "/abs/path",
            "C:/evil",
            "C:\\evil",
            "alice/../escape",
            "alice/./pkg",
            "pkg/",
            "sub\\pkg",
        ],
    )
    def test_remove_rejects_path_traversal_names(self, bad_name: str, tmp_path: Path) -> None:
        """Names that could resolve outside the packages dir are rejected up front."""
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        packages_dir.mkdir()

        with patch(
            "chaoscypher_cli.commands.lexicon.remove.get_packages_dir",
            return_value=packages_dir,
        ) as mock_dir:
            result = runner.invoke(remove, [bad_name, "--force"])

        assert result.exit_code == 1
        assert "Invalid package name" in result.output
        # Validation happens before ANY filesystem operation
        mock_dir.assert_not_called()

    def test_remove_traversal_cannot_delete_outside_packages_dir(self, tmp_path: Path) -> None:
        """A relative-traversal name must never reach (or delete) a sibling directory."""
        runner = CliRunner()
        packages_dir = tmp_path / "data" / "packages"
        packages_dir.mkdir(parents=True)
        victim = tmp_path / "victim"
        victim.mkdir()
        (victim / "file.txt").write_text("precious")

        with patch(
            "chaoscypher_cli.commands.lexicon.remove.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(remove, ["../../victim", "--force"])

        assert result.exit_code == 1
        assert "Invalid package name" in result.output
        assert victim.exists()
        assert (victim / "file.txt").read_text() == "precious"

    def test_remove_rejects_traversal_version(self, tmp_path: Path) -> None:
        """--version '..' would resolve to the packages dir itself — rejected."""
        runner = CliRunner()
        packages_dir = tmp_path / "packages"
        pkg_dir = packages_dir / "my-package"
        pkg_dir.mkdir(parents=True)

        with patch(
            "chaoscypher_cli.commands.lexicon.remove.get_packages_dir",
            return_value=packages_dir,
        ):
            result = runner.invoke(remove, ["my-package", "--version", "..", "--force"])

        assert result.exit_code == 1
        assert "Invalid version" in result.output
        assert packages_dir.exists()
        assert pkg_dir.exists()


# ---------------------------------------------------------------------------
# packages-dir resolution (list and remove must agree)
# ---------------------------------------------------------------------------


class TestPackagesDirResolution:
    """`lexicon list` and `lexicon remove` must scan the SAME packages dir."""

    def test_list_and_remove_share_canonical_packages_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import chaoscypher_cli.commands.lexicon.list as list_module
        import chaoscypher_cli.commands.lexicon.remove as remove_module

        monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(tmp_path / "data"))

        # Both commands use the one canonical resolver from utils.paths ...
        assert list_module.get_packages_dir is remove_module.get_packages_dir
        # ... and that resolver honors CHAOSCYPHER_DATA_DIR identically for both.
        resolved = list_module.get_packages_dir()
        assert resolved == remove_module.get_packages_dir()
        assert resolved == tmp_path / "data" / "packages"


# ---------------------------------------------------------------------------
# hub-unreachable hints (search) + resolved-owner download (pull)
# ---------------------------------------------------------------------------


class TestSearchHubUnreachable:
    """search must print the operator hint on a plain ExternalServiceError."""

    def test_search_hub_unreachable_prints_hint_not_traceback(self) -> None:
        runner = CliRunner()
        from chaoscypher_core.exceptions import ExternalServiceError

        client_mock = MagicMock()
        client_mock.__aenter__ = AsyncMock(return_value=client_mock)
        client_mock.__aexit__ = AsyncMock(return_value=False)
        client_mock.search = AsyncMock(
            side_effect=ExternalServiceError("Lexicon", "Connection refused")
        )

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.search.get_auth_config",
                return_value=None,
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.search.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.search.get_settings",
            ) as mock_settings,
            patch(
                "chaoscypher_cli.commands.lexicon.search.LexiconClient",
                return_value=client_mock,
            ),
        ):
            mock_settings.return_value.cli.search_default_limit = 20
            result = runner.invoke(search, ["anything"])

        assert result.exit_code == 1
        assert "Cannot reach Lexicon Hub" in result.output
        assert "lexicon.test" in result.output
        assert "Traceback" not in result.output


class TestPullResolvedOwner:
    """pull with a bare package name must download with the RESOLVED owner."""

    def test_pull_bare_name_downloads_with_resolved_owner(self, tmp_path: Path) -> None:
        runner = CliRunner()

        client_mock = MagicMock()
        client_mock.__aenter__ = AsyncMock(return_value=client_mock)
        client_mock.__aexit__ = AsyncMock(return_value=False)
        pkg_info = MagicMock()
        pkg_info.version = "1.0.0"
        pkg_info.owner_username = "john"
        client_mock.get_package_info = AsyncMock(return_value=pkg_info)
        client_mock.download = AsyncMock(return_value=b"PKG_DATA")

        with (
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_auth_config",
                return_value=MagicMock(token="tok"),
            ),
            patch(
                "chaoscypher_cli.commands.lexicon.login.get_lexicon_url",
                return_value="https://lexicon.test",
            ),
            patch(
                "chaoscypher_core.services.lexicon.LexiconClient",
                return_value=client_mock,
            ),
        ):
            result = runner.invoke(pull, ["test-pkg", "--output", str(tmp_path)])

        assert result.exit_code == 0, result.output
        # get_package_info is called with the raw (empty) owner; download must
        # use the owner the info lookup resolved — not the empty string, which
        # produced a malformed …/packages//test-pkg/… URL.
        client_mock.get_package_info.assert_awaited_once_with("", "test-pkg", None)
        client_mock.download.assert_awaited_once_with("john", "test-pkg", "latest")
