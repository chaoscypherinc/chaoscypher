# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Guards on public-surface facts the code owns and the docs quote by hand.

* The MCP tool count ("44 tools", "25 read", "19 write-only") is typed on the
  README, the homepage and docs pages; the registry is the source. A surface
  that quotes any other number fails here, so adding a tool means updating
  every surface (SECTION_MAP § mcp's extra check), not finding out from a
  reader. Every docs page is scanned (the changelog's dated history aside):
  the glossary said "36 MCP tools (21 read, 15 write)" while the registry had
  44, outside the hand-kept list of surfaces and in a phrasing the pattern
  did not read.
  Blog drafts are scanned too (#977): a draft waits weeks to publish while the
  registry moves, and one said "25 read tools" with 26 registered. A published
  post is dated history, like the changelog, and is left alone.
* A blog draft's "N% fewer failed answers" is the rounded ``median_pct`` of a
  headline that holds on the leaderboard, the suite's or a corpus's (#977): a
  draft quoted 33% and 50% after two board rebuilds had made them 29% and 36%.
* The domain-config keys the 2026-10-07 restructure removed (``REMOVED_KEYS``)
  or reserved for the floor (``FLOOR_ONLY_KEYS``) must not be shown as keys to
  declare in the domain docs: the 2026-10-15 docs audit found five pages still
  telling a pack author to set ``normalizer_overrides``,
  ``evidence_validation_mode`` and ``extraction_overrides``, each of which
  makes the schema refuse the whole pack.
* Every ``QualityCounter`` member has a row in the Quality Metrics API
  reference: the page carried a hand-typed count (45, then 44 + 2) and was
  four counters short.
* Every ``QualityCounter`` member also has a "where it fires" row on the
  architecture page (``quality-counters.md``): it was eleven counters short
  on 2026-10-29 with only the API page guarded.
* Every blog post declares ``draft`` as a boolean: Docusaurus publishes a post
  whose front matter has no ``draft`` key, and five posts had none (the
  2026-10-29 docs audit), so the publish flip (``auto-merge:publish``) had
  nothing to flip and the drafts-class check nothing to read.
* Every public ``docker run`` of the image carries
  ``--add-host=host.docker.internal:host-gateway``: the homepage hero's
  one-liner lost it while the README, the install pages and the Get Started
  card kept it (2026-10-29), and a Linux Docker Engine user who copied the
  hero could not reach Ollama on the host.
* A source delete releases only what no other source attests (#795): no page
  may say it "cascades to all" graph nodes or edges. The API reference said so
  for ``DELETE /sources/{id}`` while the user guide and the code said otherwise.
* The Templates API reference's ``PropertyType`` table lists every member, in
  order (0.7.1: the MCP schema's hand-copied list had fallen six members behind).
* Every surface that offers a CCX export's workflows says they are trigger rows
  only (``INCLUDE_WORKFLOWS_HELP``): the Exports reference's contents table, the
  CLI reference and the web checkbox still promised "workflow definitions" after
  the guides were corrected (2026-11).
* A tag or summary given to ``source add`` reaches a document already there only
  with ``--skip-duplicates``; the CLI reference said it did "on a re-add".
* Each reset that removes sources says it deletes their uploaded files too: the
  page said otherwise for as long as the resets left the files behind.
* A CLI example that names a template names one that ships: the commands take a
  template ID, and the examples said ``-t Person``, which is refused.
* Every variable ``docker-compose.yml`` reads has a row on the configuration page.
* No example calls the API on port 8080 of the all-in-one container: nginx
  serves it on port 80, and 8080 is only published by the development stack.
* A ``curl`` address with a ``&`` in it is quoted: unquoted, the shell cuts the
  address there and runs the command in the background (three examples did).
* The install pages pull the models the setup wizard picks: they pulled one model
  the wizard had stopped choosing, and the app adds no document while a chosen
  model is missing. The preset table of ``setup.md`` follows the preset files.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from chaoscypher_core.constants import INCLUDE_WORKFLOWS_HELP
from chaoscypher_core.embedding_registry import CURATED_EMBEDDING_MODELS
from chaoscypher_core.mcp import get_tools
from chaoscypher_core.models import PropertyType
from chaoscypher_core.services.quality.counters import QualityCounter
from chaoscypher_core.services.sources.engine.extraction.domains.config_schema import (
    FLOOR_ONLY_KEYS,
    REMOVED_KEYS,
)
from chaoscypher_core.templates.default_templates import get_all_default_templates


_ROOT = Path(__file__).resolve().parents[5]
_DOCS = _ROOT / "packages" / "docs" / "docs"

_BLOG = _ROOT / "packages" / "docs" / "blog"
_FRONT_MATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.S)
_LEADERBOARD = _ROOT / "packages" / "docs" / "src" / "data" / "leaderboard.json"


def _draft_posts() -> list[Path]:
    """The blog posts whose front matter says ``draft: true`` (not yet dated history)."""
    drafts = []
    for post in sorted(_BLOG.glob("*.md")):
        front = _FRONT_MATTER_RE.match(post.read_text(encoding="utf-8"))
        if front and re.search(r"^draft:\s*true\s*$", front.group(1), re.M):
            drafts.append(post)
    return drafts


# Public surfaces that must quote the tool count (SECTION_MAP § mcp / § docs).
_TOOL_COUNT_SURFACES = (
    _ROOT / "README.md",
    _ROOT / "packages" / "docs" / "src" / "pages" / "index.tsx",
    _DOCS / "user-guide" / "mcp.md",
    _DOCS / "architecture" / "core.md",
    _DOCS / "getting-started" / "configuration.md",
    # Joined 2026-10-22: it still said 36 after two tool additions, unguarded.
    _DOCS / "about" / "roadmap.md",
    # Joined 2026-10-22: "36 MCP tools (21 read, 15 write)", unguarded.
    _DOCS / "glossary.md",
)
# Pages whose tool counts are dated history, not the current registry.
_HISTORY = (_DOCS / "about" / "changelog.md",)
# "44 tools", "44 MCP tools", "25 read tools", a heading's "Write Tools (19)" (the MCP
# page's tables said 17 after two tools were added: the first pattern alone never read a
# heading), and a "(25 read, 19 write)" split.
_TOOL_COUNT_RE = re.compile(
    r"\b(\d+)\s+(?:MCP\s+)?(?:read |write-only |write )?tools\b"
    r"|\btools\s+\((\d+)\)"
    r"|\((\d+)\s+read,\s+(\d+)\s+write(?:-only)?\b",
    re.IGNORECASE,
)


def _quoted_counts(text: str) -> set[int]:
    """Every tool count *text* quotes (each number any alternative of the pattern caught)."""
    return {int(n) for m in _TOOL_COUNT_RE.finditer(text) for n in m.groups() if n is not None}


# The pages that document what a domain pack declares.
_DOMAIN_DOCS = (
    *sorted((_DOCS / "architecture" / "extraction-pipeline").glob("*.md")),
    _DOCS / "developer-guide" / "building-domains.md",
    _DOCS / "developer-guide" / "extraction-pipeline.md",
    _DOCS / "user-guide" / "domains.md",
)


def _read(path: Path) -> str:
    if not path.exists():
        pytest.skip(f"{path.relative_to(_ROOT)} is not in this tree")
    return path.read_text(encoding="utf-8")


def test_every_public_surface_quotes_the_registry_tool_count() -> None:
    total = len(get_tools("write"))
    read = len(get_tools("read"))
    allowed = {total, read, total - read}
    pages = sorted(_DOCS.rglob("*.md")) if _DOCS.exists() else []
    scanned = dict.fromkeys([*_TOOL_COUNT_SURFACES, *pages, *_draft_posts()])
    for path in scanned:
        if path in _HISTORY:
            continue
        quoted = _quoted_counts(_read(path) if path in _TOOL_COUNT_SURFACES else path.read_text())
        if path in _TOOL_COUNT_SURFACES:
            assert quoted, f"{path.relative_to(_ROOT)} no longer quotes a tool count"
        wrong = quoted - allowed
        assert not wrong, (
            f"{path.relative_to(_ROOT)} quotes {sorted(wrong)} tools; the registry has "
            f"{total} ({read} read + {total - read} write-only)"
        )


# "29% fewer failed answers", as the exporter's headline text words it.
_FEWER_FAILED_RE = re.compile(r"\b(\d+(?:\.\d+)?)% fewer failed answers\b", re.IGNORECASE)


def _holding_headline_pcts() -> set[str]:
    """Each holding headline's ``median_pct``, rounded as its text rounds it, on every board.

    The suites' boards and each corpus's board (reported on its own, never
    pooled) carry ``<suite>.comparison.value.headlines``; the scorer views are
    a cross-check, not what the board shows.
    """
    board = json.loads(_read(_LEADERBOARD))
    suites = [
        *board.get("suites", {}).values(),
        *(s for corpus in board.get("corpora", []) for s in corpus.values() if isinstance(s, dict)),
    ]
    return {
        f"{h['values']['median_pct']:.0f}"
        for suite in suites
        for h in (suite.get("comparison") or {}).get("value", {}).get("headlines", [])
        if h.get("holds") is True and "median_pct" in h.get("values", {})
    }


def test_every_blog_draft_quotes_a_holding_leaderboard_headline() -> None:
    """A rebuilt board fails the draft that quotes the old figure, not the publish run."""
    allowed = _holding_headline_pcts()
    assert allowed, "leaderboard.json has no holding headline with a median_pct"
    offenders = []
    for post in _draft_posts():
        text = post.read_text(encoding="utf-8")
        for m in _FEWER_FAILED_RE.finditer(text):
            if m.group(1) not in allowed:
                line = text.count("\n", 0, m.start()) + 1
                offenders.append(f"{post.name}:{line} quotes {m.group(1)}%")
    assert not offenders, (
        f"blog drafts quote a 'fewer failed answers' figure no holding headline gives "
        f"(the board's are {sorted(allowed, key=float)}%):\n" + "\n".join(offenders)
    )


def test_domain_docs_never_show_a_removed_or_floor_only_key_as_declarable() -> None:
    keys = "|".join(re.escape(k) for k in (*REMOVED_KEYS, *FLOOR_ONLY_KEYS))
    declared = re.compile(rf'^\s*"?({keys})"?\s*:', re.M)
    offenders = []
    for path in _DOMAIN_DOCS:
        for m in declared.finditer(_read(path)):
            line = path.read_text(encoding="utf-8").count("\n", 0, m.start()) + 1
            offenders.append(f"{path.relative_to(_ROOT)}:{line} declares `{m.group(1)}`")
    assert not offenders, "\n".join(offenders)


def test_quality_metrics_reference_has_a_row_for_every_counter() -> None:
    text = _read(_DOCS / "reference" / "api" / "quality-metrics.md")
    missing = [c.value for c in QualityCounter if f"| `{c.value}` |" not in text]
    assert not missing, f"quality-metrics.md has no row for: {missing}"


def _tool_table(text: str, heading: str) -> set[str]:
    """The tool names in the table under ``### <heading> (N)`` of the MCP page."""
    match = re.search(
        rf"^### {re.escape(heading)} \(\d+\)\n(.*?)(?=^#{{2,3}} )", text, re.MULTILINE | re.DOTALL
    )
    assert match, f"the MCP page has no '### {heading} (N)' section"
    return set(re.findall(r"^\| `([a-z_]+)` \|", match.group(1), re.MULTILINE))


def test_the_mcp_page_tables_name_exactly_the_registered_tools() -> None:
    """The Read/Write tables on the MCP page list the registry's tools, no more, no fewer.

    The count guard above reads the numbers; this reads the names, so a tool
    added to the registry without a table row (or renamed, or removed) fails
    here instead of being found by a reader. Write-only tools are the ones
    ``get_tools("write")`` serves beyond ``get_tools("read")``.
    """
    text = (_DOCS / "user-guide" / "mcp.md").read_text(encoding="utf-8")
    read = {t.name for t in get_tools("read")}
    write_only = {t.name for t in get_tools("write")} - read
    assert _tool_table(text, "Read Tools") == read
    assert _tool_table(text, "Write Tools") == write_only


def test_the_memory_profile_docs_say_which_tools_each_mode_serves() -> None:
    """Every surface describing the ``memory`` profile names its read-mode tools.

    The profile serves more tools in write mode than in read mode (the
    default): ``remember`` and ``forget`` are write-only. Three pages said
    "the five memory tools" with no mode, so the documented Claude Desktop
    setup, which passes no ``--mode``, promised two tools it never lists.
    """
    read_names = sorted(t.name for t in get_tools("read", "memory"))
    write_names = sorted(t.name for t in get_tools("write", "memory"))
    assert read_names != write_names, "the guard is moot if the profile has no write-only tool"
    surfaces = (
        _DOCS / "user-guide" / "mcp.md",
        _DOCS / "user-guide" / "memory.md",
        _DOCS / "reference" / "cli" / "mcp.md",
        _DOCS / "getting-started" / "configuration.md",
    )
    for path in surfaces:
        text = path.read_text(encoding="utf-8")
        assert "memory" in text, path
        for name in read_names:
            assert f"`{name}`" in text, f"{path.name} never names the read-mode memory tool {name}"
        assert "read mode" in text, (
            f"{path.name} describes the memory profile without saying what read mode serves"
        )


def test_the_memory_pages_count_the_memory_tools_right() -> None:
    """The pages say "the six tools" in words, which the digit guard above does not read."""
    words = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
    counts = {word: n for n, word in enumerate(words, start=2)}
    every, read = (len(get_tools(mode, "memory")) for mode in ("write", "read"))
    said = {
        path.name: [
            counts[word.lower()]
            for word in re.findall(
                rf"\b({'|'.join(words)}) (?:memory |read |write )?tools\b",
                path.read_text(encoding="utf-8"),
                re.IGNORECASE,
            )
        ]
        for path in (_DOCS / "user-guide" / "memory.md", _DOCS / "user-guide" / "mcp.md")
    }
    assert said["memory.md"], "the page no longer counts its tools: drop this guard"
    wrong = {name: got for name, got in said.items() if set(got) - {every, read, every - read}}
    assert not wrong, f"{wrong}: {every} memory tools, {read} in read mode"


def test_every_blog_post_declares_draft_as_a_boolean() -> None:
    """A post with no ``draft`` key is published by default; every post says which it is."""
    posts = sorted(_BLOG.glob("*.md"))
    assert posts, "no blog posts found"
    for post in posts:
        front = _FRONT_MATTER_RE.match(post.read_text(encoding="utf-8"))
        assert front, f"{post.name} has no front matter"
        values = re.findall(r"^draft:\s*(\S+)\s*$", front.group(1), re.M)
        assert values in (["true"], ["false"]), (
            f"{post.name} must declare `draft: true` or `draft: false` once (found {values})"
        )


# Every public surface that quotes a `docker run` of the image; the TS module is
# the one source the homepage's two forms are built from.
_DOCKER_RUN_SURFACES = (
    _ROOT / "README.md",
    _DOCS / "getting-started" / "installation.md",
    _DOCS / "getting-started" / "quickstart.md",
    _ROOT / "packages" / "docs" / "src" / "lib" / "installCommand.ts",
)
_IMAGE = "ghcr.io/chaoscypherinc/chaoscypher"
_HOST_GATEWAY = "--add-host=host.docker.internal:host-gateway"
# One `docker run` through the image reference it ends on (a bash block's
# line continuations, or the TS template's pieces).
_DOCKER_RUN_RE = re.compile(r"docker run(?:(?!docker run).)*?" + re.escape(_IMAGE), re.S)


def test_every_public_docker_run_of_the_image_reaches_ollama_on_the_host() -> None:
    """Each `docker run … ghcr.io/chaoscypherinc/chaoscypher` carries the host-gateway flag.

    In the TS module the flag is a constant interpolated into both exported
    commands, so the check reads each `export const *_RUN_CMD` there and the
    literal flag in markdown.
    """
    for path in _DOCKER_RUN_SURFACES:
        text = _read(path)
        if path.suffix == ".ts":
            assert f'HOST_GATEWAY = "{_HOST_GATEWAY}"' in text
            runs = re.findall(r"^export const \w+_RUN_CMD = (.*?);$", text, re.S | re.M)
            marker = "${HOST_GATEWAY}"
        else:
            runs = [m.group(0) for m in _DOCKER_RUN_RE.finditer(text) if "..." not in m.group(0)]
            marker = _HOST_GATEWAY
        assert runs, f"{path.name} quotes no `docker run` of the image"
        for run in runs:
            assert marker in run, (
                f"{path.relative_to(_ROOT)}: a `docker run` of the image lacks {_HOST_GATEWAY}:\n{run}"
            )


def test_a_public_run_command_says_where_it_publishes_the_port() -> None:
    """``-p 127.0.0.1:…`` and the statement of it stand together, or neither does.

    The statement spares the setup code. Beside an open port it would let the first device on
    the network create the account.
    """
    for path in _DOCKER_RUN_SURFACES:
        text = _read(path)
        runs = re.findall(
            r"(?:docker|podman) run(?:(?!(?:docker|podman) run).)*?(?:"
            + re.escape(_IMAGE)
            + r"|\$\{IMAGE\})",
            text.replace("${PUBLISHED_ON}", "-e CHAOSCYPHER_PUBLISHED_ON=127.0.0.1"),
            re.S,
        )
        runs = [run for run in runs if " -p " in run]
        assert runs, path.name
        for run in runs:
            ports = re.findall(r"-p (\S+)", run)
            closed = [port.startswith("127.0.0.1:") for port in ports]
            assert all(closed) or not any(closed), run
            assert ("CHAOSCYPHER_PUBLISHED_ON=127.0.0.1" in run) is all(closed), run


def test_the_quality_counters_architecture_page_says_where_every_counter_fires() -> None:
    """The twin of the API-page guard: every enum member has a row in a "Where counters fire" table."""
    text = _read(_DOCS / "architecture" / "extraction-pipeline" / "quality-counters.md")
    where = text[text.index("## Where counters fire") :]
    rows = {m.group(1) for m in re.finditer(r"^\| `([a-z0-9_]+)` \|", where, re.M)}
    missing = sorted(c.value for c in QualityCounter if c.value not in rows)
    assert not missing, f"quality-counters.md § Where counters fire has no row for: {missing}"


_CASCADES_TO_ALL_GRAPH_ROWS = re.compile(
    r"cascade[sd]?(?: delete)? (?:to )?all\b[^.]*\b(?:nodes|edges)\b", re.IGNORECASE
)


def test_no_page_says_a_source_delete_cascades_to_every_graph_row() -> None:
    """The release keeps every node and edge another source attests (``release_source_graph``)."""
    offenders = [
        str(path.relative_to(_ROOT))
        for path in (sorted(_DOCS.rglob("*.md")) if _DOCS.exists() else [])
        if path not in _HISTORY and _CASCADES_TO_ALL_GRAPH_ROWS.search(path.read_text())
    ]
    assert not offenders, offenders
    delete = _read(_DOCS / "reference" / "api" / "sources.md").split("### Delete Source", 1)[1]
    assert "no other source attests" in delete.split("\n### ", 1)[0]


def test_the_templates_reference_lists_every_property_type() -> None:
    section = _read(_DOCS / "reference" / "api" / "templates.md").split("### PropertyType", 1)[1]
    rows = re.findall(r"^\| `([a-z_]+)` \|", section.split("\n### ", 1)[0], re.MULTILINE)
    assert rows == [t.value for t in PropertyType]


_TRIGGER_ROWS_ONLY = "trigger rows only"


def test_every_ccx_workflows_option_says_it_carries_trigger_rows_only() -> None:
    """A user backing up through CCX must not believe the file holds their workflows."""
    assert _TRIGGER_ROWS_ONLY in INCLUDE_WORKFLOWS_HELP
    exports = _read(_DOCS / "reference" / "api" / "exports.md")
    graph_cli = _read(_DOCS / "reference" / "cli" / "graph.md")
    export_cli, load_cli = graph_cli.split("### Load (Import)", 1)
    export_cli = export_cli.split("### Export", 1)[1]
    rows = [
        *re.findall(r"^\| `include_workflows` \|.*$", exports, re.MULTILINE),
        *re.findall(r"^\| \*\*Workflows\*\* \|.*$", exports, re.MULTILINE),
        *re.findall(r"^\| `--workflows/--no-workflows` \|.*$", export_cli, re.MULTILINE),
    ]
    assert len(rows) == 3, rows
    # The load side reads them only to skip them.
    [load_row] = re.findall(r"^\| `--workflows/--no-workflows` \|.*$", load_cli, re.MULTILINE)
    assert "skipped" in load_row, load_row
    label = _read(
        _ROOT / "packages" / "interface" / "src" / "pages" / "settings" / "ImportExportSection.tsx"
    )
    [checkbox] = re.findall(r'label="(Workflows[^"]*)"', label)
    offenders = [r for r in [*rows, checkbox] if _TRIGGER_ROWS_ONLY not in r.lower()]
    assert not offenders, offenders


def test_source_add_labels_reach_an_existing_document_only_with_skip_duplicates() -> None:
    page = _read(_DOCS / "reference" / "cli" / "sources.md")
    add_section = page.split("## Add Sources", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| `--(?:tag TAG|summary TEXT)` \|.*$", add_section, re.MULTILINE)
    assert len(rows) == 2, rows
    assert all("--skip-duplicates" in row for row in rows), rows
    assert "on a re-add" not in page.lower()


def test_every_reset_that_removes_sources_says_it_deletes_their_uploaded_files() -> None:
    page = _read(_DOCS / "reference" / "api" / "settings.md")
    for heading in ("Reset Source Processing", "Reset Knowledge", "Reset All"):
        section = page.split(f"### {heading}\n", 1)[1].split("\n### ", 1)[0]
        [deletes] = re.findall(r"^\*\*Deletes:\*\* .*$", section, re.MULTILINE)
        assert "(#uploaded-files-and-resets)" in deletes, heading


# ``link delete -t`` is the target node, so there only ``--type`` names a template.
_TEMPLATE_ARGUMENTS = (
    re.compile(r"\bnode (?:create|list)\b.*?\s(?:-t|--template)[ =](\S+)"),
    re.compile(r"\blink create\b.*?\s(?:-t|--type)[ =](\S+)"),
    re.compile(r"\blink delete\b.*?\s--type[ =](\S+)"),
)


def _template_arguments(text: str) -> list[str]:
    commands = [line for line in text.splitlines() if "chaoscypher graph" in line]
    return [
        value
        for line in commands
        for pattern in _TEMPLATE_ARGUMENTS
        for value in pattern.findall(line)
    ]


def test_every_cli_example_names_a_template_that_ships() -> None:
    shipped = {template["id"] for template in get_all_default_templates()}
    commands = _ROOT / "packages" / "cli" / "src" / "chaoscypher_cli" / "commands"
    pages = [*sorted(_DOCS.rglob("*.md")), *sorted(commands.rglob("*.py"))]
    found = {page: _template_arguments(_read(page)) for page in pages}
    assert sum(map(len, found.values())) > 10, "the examples are no longer read"
    offenders = {
        str(page.relative_to(_ROOT)): bad
        for page, values in found.items()
        if (bad := [value for value in values if value not in shipped])
    }
    assert not offenders, offenders


def test_the_configuration_page_has_a_row_for_every_compose_variable() -> None:
    compose = _read(_ROOT / "packages" / "docker" / "docker-compose.yml")
    code = "\n".join(line for line in compose.splitlines() if not line.lstrip().startswith("#"))
    variables = set(re.findall(r"\$\{([A-Z_]+)", code))
    assert variables
    page = _read(_DOCS / "getting-started" / "configuration.md")
    rows = set(re.findall(r"^\| `([A-Z_]+)`", page, re.MULTILINE))
    assert not variables - rows, sorted(variables - rows)


# installation.md: the development stack's own address. production.md: a port the
# page has the reader publish.
_MAY_NAME_THE_DEV_PORT = {"getting-started/installation.md", "getting-started/production.md"}


def test_no_example_calls_the_api_on_the_development_port() -> None:
    offenders = [
        str(page.relative_to(_DOCS))
        for page in sorted(_DOCS.rglob("*.md"))
        if "localhost:8080/api" in _read(page)
    ]
    assert not set(offenders) - _MAY_NAME_THE_DEV_PORT, offenders


def test_every_curl_address_with_an_ampersand_is_quoted() -> None:
    unquoted = re.compile(r"""^\s*curl [^'"\n]*https?://[^\s'"]*&""", re.MULTILINE)
    offenders = {
        str(page.relative_to(_DOCS)): found
        for page in sorted(_DOCS.rglob("*.md"))
        if (found := unquoted.findall(_read(page)))
    }
    assert not offenders, offenders


_PRESETS = _ROOT / "packages/core/src/chaoscypher_core/services/presets/plugins"


def _preset_models(preset: str) -> list[str]:
    models = json.loads(_read(_PRESETS / f"{preset}.json"))["ollama_settings"]
    return [models[f"ollama_{role}_model"] for role in ("chat", "extraction", "vision")]


def test_the_install_pages_pull_the_models_the_setup_wizard_picks() -> None:
    wizard = _read(
        _ROOT / "packages" / "interface" / "src" / "pages" / "SetupPage" / "useSetupWizard.ts"
    )
    [preset] = re.findall(r"^const DEFAULT_OLLAMA_PRESET_ID = '(\w+)';$", wizard, re.MULTILINE)
    [embedding] = [model.ollama for model in CURATED_EMBEDDING_MODELS if model.default]
    for page in ("quickstart.md", "installation.md"):
        pulled = re.findall(r"^ollama pull (\S+)", _read(_DOCS / "getting-started" / page), re.M)
        assert pulled == [*_preset_models(preset), embedding], page


def test_the_setup_page_lists_every_preset_with_its_models() -> None:
    page = _read(_DOCS / "reference" / "cli" / "setup.md")
    for path in sorted(_PRESETS.glob("vram_*.json")):
        gigabytes = json.loads(_read(path))["vram_gb"]
        [row] = re.findall(rf"^\| {gigabytes} GB \|.*$", page, re.MULTILINE)
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        assert cells[2:5] == _preset_models(path.stem), row
