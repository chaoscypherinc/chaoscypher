# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""File names, page titles, package texts and errors print as they are, never as Rich markup.

``[bold]`` was swallowed and an unbalanced ``[/x]`` raised ``MarkupError``: the command
stopped, or crashed while it was reporting another error.
"""

from __future__ import annotations

import ast
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner
from rich.console import Console

import chaoscypher_cli
from chaoscypher_cli.commands.chat_loop_adapter import RichConsoleSink
from chaoscypher_cli.commands.compose.build import build
from chaoscypher_cli.commands.compose.down import down
from chaoscypher_cli.commands.compose.init import init
from chaoscypher_cli.commands.compose.run import run
from chaoscypher_cli.commands.compose.up import up
from chaoscypher_cli.commands.lexicon.info import info
from chaoscypher_cli.commands.lexicon.search import search
from chaoscypher_cli.commands.link.list import list_links
from chaoscypher_cli.commands.node.create import create as node_create
from chaoscypher_cli.commands.node.list import list_nodes
from chaoscypher_cli.commands.package.load import _display_import_results
from chaoscypher_cli.commands.source.add import _expand_inputs, _show_batch_summary
from chaoscypher_cli.commands.source.list import list_files
from chaoscypher_cli.commands.source.search import _display_table
from chaoscypher_cli.commands.template.create import create as template_create
from chaoscypher_cli.commands.template.delete import delete as template_delete
from chaoscypher_cli.commands.template.get import get as template_get
from chaoscypher_cli.commands.template.list import list_templates
from chaoscypher_cli.commands.template.update import update as template_update
from chaoscypher_cli.commands.workflow.get import get as workflow_get
from chaoscypher_cli.commands.workflow.list import list_workflows
from chaoscypher_cli.sources.pipeline import PipelineResult, SourcePipeline
from chaoscypher_cli.utils.console import print_error, print_success
from chaoscypher_core.exceptions import NotFoundError
from chaoscypher_core.services.compose import ComposeError, CompositionResult
from chaoscypher_core.services.package.importer.models import ImportStats


TEXT = "a [/x] [bold]b[/bold]"
EMPTY = {"data": [], "pagination": {"total": 0, "total_pages": 1, "page": 1}}


@pytest.fixture(autouse=True)
def _wide(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "240")
    monkeypatch.setattr("chaoscypher_cli.utils.console._console", None)


def _console() -> tuple[Console, StringIO]:
    buffer = StringIO()
    return Console(file=buffer, width=240, highlight=False), buffer


# ------------------------------------------------------------------ guard

# Values with these names are a person's, a document's or a model's text.
STORED_TEXT = {
    *("filename", "title", "name", "display_name", "label", "description", "summary"),
    *("error", "warning", "message", "query", "constraint", "category", "tool_name"),
    *("entity_name", "entity_type", "source_entity", "target_entity", "relationship_type"),
    *("context_id", "db_name", "mounted_at", "key", "shown"),  # what a person typed, or a marker's
}
GUARDED = ("template", "workflow", "source", "quality", "node", "link", "package")
RICH_CALLS = {"print", "print_unwrapped", "ask", "add_row", "Panel"}


def _last_name(node: ast.expr) -> str:
    """The name a value goes by: ``x``, ``a.x``, ``a["x"]``, ``a.get("x")``, ``a["x"][:30]``."""
    if isinstance(node, ast.BoolOp):
        return _last_name(node.values[0])
    if isinstance(node, ast.Subscript):
        key = node.slice
        return str(key.value) if isinstance(key, ast.Constant) else _last_name(node.value)
    if isinstance(node, ast.Call):
        called = getattr(node.func, "attr", getattr(node.func, "id", ""))
        return _last_name(node.args[0]) if called in {"get", "str"} and node.args else ""
    if isinstance(node, ast.Constant):
        return str(node.value)
    return getattr(node, "attr", getattr(node, "id", ""))


def _unescaped(tree: ast.Module) -> list[str]:
    """The stored texts a module gives to a Rich printer without ``escape()``."""
    escaped = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and "escape(" in ast.unparse(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    found = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        printer = getattr(call.func, "attr", getattr(call.func, "id", ""))
        if printer not in RICH_CALLS or any(k.arg == "markup" for k in call.keywords):
            continue
        for arg in call.args:
            parts = arg.values if isinstance(arg, ast.JoinedStr) else [arg]
            values = [p.value if isinstance(p, ast.FormattedValue) else p for p in parts]
            found += [
                f"{value.lineno}: {ast.unparse(value)}"
                for value in values
                if not isinstance(value, ast.Constant)
                and _last_name(value) in STORED_TEXT
                and not (isinstance(value, ast.Name) and value.id in escaped)
            ]
    return found


def test_the_guard_sees_an_unescaped_text() -> None:
    bad = 'console.print(f"{t[\'name\']}")\ntable.add_row(t.get("title", "")[:30], str(x.error))'
    assert len(_unescaped(ast.parse(bad))) == 3
    assert not _unescaped(ast.parse("console.print(f\"{escape(t['name'])}: {count}\")"))


def test_commands_escape_stored_text() -> None:
    """Every command over stored text; ``escape()`` a value this names, or rename a fixed one."""
    commands = Path(chaoscypher_cli.__file__).parent / "commands"
    files = [path for name in GUARDED for path in (commands / name).rglob("*.py")]
    files += [
        commands / f"{name}.py" for name in ("chat", "chat_loop_adapter", "mount", "config_cmd")
    ]
    found = [
        f"{path.relative_to(commands)}:{hit}"
        for path in files
        for hit in _unescaped(ast.parse(path.read_text(encoding="utf-8")))
    ]
    assert not found, "\n".join(found)


def test_yaml_is_printed_by_print_yaml_only() -> None:
    """``console.print(yaml.dump(...))`` reads the stored text as markup, and wraps it."""
    package = Path(chaoscypher_cli.__file__).parent
    offenders = [
        path.name
        for path in package.rglob("*.py")
        if "console.print(yaml." in path.read_text(encoding="utf-8")
    ]
    assert not offenders


@pytest.mark.parametrize("printer", [print_error, print_success])
def test_the_shared_printers(printer: Any) -> None:
    console, buffer = _console()
    with patch("chaoscypher_cli.utils.console.get_console", return_value=console):
        printer(TEXT)
    assert TEXT in buffer.getvalue()


# ------------------------------------------------------------------ compose


@pytest.fixture
def composition(tmp_path: Path) -> Path:
    path = tmp_path / "axiomatize.yaml"
    path.write_text(f"name: '{TEXT}'\nversion: 1.0.0\npackages: ['./a.ccx']\n", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("command", "method", "extra"),
    [(build, "build", []), (up, "up", []), (down, "down", []), (run, "run", ["true"])],
    ids=["build", "up", "down", "run"],
)
def test_compose_names_and_errors(
    command: Any, method: str, extra: list[str], composition: Path
) -> None:
    module = f"chaoscypher_cli.commands.compose.{method}"
    service = MagicMock()
    setattr(
        service,
        method,
        AsyncMock(side_effect=ComposeError(f"no {TEXT}", stage="x", details={"package": TEXT})),
    )
    with patch(f"{module}.ComposeService", return_value=service):
        result = CliRunner().invoke(command, ["-c", str(composition), *extra])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert f"no {TEXT}" in result.output
    assert f"composition: {TEXT}" in result.output


@pytest.mark.parametrize("command", [build, up, down, run], ids=["build", "up", "down", "run"])
def test_compose_config_error(command: Any, tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("name: x\n", encoding="utf-8")
    extra = ["true"] if command is run else []
    with patch(
        "chaoscypher_core.services.compose.ComposeConfig.from_yaml", side_effect=ValueError(TEXT)
    ):
        result = CliRunner().invoke(command, ["-c", str(path), *extra])
    assert isinstance(result.exception, SystemExit), result.exception
    assert f"Failed to load config: {TEXT}" in result.output


def test_compose_build_warnings_and_packages(composition: Path) -> None:
    done = CompositionResult(
        success=True, output_dir=composition.parent, packages_included=[TEXT], warnings=[TEXT]
    )
    service = MagicMock(build=AsyncMock(return_value=done))
    with patch("chaoscypher_cli.commands.compose.build.ComposeService", return_value=service):
        result = CliRunner().invoke(build, ["-c", str(composition)])
    assert result.exit_code == 0, result.output
    assert result.output.count(f"• {TEXT}") == 2


def test_compose_init_path(tmp_path: Path) -> None:
    path = tmp_path / "a [bold]b.yaml"
    first = CliRunner().invoke(init, ["-c", str(path)])
    again = CliRunner().invoke(init, ["-c", str(path)])
    assert first.exit_code == 0 and path.name in first.output, first.output
    assert again.exit_code == 1 and path.name in again.output, again.output


# ------------------------------------------------------------------ lexicon


class _Hub:
    """A hub client answering with a package whose every text carries brackets."""

    def __init__(self, **_: Any) -> None: ...

    async def __aenter__(self) -> _Hub:
        return self

    async def __aexit__(self, *_: object) -> None: ...

    package = SimpleNamespace(
        name=TEXT,
        full_name=TEXT,
        version=TEXT,
        owner_username=TEXT,
        description=TEXT,
        conformance_classes=[TEXT],
        is_signed=None,
        download_count=1,
        star_count=1,
        version_count=1,
        created_at=None,
        updated_at=None,
    )

    async def get_package_info(self, *_: object) -> SimpleNamespace:
        return self.package

    async def search(self, **_: object) -> tuple[list[SimpleNamespace], int]:
        return [self.package], 1


def test_lexicon_info_of_a_hub_package() -> None:
    with patch("chaoscypher_cli.commands.lexicon.info.LexiconClient", _Hub):
        result = CliRunner().invoke(info, [f"me/{TEXT}"])
    assert result.exit_code == 0, result.output
    assert result.output.count(TEXT) >= 7


def test_lexicon_info_of_a_missing_file() -> None:
    result = CliRunner().invoke(info, ["--local", "a [bold]b.ccx"])
    assert "File not found: a [bold]b.ccx" in result.output


def test_lexicon_search() -> None:
    with patch("chaoscypher_cli.commands.lexicon.search.LexiconClient", _Hub):
        result = CliRunner().invoke(search, [TEXT])
    assert result.exit_code == 0, result.output
    assert result.output.count(TEXT) >= 6


# ------------------------------------------------------------------ graph


def _graph(**services: Any) -> SimpleNamespace:
    ctx = SimpleNamespace(
        node_service=MagicMock(),
        edge_service=MagicMock(),
        template_service=MagicMock(),
        embedding_service=None,  # vector search is off
    )
    for name, value in services.items():
        setattr(ctx, name, value)
    return ctx


def test_empty_list_filters() -> None:
    ctx = _graph()
    ctx.node_service.list_nodes.return_value = EMPTY
    ctx.edge_service.list_edges.return_value = EMPTY
    ctx.template_service.get_template.return_value = TEMPLATE
    with patch("chaoscypher_cli.commands.node.list.get_context", return_value=ctx):
        nodes = CliRunner().invoke(list_nodes, ["--template", TEXT])
    with patch("chaoscypher_cli.commands.link.list.get_context", return_value=ctx):
        links = CliRunner().invoke(list_links, ["--source", TEXT])
    assert nodes.exit_code == 0 and f"template={TEXT}" in nodes.output, nodes.output
    assert links.exit_code == 0 and f"source={TEXT}" in links.output, links.output


@pytest.mark.parametrize("output_format", ["table", "yaml"])
def test_template_list(output_format: str) -> None:
    ctx = _graph()
    row = {"id": "t1", "name": TEXT, "template_type": "node", "description": TEXT}
    ctx.template_service.list_templates.return_value = {**EMPTY, "data": [row]}
    with patch("chaoscypher_cli.commands.template.list.get_context", return_value=ctx):
        result = CliRunner().invoke(list_templates, ["--verbose", "-f", output_format])
    assert result.exit_code == 0, result.output
    assert result.output.count(TEXT) == 2


TEMPLATE = {
    "id": "t1",
    "name": TEXT,
    "template_type": "node",
    "description": TEXT,
    "properties": [{"name": TEXT, "display_name": TEXT, "property_type": "string"}],
    "constraints": [TEXT],
}


@pytest.mark.parametrize(
    ("command", "args", "times"),
    [
        (template_get, ["t1"], 5),
        (template_get, ["t1", "-f", "yaml"], 5),
        (template_create, ["-n", TEXT, "-p", f"{TEXT}:string"], 3),
        (template_update, ["t1", "-n", TEXT, "--description", TEXT, "-a", f"{TEXT}2:string"], 3),
        (template_update, ["t1", "-r", TEXT], 1),
        (template_delete, ["t1", "--force"], 1),
    ],
    ids=["get", "get-yaml", "create", "update", "remove-property", "delete"],
)
def test_template_commands(command: Any, args: list[str], times: int) -> None:
    ctx = _graph()
    ctx.template_service.get_template.return_value = TEMPLATE
    ctx.template_service.create_template.return_value = TEMPLATE
    module = command.callback.__module__
    with patch(f"{module}.get_context", return_value=ctx):
        result = CliRunner().invoke(command, args)
    assert result.exit_code == 0, result.output
    assert result.output.count(TEXT) == times


@pytest.mark.parametrize("command", [template_get, template_update, template_delete])
def test_template_not_found(command: Any) -> None:
    ctx = _graph()
    ctx.template_service.get_template.side_effect = NotFoundError("Template", TEXT)
    with patch(f"{command.callback.__module__}.get_context", return_value=ctx):
        result = CliRunner().invoke(command, [TEXT])
    assert result.exit_code == 1
    assert f"Template not found: {TEXT}" in result.output


@pytest.mark.parametrize("output_format", ["table", "yaml"])
@pytest.mark.parametrize(
    ("command", "args"),
    [(list_workflows, ["--verbose"]), (workflow_get, ["w1"])],
    ids=["list", "get"],
)
def test_workflow_commands(command: Any, args: list[str], output_format: str) -> None:
    row = {"id": "w1", "name": TEXT, "category": TEXT, "description": TEXT}
    steps = [{"step_number": 1, "name": TEXT, "tool_type": "x", "tool_id": None}]
    service = MagicMock()
    service.list_workflows.return_value = [row]
    service.get_workflow.return_value = row
    service.list_workflow_steps.return_value = steps
    ctx = SimpleNamespace(workflow_service=service)
    module = command.callback.__module__
    with (
        patch(f"{module}.get_context", return_value=ctx),
        # A console takes its width when it is made: a COLUMNS set at the import would stay.
        patch(f"{module}.console", Console(width=240, height=50)),
    ):
        result = CliRunner().invoke(command, [*args, "-f", output_format])
    assert result.exit_code == 0, result.output
    assert result.output.count(TEXT) >= 3


def test_the_node_wizard_marks_a_required_property() -> None:
    ctx = _graph()
    ctx.template_service.list_templates.return_value = {
        **EMPTY,
        "data": [{"id": "t1", "name": "Person"}],
    }
    ctx.template_service.get_template.return_value = {
        "template_type": "node",
        "properties": [{"name": "born", "property_type": "DATE", "required": True}],
    }
    ctx.node_service.create_node.return_value = {"id": "n1", "template_id": "t1", "label": "Ann"}
    with patch("chaoscypher_cli.commands.node.create.get_context", return_value=ctx):
        result = CliRunner().invoke(node_create, ["-i"], input="t1\nAnn\n1990\ny\n")
    assert result.exit_code == 0, result.output
    assert "born (DATE) [required]" in result.output


# ------------------------------------------------------------------ chat, mount


def test_chat_tool_lines_and_warnings() -> None:
    """The sink swallows errors, so a ``[/x]`` made whole lines vanish."""
    console, buffer = _console()
    sink = RichConsoleSink(console, [])
    sink._render("tool_start", {"tool": TEXT, "arguments": {"label": TEXT}})
    sink._render("tool_rejected", {"tool_name": TEXT, "decision": TEXT})
    sink._render("warning", {"message": TEXT})
    printed = buffer.getvalue()
    assert f"→ {TEXT}(label={TEXT})" in printed
    assert f"✗ {TEXT} denied ({TEXT})" in printed
    assert f"Warning: {TEXT}" in printed


def test_package_load_warnings_and_errors() -> None:
    console, buffer = _console()
    stats = ImportStats(warnings=[TEXT], errors=[TEXT])
    with patch("chaoscypher_cli.commands.package.load.console", console):
        _display_import_results(stats)
    assert buffer.getvalue().count(f"• {TEXT}") == 2


# ------------------------------------------------------------------ source


@pytest.mark.parametrize("output_format", ["table", "yaml"])
def test_source_list(output_format: str) -> None:
    storage = MagicMock()
    storage.list_files.return_value = [{"id": "s1", "filename": TEXT, "status": "indexed"}]
    storage.get_source_tags_batch.return_value = {}
    storage.count_sources.return_value = 1
    ctx = SimpleNamespace(storage_adapter=storage, database_name="default")
    with patch("chaoscypher_cli.commands.source.list.get_context", return_value=ctx):
        result = CliRunner().invoke(list_files, ["-f", output_format])
    assert result.exit_code == 0, result.output
    assert TEXT in result.output


def test_source_search_results() -> None:
    console, buffer = _console()
    with patch("chaoscypher_cli.commands.source.search.console", console):
        _display_table([{"id": "n1", "label": TEXT, "template_id": None, "score": 0.5}])
    assert TEXT in buffer.getvalue()


def test_source_add_batch_summary() -> None:
    console, buffer = _console()
    done = PipelineResult(file_id="f1", filename=TEXT, success=True, status="completed")
    _show_batch_summary([done], 1.0, console)
    assert TEXT in buffer.getvalue()


def test_source_add_missing_file() -> None:
    console, buffer = _console()
    with pytest.raises(SystemExit):
        _expand_inputs(("a [bold]b.txt",), MagicMock(), console)
    assert "a [bold]b.txt" in buffer.getvalue()


def test_source_add_skipped_duplicate() -> None:
    console, buffer = _console()
    pipeline = SourcePipeline(MagicMock(), console)
    pipeline._render_duplicate_skip(
        {"id": "s1", "existing_status": "error", "filename": TEXT}, console
    )
    pipeline._render_duplicate_skip(
        {"id": "s1", "existing_status": "committed", "filename": TEXT}, console
    )
    assert buffer.getvalue().count(TEXT) == 2
