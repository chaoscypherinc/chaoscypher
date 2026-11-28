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
* The reset endpoints do not claim to delete uploaded files: they never did (the
  ``imports/`` folder they remove is not where uploads are staged).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from chaoscypher_core.constants import INCLUDE_WORKFLOWS_HELP
from chaoscypher_core.mcp import get_tools
from chaoscypher_core.models import PropertyType
from chaoscypher_core.services.quality.counters import QualityCounter
from chaoscypher_core.services.sources.engine.extraction.domains.config_schema import (
    FLOOR_ONLY_KEYS,
    REMOVED_KEYS,
)


_ROOT = Path(__file__).resolve().parents[5]
_DOCS = _ROOT / "packages" / "docs" / "docs"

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
    scanned = dict.fromkeys([*_TOOL_COUNT_SURFACES, *pages])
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

    The profile is five tools in write mode and three in read mode (the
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


_BLOG = _ROOT / "packages" / "docs" / "blog"
_FRONT_MATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.S)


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


def test_the_reset_reference_does_not_promise_to_delete_uploaded_files() -> None:
    page = _read(_DOCS / "reference" / "api" / "settings.md")
    assert "uploaded import files" not in page
