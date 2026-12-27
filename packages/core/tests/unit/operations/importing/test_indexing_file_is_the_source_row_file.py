# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The file an indexing task reads comes from the source row, inside an upload folder.

A queue payload is caller-reachable, so a ``filepath`` in it must never choose what the
worker opens: ``/data/secrets/*`` became readable through the chunks of a source.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from chaoscypher_core.exceptions import NotFoundError
from chaoscypher_core.operations.importing import indexing_handler
from chaoscypher_core.settings import EngineSettings, PathSettings
from chaoscypher_core.utils.safe_paths import PathOutsideSandboxError


@pytest.fixture
def engine_settings(tmp_path: Path) -> EngineSettings:
    return EngineSettings(current_database="default", paths=PathSettings(data_dir=str(tmp_path)))


@pytest.fixture
def run_indexing(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    run = AsyncMock(return_value={"task_id": "t"})
    monkeypatch.setattr(indexing_handler, "_run_indexing", run)
    monkeypatch.setattr(
        "chaoscypher_core.operations.pause_guard.check_paused",
        lambda **_kw: MagicMock(paused=False),
    )

    class _NoHeartbeat:
        async def __aenter__(self) -> None: ...

        async def __aexit__(self, *_exc: object) -> None: ...

    monkeypatch.setattr(indexing_handler, "source_heartbeat", lambda **_kw: _NoHeartbeat())
    settings = MagicMock(current_database="default")
    monkeypatch.setattr("chaoscypher_core.app_config.get_settings", lambda: settings)
    return run


def _staged(tmp_path: Path, database: str = "default") -> Path:
    staged = tmp_path / "databases" / database / "sources" / "s-1" / "doc.txt"
    staged.parent.mkdir(parents=True)
    staged.write_text("staged")
    return staged


def _adapter(row: dict | None) -> MagicMock:
    adapter = MagicMock()
    adapter.get_source.return_value = row
    return adapter


async def _index(adapter: MagicMock, engine_settings: EngineSettings, payload_path: str) -> None:
    await indexing_handler.handle_index_document(
        data={"file_id": "s-1", "file_info": {"filepath": payload_path, "filename": "doc.txt"}},
        source_repository=adapter,
        chunking_service=MagicMock(),
        engine_settings=engine_settings,
    )


@pytest.mark.asyncio
async def test_the_payload_path_is_ignored(
    tmp_path: Path, engine_settings: EngineSettings, run_indexing: AsyncMock
) -> None:
    secret = tmp_path / "secrets" / "key"
    secret.parent.mkdir()
    secret.write_text("secret")
    staged = _staged(tmp_path)

    await _index(_adapter({"id": "s-1", "filepath": str(staged)}), engine_settings, str(secret))

    assert run_indexing.await_args is not None
    assert run_indexing.await_args.kwargs["filepath"] == str(staged)


@pytest.mark.asyncio
async def test_a_file_agents_put_in_the_mcp_folder_is_read(
    tmp_path: Path, engine_settings: EngineSettings, run_indexing: AsyncMock
) -> None:
    note = tmp_path / "mcp" / "note.md"
    note.parent.mkdir()
    note.write_text("note")

    await _index(_adapter({"id": "s-1", "filepath": str(note)}), engine_settings, "")

    assert run_indexing.await_args is not None
    assert run_indexing.await_args.kwargs["filepath"] == str(note)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["outside", "dotdot", "symlink", "other-database"])
async def test_a_row_path_outside_the_upload_folders_fails_the_source(
    tmp_path: Path, engine_settings: EngineSettings, run_indexing: AsyncMock, kind: str
) -> None:
    secret = tmp_path / "secrets" / "key"
    secret.parent.mkdir()
    secret.write_text("secret")
    staged = _staged(tmp_path)
    link = staged.parent / "link.txt"
    link.symlink_to(secret)
    path = {
        "outside": str(secret),
        "dotdot": f"{staged.parent}/../../../../secrets/key",
        "symlink": str(link),
        "other-database": str(_staged(tmp_path, "other")),
    }[kind]
    adapter = _adapter({"id": "s-1", "filepath": path})

    with pytest.raises(PathOutsideSandboxError):
        await _index(adapter, engine_settings, str(staged))

    run_indexing.assert_not_awaited()
    adapter.fail_indexing.assert_called_once()


@pytest.mark.asyncio
async def test_a_missing_file_is_reported_as_missing(
    tmp_path: Path, engine_settings: EngineSettings, run_indexing: AsyncMock
) -> None:
    gone = tmp_path / "databases" / "default" / "sources" / "s-1" / "gone.txt"
    adapter = _adapter({"id": "s-1", "filepath": str(gone)})

    with pytest.raises(NotFoundError, match="gone.txt"):
        await _index(adapter, engine_settings, "")

    adapter.fail_indexing.assert_called_once()
    run_indexing.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_source_row_means_no_file(
    tmp_path: Path, engine_settings: EngineSettings, run_indexing: AsyncMock
) -> None:
    with pytest.raises(NotFoundError):
        await _index(_adapter(None), engine_settings, str(_staged(tmp_path)))
    run_indexing.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_row_read_is_not_answered_from_the_payload(
    tmp_path: Path, engine_settings: EngineSettings, run_indexing: AsyncMock
) -> None:
    adapter = MagicMock()
    adapter.get_source.side_effect = OperationalError("select", {}, Exception("locked"))
    with pytest.raises(OperationalError):
        await _index(adapter, engine_settings, str(_staged(tmp_path)))
    run_indexing.assert_not_awaited()


def test_the_vision_finalizer_refuses_a_path_outside_the_upload_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine_settings: EngineSettings
) -> None:
    from chaoscypher_core.operations.importing import vision_finalizer

    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    monkeypatch.setattr(
        "chaoscypher_core.app_config.engine_factory.build_engine_settings",
        lambda _settings: engine_settings,
    )
    with pytest.raises(PathOutsideSandboxError):
        vision_finalizer._reload_documents(
            _adapter({"id": "s-1", "filepath": str(secret)}), "s-1", "default", MagicMock()
        )
