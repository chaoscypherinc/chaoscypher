# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A command asked for JSON writes the JSON on stdout and nothing else, so ``| jq`` works.

What it has to say to a person (what it searches, that nothing was found, an error, a log line)
goes to stderr.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import subprocess
import sys
from typing import TYPE_CHECKING, Any

import click
import pytest
from click.testing import CliRunner, Result

from chaoscypher_cli.__main__ import main
from chaoscypher_cli.context import get_context, reset_context
from chaoscypher_cli.lazy import LazyGroup
from chaoscypher_cli.log_setup import configure_cli_logging
from chaoscypher_core.adapters.sqlite.models import SourceEntity
from chaoscypher_core.testing.structlog_fixtures import forget_cached_loggers


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


# Rich reads "[bold]" as a style, and wraps a line at 80 columns in a pipe.
LABEL = "Zoë [bold]fährt[/red] " + "nach Łódź " * 20
SETTINGS = """
llm:
  chat_provider: ollama
  ollama_instances:
    - {id: closed, name: closed, base_url: "http://127.0.0.1:9"}
search:
  enable_vector_search: false
"""

COMMANDS = {
    "config show": "--format json",
    "db info": "default --json",
    "db list": "--json",
    "db migrate status": "--json",
    "graph link get": "{link} --format json",
    "graph link list": "--format json",
    "graph node get": "{node} --format json",
    "graph node list": "--format json",
    "graph template get": "{template} --format json",
    "graph template list": "--format json",
    "graph workflow get": "{workflow} --format json",
    "graph workflow list": "--format json",
    "lexicon list": "--format json",
    "source add": "{document} --index-only --json",
    "source list": "--format json",
    "source quality analyze": "--min-entities 0 --json",
    "source quality report": "--format json",
    "source quality score": "{source} --json",
    "source search": "Łódź --format json",
    "source site list": "--format json",
}
"""Every command that can answer in JSON, and how it is asked to."""


def _offers_json(command: click.Command) -> bool:
    return any(
        "--json" in option.opts or "json" in getattr(option.type, "choices", ())
        for option in command.params
    )


def _commands(group: click.Group, *path: str) -> Iterator[tuple[str, click.Command]]:
    """Every command under ``group`` by its full name, the real one and not its help stub."""
    found = dict(group.commands)
    if isinstance(group, LazyGroup):
        for name, (where, _help) in group._lazy_subcommands.items():
            module, attribute = where.split(":")
            found[name] = getattr(importlib.import_module(module), attribute)
    for name, command in found.items():
        if isinstance(command, click.Group):
            yield from _commands(command, *path, name)
        else:
            yield " ".join([*path, name]), command


def test_every_command_that_offers_json_is_run_below() -> None:
    assert {name for name, command in _commands(main) if _offers_json(command)} == set(COMMANDS)


