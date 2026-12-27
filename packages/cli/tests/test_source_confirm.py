# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""cc source confirm <id> reads the proposal, persists choices, runs extraction."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from click.testing import CliRunner

from chaoscypher_cli.commands.source.confirm import confirm_cmd


def _awaiting_source() -> dict[str, Any]:
    return {
        "id": "if_awaitsrc1234"[:15],
        "filename": "doc.pdf",
        "status": "awaiting_confirmation",
        "forced_domain": None,
        "extraction_depth": "full",
        "detection_proposal": {
            "ranking": [{"domain": "technical", "score": 4.2}, {"domain": "news", "score": 1.0}],
            "confidence": 4.2,
            "detected_domain": "technical",
            "low_confidence": False,
        },
    }


def _make_service() -> MagicMock:
    svc = MagicMock()
    svc.__enter__ = lambda s: s
    svc.__exit__ = MagicMock(return_value=False)
    svc.has_llm = True
    svc.get_file_status.return_value = _awaiting_source()
    svc.ctx.database_name = "default"
    svc.ctx.storage_adapter.get_file.return_value = _awaiting_source()
    svc.extract_entities.return_value = (
        {"stats": {"entities_count": 4, "relationships_count": 2, "detected_domain": "technical"}},
        {"total_calls": 1, "estimated_cost_usd": 0.0},
    )
    return svc


def _assert_confirm_write(svc: MagicMock, packs: list[str]) -> None:
    """One update carries the packs, the INDEXED flip and a datetime confirmation stamp."""
    writes = [
        c
        for c in svc.ctx.storage_adapter.update_file.call_args_list
        if "status" in c.kwargs.get("updates", {})
    ]
    assert len(writes) == 1
    args, kwargs = writes[0]
    assert args == ("if_awaitsrc1234"[:15],)
    assert kwargs["database_name"] == "default"
    updates = kwargs["updates"]
    assert updates["forced_packs"] == packs
    assert updates["status"] == "indexed"
    assert isinstance(updates["extraction_confirmed_at"], datetime)


def test_confirm_accepts_recommended_domain_and_extracts() -> None:
    runner = CliRunner()
    svc = _make_service()

    with patch("chaoscypher_cli.context.get_context", return_value=MagicMock()):
        with patch("chaoscypher_cli.sources.CLISourceProcessingService", return_value=svc):
            # --yes accepts ranking[0] non-interactively.
            result = runner.invoke(confirm_cmd, ["if_awaitsrc1234"[:15], "--yes", "--quiet"])

    assert result.exit_code == 0, result.output
    # Persisted the recommended domain + flipped status back to indexed.
    _assert_confirm_write(svc, ["technical"])
    svc.extract_entities.assert_called_once()


def test_confirm_override_domain() -> None:
    runner = CliRunner()
    svc = _make_service()

    with patch("chaoscypher_cli.context.get_context", return_value=MagicMock()):
        with patch("chaoscypher_cli.sources.CLISourceProcessingService", return_value=svc):
            result = runner.invoke(
                confirm_cmd, ["if_awaitsrc1234"[:15], "--domain", "legal", "--yes", "--quiet"]
            )

    assert result.exit_code == 0, result.output
    _assert_confirm_write(svc, ["legal"])


def test_confirm_rejects_non_awaiting_source() -> None:
    runner = CliRunner()
    svc = _make_service()
    src = _awaiting_source()
    src["status"] = "committed"
    svc.get_file_status.return_value = src

    with patch("chaoscypher_cli.context.get_context", return_value=MagicMock()):
        with patch("chaoscypher_cli.sources.CLISourceProcessingService", return_value=svc):
            result = runner.invoke(confirm_cmd, ["if_awaitsrc1234"[:15], "--yes"])

    assert result.exit_code == 1
    assert "awaiting_confirmation" in result.output
    svc.extract_entities.assert_not_called()


def test_confirm_all_processes_every_awaiting_source() -> None:
    runner = CliRunner()
    svc = _make_service()
    svc.ctx.storage_adapter.list_files.return_value = [
        _awaiting_source(),
        {**_awaiting_source(), "id": "if_awaitsrc5678"[:15]},
    ]

    with patch("chaoscypher_cli.context.get_context", return_value=MagicMock()):
        with patch("chaoscypher_cli.sources.CLISourceProcessingService", return_value=svc):
            result = runner.invoke(confirm_cmd, ["--all", "--yes", "--quiet"])

    assert result.exit_code == 0, result.output
    assert svc.extract_entities.call_count == 2


def test_confirm_without_llm_keeps_source_parked() -> None:
    """No LLM configured → abort BEFORE mutating state, so the source stays parked.

    Regression: the has_llm guard ran AFTER flipping status to indexed +
    writing extraction_confirmed_at, stranding the source out of the
    confirmation queue with no extraction performed.
    """
    runner = CliRunner()
    svc = _make_service()
    svc.has_llm = False

    with patch("chaoscypher_cli.context.get_context", return_value=MagicMock()):
        with patch("chaoscypher_cli.sources.CLISourceProcessingService", return_value=svc):
            result = runner.invoke(confirm_cmd, ["if_awaitsrc1234"[:15], "--yes", "--quiet"])

    assert result.exit_code == 1
    # The source must NOT have been mutated out of awaiting_confirmation.
    svc.ctx.storage_adapter.update_file.assert_not_called()
    svc.extract_entities.assert_not_called()


