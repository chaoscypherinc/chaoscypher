# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A pulled package is an installed one: pull, list, remove, load and mount agree on it."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from chaoscypher_cli.commands.lexicon.list import list_packages
from chaoscypher_cli.commands.lexicon.pull import pull
from chaoscypher_cli.commands.lexicon.remove import remove
from chaoscypher_cli.commands.package.load import load
from chaoscypher_cli.utils.packages import find_package_file


@pytest.fixture
def packages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The packages directory of a throwaway data dir; the current folder is another one."""
    monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    directory = tmp_path / "data" / "packages"
    directory.mkdir(parents=True)
    return directory


def _install(packages: Path, *names: str) -> None:
    for name in names:
        (packages / name).write_bytes(b"x")


def _names(packages: Path) -> set[str]:
    return {path.name for path in packages.iterdir()}


def _pull(*args: str) -> Any:
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.get_package_info = AsyncMock(return_value=MagicMock(version="2.1.0"))
    client.download = AsyncMock(return_value=b"archive")
    login = "chaoscypher_cli.commands.lexicon.login"
    with (
        patch(f"{login}.get_auth_config", return_value=MagicMock(token="tok")),
        patch(f"{login}.get_lexicon_url", return_value="https://lexicon.test"),
        patch("chaoscypher_core.services.lexicon.LexiconClient", return_value=client),
        patch("chaoscypher_core.services.package.extract_archive"),
    ):
        return CliRunner().invoke(pull, list(args))


def test_a_pulled_package_is_listed_and_can_be_removed(packages: Path) -> None:
    pulled = _pull("john/medical-ontology")
    assert pulled.exit_code == 0, pulled.output
    assert _names(packages) == {"john-medical-ontology.ccx"}
    assert list(Path().iterdir()) == []

    listed = CliRunner().invoke(list_packages, ["--format", "simple"])
    assert "john-medical-ontology" in listed.output

    removed = CliRunner().invoke(remove, ["john/medical-ontology", "--force"])
    assert removed.exit_code == 0, removed.output
    assert _names(packages) == set()


def test_pull_output_still_saves_elsewhere(packages: Path) -> None:
    assert _pull("john/pkg", "--output", "here").exit_code == 0
    assert Path("here/john-pkg.ccx").is_file()
    assert _names(packages) == set()


def test_extract_unpacks_into_the_current_folder_not_the_packages_directory(
    packages: Path,
) -> None:
    result = _pull("john/pkg", "--extract")
    assert result.exit_code == 0, result.output
    assert "Extracted to john-pkg" in result.output


@pytest.mark.parametrize(
    ("args", "left"),
    [
        (["john/med", "--version", "1.2.0"], {"john-med.ccx", "john-med-2.0.0.ccx"}),
        (["john/med", "--all"], set()),
        # Names exactly as `lexicon list` shows them.
        (["john-med-1.2.0"], {"john-med.ccx", "john-med-2.0.0.ccx"}),
        (["john-med.ccx"], {"john-med-1.2.0.ccx", "john-med-2.0.0.ccx"}),
    ],
)
def test_remove_deletes_only_what_was_named(
    packages: Path, args: list[str], left: set[str]
) -> None:
    others = {"john-med-ontology.ccx", "john-med-ontology-1.2.0.ccx"}  # another package's
    _install(packages, "john-med.ccx", "john-med-1.2.0.ccx", "john-med-2.0.0.ccx", *others)

    result = CliRunner().invoke(remove, [*args, "--force"])

    assert result.exit_code == 0, result.output
    assert _names(packages) == left | others


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["john/med"], "has 2 installed files"),
        (["john/med", "--version", "9.9.9"], "Version not found"),
        (["john/other"], "Package not found"),
        (["john-med.ccx", "--version", "1.2.0"], "--version needs a package name"),
        (["john/med", "--all", "--version", "1.2.0"], "--version needs a package name"),
    ],
)
def test_remove_refuses_what_is_unclear(packages: Path, args: list[str], message: str) -> None:
    _install(packages, "john-med.ccx", "john-med-1.2.0.ccx")

    result = CliRunner().invoke(remove, [*args, "--force"])

    assert result.exit_code == 1
    assert message in result.output
    assert _names(packages) == {"john-med.ccx", "john-med-1.2.0.ccx"}


def test_the_only_installed_version_needs_no_flag(packages: Path) -> None:
    _install(packages, "john-med-1.2.0.ccx")
    assert CliRunner().invoke(remove, ["john/med", "--force"]).exit_code == 0
    assert _names(packages) == set()


def test_a_pulled_file_is_found_by_name_and_a_local_one_wins(packages: Path) -> None:
    _install(packages, "john-pkg.ccx")
    assert find_package_file("john-pkg.ccx") == packages / "john-pkg.ccx"
    assert find_package_file("folder/john-pkg.ccx") is None
    assert find_package_file("john-pkg") is None

    Path("john-pkg.ccx").write_bytes(b"local")
    assert find_package_file("john-pkg.ccx") == Path("john-pkg.ccx")


def test_load_takes_a_pulled_file_by_name(packages: Path) -> None:
    _install(packages, "john-pkg.ccx")
    stats = MagicMock(is_success=True)
    importer = MagicMock(import_from_path=AsyncMock(return_value=stats))
    module = "chaoscypher_cli.commands.package.load"
    with (
        patch(f"{module}.get_context", return_value=MagicMock(database_name="default")),
        patch("chaoscypher_core.services.package.importer.CcxImporter", return_value=importer),
        patch("chaoscypher_core.services.package.importer.ImportOptions"),
        patch(f"{module}._index_imported"),
        patch(f"{module}._display_import_results"),
    ):
        result = CliRunner().invoke(load, ["john-pkg.ccx"])
        missing = CliRunner().invoke(load, ["nope.ccx"])

    assert result.exit_code == 0, result.output
    assert importer.import_from_path.call_args.args[0] == packages / "john-pkg.ccx"
    assert missing.exit_code == 2
    assert "does not exist" in missing.output
