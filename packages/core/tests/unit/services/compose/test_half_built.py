# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``up`` and ``run`` never serve a composition whose build did not finish.

A ``.pre-build`` copy beside the database means an upsert build was cut off. A database
without ``composition.json`` is not known to be a build's at all: it is refused, never
replaced, unless the person says so.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from chaoscypher_core.services.compose import service as service_mod
from chaoscypher_core.services.compose.merger import COMPOSITION_MANIFEST_FILENAME
from chaoscypher_core.services.compose.models import (
    ComposeConfig,
    CompositionResult,
    PackageSpec,
    ResolvedPackage,
)
from chaoscypher_core.services.compose.service import ComposeError, ComposeService
from chaoscypher_core.settings import EngineSettings


@pytest.fixture
def config(tmp_path: Path) -> ComposeConfig:
    return ComposeConfig.from_dict(
        {
            "name": "test-system",
            "version": "1.0.0",
            "packages": ["alpha:1.0.0"],
            "settings": {"output_dir": str(tmp_path / "out"), "port": 8081},
        },
        base_path=tmp_path / "axiomatize.yaml",
    )


def _database(config: ComposeConfig, *, manifest: bool, copy_aside: bool = False) -> None:
    out = config.resolved_output_dir
    (out / "databases" / "default").mkdir(parents=True)
    if manifest:
        (out / COMPOSITION_MANIFEST_FILENAME).write_text("{}", encoding="utf-8")
    if copy_aside:
        (out / ".default.pre-build").mkdir()


class _Merger:
    """Records each merge; writes what a finished build leaves."""

    def __init__(self) -> None:
        self.cleans: list[bool] = []
        self.running = 0
        self.most_at_once = 0

    def __call__(self, *, output_dir: Path, **_: Any) -> SimpleNamespace:
        async def merge(_resolved: object, clean: bool = True) -> CompositionResult:
            self.cleans.append(clean)
            self.running += 1
            self.most_at_once = max(self.most_at_once, self.running)
            (output_dir / "databases" / "default").mkdir(parents=True, exist_ok=True)
            await asyncio.sleep(0.05)
            (output_dir / COMPOSITION_MANIFEST_FILENAME).write_text("{}", encoding="utf-8")
            self.running -= 1
            return CompositionResult(success=True, output_dir=output_dir)

        return SimpleNamespace(merge=merge)


@pytest.fixture
def merger(monkeypatch: pytest.MonkeyPatch) -> _Merger:
    fake = _Merger()
    resolver = SimpleNamespace(resolve_all=AsyncMock(return_value=[SimpleNamespace(name="alpha")]))
    monkeypatch.setattr(service_mod, "PackageResolver", lambda **_: resolver)
    monkeypatch.setattr(service_mod, "NamespaceMerger", fake)
    return fake


async def _up(config: ComposeConfig) -> CompositionResult:
    service = ComposeService()
    with patch.object(service, "_start_server", AsyncMock()):
        return await service.up(config)


def _data_folder(config: ComposeConfig) -> dict[Path, bytes]:
    """A normal data folder where the composition would go: a database and an upload."""
    database = config.resolved_output_dir / "databases" / "default"
    files = {database / "app.db": b"mine", database / "uploads" / "notes.txt": b"my notes"}
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return files


@pytest.mark.parametrize("how", ["up", "up --build", "mcp", "build", "build --no-clean"])
async def test_a_database_no_build_made_is_refused_and_kept(
    config: ComposeConfig, merger: _Merger, how: str
) -> None:
    files = _data_folder(config)
    service = ComposeService()
    calls = {
        "up": lambda: service.up(config),
        "up --build": lambda: service.up(config, rebuild=True),
        "mcp": lambda: service.build(config, clean=False, only_if_needed=True),
        "build": lambda: service.build(config),
        "build --no-clean": lambda: service.build(config, clean=False),
    }
    with pytest.raises(ComposeError, match="left alone") as refused:
        await calls[how]()
    assert str(config.resolved_output_dir / "databases" / "default") in refused.value.message
    assert {path: path.read_bytes() for path in files} == files
    assert merger.cleans == []


@pytest.mark.parametrize("fails_at", ["resolve", "merge"])
async def test_a_failed_replace_keeps_the_database(
    config: ComposeConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails_at: str
) -> None:
    """Asked to replace it, a build that fails still costs nothing."""
    files = _data_folder(config)
    bad = tmp_path / "bad.ccx"
    bad.write_bytes(b"not a package")
    package = ResolvedPackage(
        spec=PackageSpec.parse("bad:1.0.0"), name="bad", version="1.0.0", path=bad, archive_path=bad
    )
    resolved = [] if fails_at == "resolve" else [package]
    resolver = SimpleNamespace(resolve_all=AsyncMock(return_value=resolved))
    monkeypatch.setattr(service_mod, "PackageResolver", lambda **_: resolver)
    service = ComposeService(settings=EngineSettings())
    assert not (await service.build(config, replace_unmarked=True)).success
    assert {path: path.read_bytes() for path in files} == files


async def test_replace_builds_over_a_database_no_build_made(
    config: ComposeConfig, merger: _Merger
) -> None:
    _data_folder(config)
    assert (await ComposeService().build(config, replace_unmarked=True)).success
    assert merger.cleans == [True]


async def test_waiting_for_another_build_is_said_and_ends(
    config: ComposeConfig, merger: _Merger, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_mod, "BUILD_LOCK_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(service_mod, "_BUILD_LOCK_POLL_SECONDS", 0.05)
    said: list[str] = []
    async with service_mod._build_lock(config.resolved_output_dir):
        with pytest.raises(ComposeError, match="still running"):
            await ComposeService(say=said.append).build(config)
    assert len(said) == 1 and "Waiting for another build" in said[0]
    assert merger.cleans == []


async def test_up_finishes_a_cut_off_upsert_build_from_its_copy(
    config: ComposeConfig, merger: _Merger
) -> None:
    """The merger restores the copy; a clean build would throw that composition away."""
    _database(config, manifest=True, copy_aside=True)
    assert (await _up(config)).success
    assert merger.cleans == [False]


async def test_up_serves_a_finished_database_without_building(
    config: ComposeConfig, merger: _Merger
) -> None:
    _database(config, manifest=True)
    assert (await _up(config)).success
    assert merger.cleans == []


async def test_two_starts_at_once_build_once(config: ComposeConfig, merger: _Merger) -> None:
    """The second waits for the first build, then serves it; it never deletes it half way."""
    results = await asyncio.gather(_up(config), _up(config))
    assert all(result.success for result in results)
    assert merger.cleans == [True]


async def test_two_builds_never_overlap(config: ComposeConfig, merger: _Merger) -> None:
    await asyncio.gather(ComposeService().build(config), ComposeService().build(config))
    assert (len(merger.cleans), merger.most_at_once) == (2, 1)


async def test_the_server_refuses_a_half_built_database(config: ComposeConfig) -> None:
    _database(config, manifest=False)
    with pytest.raises(ComposeError, match="compose build"):
        await ComposeService()._start_server(config, detach=True)


async def test_run_refuses_a_half_built_database(config: ComposeConfig) -> None:
    _database(config, manifest=False)
    with (
        patch.object(service_mod.asyncio, "create_subprocess_exec", AsyncMock()) as child,
        pytest.raises(ComposeError, match="compose build"),
    ):
        await ComposeService().run(config, ["true"])
    child.assert_not_awaited()