def test_confirm_cmd_registered() -> None:
    from chaoscypher_cli.commands.source import LAZY_SUBCOMMANDS

    assert "confirm" in LAZY_SUBCOMMANDS
    assert LAZY_SUBCOMMANDS["confirm"][0] == ("chaoscypher_cli.commands.source.confirm:confirm_cmd")


def test_confirm_on_a_real_sqlite_adapter_stamps_and_extracts(tmp_path: Path) -> None:
    """The confirm write must pass the real adapter's column type guard.

    Regression: the stamp was written as an ISO string in a second
    ``update_file``; ``SourceRow.extraction_confirmed_at`` is a DateTime, so
    the guard raised, the command exited 1 before extracting, and the first
    write had already moved the source out of the confirmation queue. The
    MagicMock adapter above cannot see that, so this drives SQLite.
    """
    from sqlmodel import SQLModel

    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
    from chaoscypher_core.adapters.sqlite.engine import get_engine

    db = tmp_path / "test.db"
    SQLModel.metadata.create_all(get_engine(str(db)), checkfirst=True)
    adapter = SqliteAdapter(str(db), database_name="default")
    adapter.connect()
    source_id = "if_awaitsrc1234"[:15]
    adapter.create_source(
        {
            "id": source_id,
            "database_name": "default",
            "filename": "doc.pdf",
            "filepath": str(tmp_path / "doc.pdf"),
            "file_type": "pdf",
            "file_size": 100,
            "content_hash": "h",
            "status": "awaiting_confirmation",
            "confirmation_required": True,
            "detection_proposal": _awaiting_source()["detection_proposal"],
        }
    )
    svc = _make_service()
    svc.get_file_status.side_effect = lambda sid: adapter.get_file(sid, "default")
    svc.ctx.storage_adapter = adapter

    runner = CliRunner()
    with patch("chaoscypher_cli.context.get_context", return_value=MagicMock()):
        with patch("chaoscypher_cli.sources.CLISourceProcessingService", return_value=svc):
            result = runner.invoke(confirm_cmd, [source_id, "--yes", "--quiet"])

    assert result.exit_code == 0, result.output
    svc.extract_entities.assert_called_once()
    row = adapter.get_file(source_id, "default")
    assert row is not None
    assert row["status"] == "indexed"
    # The recommendation came from the stored proposal, not the generic fallback.
    assert row["forced_packs"] == ["technical"]
    # The adapter's dict serialises the DateTime column; it must be set.
    assert datetime.fromisoformat(row["extraction_confirmed_at"])


def _adapter_with_old_parked_source(tmp_path: Path) -> tuple[Any, str]:
    """A real adapter holding one parked source older than 100 newer committed ones."""
    from datetime import UTC, timedelta

    from sqlmodel import SQLModel

    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
    from chaoscypher_core.adapters.sqlite.engine import get_engine

    db = tmp_path / "test.db"
    SQLModel.metadata.create_all(get_engine(str(db)), checkfirst=True)
    adapter = SqliteAdapter(str(db), database_name="default")
    adapter.connect()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    parked_id = "if_oldparked001"
    for i in range(101):
        adapter.create_source(
            {
                "id": parked_id if i == 0 else f"if_committed{i:03d}",
                "database_name": "default",
                "filename": f"doc{i}.pdf",
                "filepath": str(tmp_path / f"doc{i}.pdf"),
                "file_type": "pdf",
                "file_size": 100,
                "content_hash": f"h{i}",
                "status": "awaiting_confirmation" if i == 0 else "committed",
                "confirmation_required": i == 0,
                "detection_proposal": _awaiting_source()["detection_proposal"],
                "created_at": start + timedelta(minutes=i),
            }
        )
    return adapter, parked_id


def test_confirm_all_reaches_a_parked_source_older_than_the_newest_100(tmp_path: Path) -> None:
    """``--all`` filters by status in SQL.

    A Python filter over ``list_files``' default 100 newest rows printed "No sources
    awaiting confirmation." here and exited 0.
    """
    adapter, parked_id = _adapter_with_old_parked_source(tmp_path)
    svc = _make_service()
    svc.get_file_status.side_effect = lambda sid: adapter.get_file(sid, "default")
    svc.ctx.storage_adapter = adapter

    with patch("chaoscypher_cli.context.get_context", return_value=MagicMock()):
        with patch("chaoscypher_cli.sources.CLISourceProcessingService", return_value=svc):
            result = CliRunner().invoke(confirm_cmd, ["--all", "--yes", "--quiet"])

    assert result.exit_code == 0, result.output
    assert "1 source awaiting confirmation" in result.output
    svc.extract_entities.assert_called_once()
    row = adapter.get_file(parked_id, "default")
    assert row is not None
    assert row["status"] == "indexed"


def test_resume_picker_lists_a_pending_source_older_than_the_newest_100(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from chaoscypher_cli.commands.source.add import _get_pending_files

    adapter, parked_id = _adapter_with_old_parked_source(tmp_path)
    ctx = SimpleNamespace(storage_adapter=adapter, database_name="default")

    assert [f["id"] for f in _get_pending_files(ctx)] == [parked_id]  # type: ignore[arg-type]