@pytest.fixture
def data_dir(isolated_settings: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A data directory with settings and no database yet; logging as the CLI sets it up."""
    (isolated_settings / "settings.yaml").write_text(SETTINGS, encoding="utf-8")
    monkeypatch.setattr(logging, "_chaoscypher_logging_configured", False, raising=False)
    forget_cached_loggers()
    configure_cli_logging()
    reset_context()
    yield isolated_settings
    reset_context()


def _run(monkeypatch: pytest.MonkeyPatch, *args: str) -> Result:
    monkeypatch.setattr(sys, "argv", ["chaoscypher", *args])  # LazyGroup looks here
    return CliRunner().invoke(main, list(args))


def _filled(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """One of everything in the database; the ids the commands take."""
    document = data_dir / "first.txt"
    document.write_text(LABEL, encoding="utf-8")
    added = _run(monkeypatch, "source", "add", str(document), "--index-only", "-q")
    assert added.exit_code == 0, added.output
    another = data_dir / "second.txt"
    another.write_text(LABEL * 2, encoding="utf-8")
    package = data_dir / "packages" / "one.ccx"
    package.parent.mkdir(exist_ok=True)
    package.write_bytes(b"")

    adapter = get_context().storage_adapter
    [source] = adapter.list_files("default")
    adapter.session.add(
        SourceEntity(
            id="ent_1",
            source_id=source["id"],
            database_name="default",
            ordinal=0,
            name=LABEL,
            type="Person",
        )
    )
    adapter.session.commit()
    adapter.create_site(
        site_id="site_1",
        database_name="default",
        url="https://example.com",
        title=LABEL,
        status="complete",
        options=None,
    )
    adapter.create_workflow({"id": "wf_1", "database_name": "default", "name": LABEL})
    templates = json.loads(_run(monkeypatch, "graph", "template", "list", "-f", "json").stdout)
    template, link_type = (
        next(t["id"] for t in templates if t["template_type"] == kind) for kind in ("node", "edge")
    )
    for _ in range(2):
        made = _run(monkeypatch, "graph", "node", "create", "-t", template, "-l", LABEL)
        assert made.exit_code == 0, made.output
    nodes = _run(monkeypatch, "graph", "node", "list", "-f", "json").stdout
    first, second = (node["id"] for node in json.loads(nodes)["data"])
    linked = _run(monkeypatch, "graph", "link", "create", first, second, "-t", link_type)
    assert linked.exit_code == 0, linked.output
    links = _run(monkeypatch, "graph", "link", "list", "-f", "json").stdout
    [link] = json.loads(links)["data"]
    return {
        "document": str(another),
        "link": link["id"],
        "node": first,
        "source": source["id"],
        "template": template,
        "workflow": "wf_1",
    }


def _wrong(monkeypatch: pytest.MonkeyPatch, ids: dict[str, str], *, may_fail: bool) -> list[Any]:
    """The commands whose stdout is not one JSON document (nothing at all, when they fail)."""
    wrong = []
    for name, args in COMMANDS.items():
        done = _run(monkeypatch, *name.split(), *(arg.format(**ids) for arg in args.split()))
        if may_fail and done.exit_code and not done.stdout:
            continue
        try:
            json.loads(done.stdout)
        except ValueError:
            wrong.append((name, done.exit_code, done.stdout, done.stderr))
        else:
            if done.exit_code:
                wrong.append((name, done.exit_code, done.stdout, done.stderr))
    return wrong


def test_stdout_is_the_json_alone(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _wrong(monkeypatch, _filled(data_dir, monkeypatch), may_fail=False) == []


def test_an_empty_database_answers_in_json_too(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nothing = dict.fromkeys(("document", "link", "node", "source", "template", "workflow"), "none")
    assert _wrong(monkeypatch, nothing, may_fail=True) == []


@pytest.mark.parametrize("answer", ["2", "3", ""], ids=["without", "cancel", "no-answer"])
def test_the_question_about_a_missing_model_is_not_on_stdout(
    answer: str, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_key = SETTINGS.replace("chat_provider: ollama", "chat_provider: openai")
    (data_dir / "settings.yaml").write_text(no_key, encoding="utf-8")
    document = data_dir / "first.txt"
    document.write_text(LABEL, encoding="utf-8")
    args = ["source", "add", str(document), "--json"]
    monkeypatch.setattr(sys, "argv", ["chaoscypher", *args])

    done = CliRunner().invoke(main, args, input=answer)

    assert "LLM not configured" in done.stderr
    assert "Select" in done.stderr
    if answer == "2":
        assert json.loads(done.stdout)["success"] is True
    else:
        assert done.stdout == ""


def test_log_lines_go_to_stderr(data_dir: Path) -> None:
    asked = ["source", "list", "--format", "json"]
    done = subprocess.run(  # noqa: S603 - the CLI under test
        [sys.executable, "-m", "chaoscypher_cli.__main__", *asked],
        env={**os.environ, "HOME": str(data_dir), "LOG_LEVEL": "DEBUG"},
        capture_output=True,
        encoding="utf-8",
        check=False,
        stdin=subprocess.DEVNULL,
    )
    assert json.loads(done.stdout) == []
    assert done.stderr
