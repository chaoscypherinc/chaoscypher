# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A page's re-import that is interrupted: after its commit, by a kill, or by a second process."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from chaoscypher_core.models import NodeCreate, ReleasedRows, SourceStatus, TemplateCreate
from chaoscypher_core.operations.sources import page_reimport
from chaoscypher_core.operations.sources.site_in_process import run_site_import
from chaoscypher_core.operations.sources.site_runs import begin_site_refresh
from chaoscypher_core.repo_factories import get_transaction_graph_repository

from .site_harness import DB, ROOT, SiteHarness, build_harness, close_harness, markdown_page


if TYPE_CHECKING:
    from .conftest import FakeSite


_A = f"{ROOT}/a.md"


@pytest.fixture
def harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_site: FakeSite
) -> Iterator[SiteHarness]:
    built = build_harness(tmp_path, monkeypatch)
    yield built
    close_harness(built, tmp_path)


def _serve(site: FakeSite, body: str) -> None:
    kind = "text/markdown; charset=utf-8"
    site.routes.clear()
    site.page(ROOT, "Example Docs", [])
    site.add(f"{ROOT}/llms.txt", f"# Example Docs\n\n- [a]({_A})\n", content_type=kind)
    site.add(_A, body, content_type=kind)


async def _committed_page(harness: SiteHarness, site: FakeSite) -> tuple[str, dict[str, Any]]:
    """A site of one committed page: the site's id and the page's row."""
    _serve(site, markdown_page("A"))
    site_id = harness.create_site()
    await harness.run(site_id)
    page = harness.pages()[_A]
    harness.adapter.update_file(
        page["id"],
        DB,
        {
            "status": SourceStatus.COMMITTED,
            "indexing_complete": True,
            "commit_complete": True,
        },
    )
    harness.queue.calls.clear()
    return site_id, harness.pages()[_A]


def _files(page: dict[str, Any]) -> dict[str, str]:
    """What is in the page's folder: the text of each file, the page's own under ``""``."""
    path = Path(page["filepath"])
    return {
        f.name.removeprefix(path.name): f.read_text(encoding="utf-8") for f in path.parent.iterdir()
    }


def _leave(page: dict[str, Any], files: dict[str, str]) -> None:
    """Write files beside the page's own, named as ``_files`` names them."""
    path = Path(page["filepath"])
    for suffix, text in files.items():
        path.with_name(f"{path.name}{suffix}").write_text(text, encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped_by", [RuntimeError("index gone"), asyncio.CancelledError()])
async def test_a_failure_after_the_commit_still_queues_the_page(
    harness: SiteHarness,
    fake_site: FakeSite,
    monkeypatch: pytest.MonkeyPatch,
    stopped_by: BaseException,
) -> None:
    """The page is queued, and what its release left for the search index goes to the queue too."""
    site_id, page = await _committed_page(harness, fake_site)
    released = ReleasedRows(
        deleted_node_ids=frozenset({"gone"}),
        stale_node_ids=frozenset({"stale"}),
        resolve_node_ids=frozenset({"stale", "other"}),
    )
    real_release = page_reimport.force_re_extract

    def releases(**kwargs: Any) -> ReleasedRows:
        real_release(**kwargs)
        return released

    async def stops(*args: Any, **kwargs: Any) -> None:
        raise stopped_by

    monkeypatch.setattr(page_reimport, "force_re_extract", releases)
    monkeypatch.setattr(page_reimport, "refresh_after_release", stops)
    _serve(fake_site, markdown_page("A, edited"))

    if isinstance(stopped_by, Exception):
        result = await harness.run(site_id, refresh=True)
        assert (result["updated"], result["failed"]) == (1, 0)
    else:
        with pytest.raises(asyncio.CancelledError):
            await harness.run(site_id, refresh=True)

    assert harness.pages()[_A]["status"] == "pending"
    assert [call["file_id"] for call in harness.queue.calls] == [page["id"]]
    assert harness.queue.node_calls == [
        {"node_ids": ["other", "stale"], "database_name": DB, "priority": 50, "reembed": True}
    ]


class _Index:
    """A search index that may refuse to drop nodes."""

    def __init__(self, *, refuses: bool) -> None:
        self.refuses = refuses
        self.deleted: list[str] = []

    def delete_nodes_batch(self, node_ids: list[str]) -> None:
        if self.refuses:
            raise OSError("index locked")
        self.deleted += node_ids


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("left", "refuses", "behind"),
    [
        (ReleasedRows(deleted_node_ids=frozenset({"gone"})), False, 0),
        (ReleasedRows(deleted_node_ids=frozenset({"gone"})), True, 1),
        (ReleasedRows(stale_node_ids=frozenset({"stale"})), False, 1),
    ],
    ids=["all done here", "deleted nodes stay", "a node has the old vector"],
)
async def test_with_no_queue_a_failed_search_refresh_is_counted(
    harness: SiteHarness,
    fake_site: FakeSite,
    monkeypatch: pytest.MonkeyPatch,
    left: ReleasedRows,
    refuses: bool,
    behind: int,
) -> None:
    """In-process, nothing finishes it later: the run says so, and the old vector goes.

    ``rebuild-search`` keeps a stored vector as it is, so the node's old one is cleared.
    """
    site_id, _ = await _committed_page(harness, fake_site)
    graph = get_transaction_graph_repository(harness.adapter, DB)
    template = graph.create_template(TemplateCreate(name="Thing", template_type="node"))
    node = graph.create_node(NodeCreate(template_id=template.id, label="New text"))
    graph.update_node_embeddings_batch({node.id: [0.1, 0.2]})
    if left.stale_node_ids:
        left = dataclasses.replace(left, stale_node_ids=frozenset({node.id}))
    real_release = page_reimport.force_re_extract

    def releases(**kwargs: Any) -> ReleasedRows:
        real_release(**kwargs)
        return left

    async def fails(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("no embedder")

    monkeypatch.setattr(page_reimport, "force_re_extract", releases)
    monkeypatch.setattr(page_reimport, "refresh_after_release", fails)
    _serve(fake_site, markdown_page("A, edited"))
    begin_site_refresh(harness.adapter, site_id, DB)
    index = _Index(refuses=refuses)

    result = await run_site_import(
        harness.adapter,
        site_id=site_id,
        database_name=DB,
        refresh=True,
        search_repository=index,  # type: ignore[arg-type]
        settings=harness.settings,
    )

    assert (result["updated"], result["search_behind"]) == (1, behind)
    assert index.deleted == (["gone"] if left.deleted_node_ids and not refuses else [])
    kept = graph.get_node(node.id, include_embedding=True)
    assert kept is not None
    assert (kept.embedding is None) == bool(left.stale_node_ids)


@pytest.mark.asyncio
@pytest.mark.parametrize("site_has", ["A", "A, edited again"])
async def test_a_refresh_puts_back_the_file_a_kill_left_changed(
    harness: SiteHarness, fake_site: FakeSite, site_has: str
) -> None:
    """Killed between the file's change and the commit: the row still names the old text."""
    site_id, page = await _committed_page(harness, fake_site)
    _leave(
        page,
        {".0123.kept": markdown_page("A"), ".4567.new": "half a pa", "": "text no row knows"},
    )
    _serve(fake_site, markdown_page(site_has))

    result = await harness.run(site_id, refresh=True)

    assert result["unchanged" if site_has == "A" else "updated"] == 1
    assert _files(page) == {"": markdown_page(site_has)}


@pytest.mark.asyncio
async def test_a_leftover_copy_never_undoes_a_committed_change(
    harness: SiteHarness, fake_site: FakeSite
) -> None:
    """Killed after the commit: the file is the row's own, so the copy just goes."""
    site_id, page = await _committed_page(harness, fake_site)
    _leave(page, {".0123.kept": "the text before"})

    result = await harness.run(site_id, refresh=True)

    assert result["unchanged"] == 1
    assert _files(page) == {"": markdown_page("A")}


@pytest.mark.asyncio
async def test_a_failed_commit_puts_the_file_back(
    harness: SiteHarness, fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    site_id, page = await _committed_page(harness, fake_site)
    session = type(harness.adapter.session)
    real_commit = session.commit
    failed: list[int] = []

    def fails(self: Any) -> None:
        if _files(page)[""] != markdown_page("A"):
            failed.append(1)
            raise OSError("disk full")
        real_commit(self)

    _serve(fake_site, markdown_page("A, edited"))
    with monkeypatch.context() as patched:
        patched.setattr(session, "commit", fails)
        result = await harness.run(site_id, refresh=True)

    assert (result["failed"], failed) == (1, [1])
    after = harness.pages()[_A]
    assert (after["status"], after["content_hash"]) == ("committed", page["content_hash"])
    assert _files(page) == {"": markdown_page("A")}


_JSON = '{"title": "A", "text": "One part of the product, now served as data."}'


def _serve_json(site: FakeSite) -> None:
    """The same page, now answered as JSON: another loader's file."""
    _serve(site, "")
    site.add(_A, _JSON, content_type="application/json")


@pytest.mark.asyncio
async def test_a_page_of_another_type_is_staged_for_that_types_loader(
    harness: SiteHarness, fake_site: FakeSite
) -> None:
    """The loader is picked by the file's extension: JSON left in ``a.md`` was read as Markdown."""
    site_id, page = await _committed_page(harness, fake_site)
    assert Path(page["filepath"]).suffix == ".md"
    _serve_json(fake_site)

    result = await harness.run(site_id, refresh=True)

    assert result["updated"] == 1
    after = harness.pages()[_A]
    path = Path(after["filepath"])
    assert (path.suffix, Path(after["filename"]).suffix) == (".json", ".json")
    assert (after["file_type"], path.parent) == ("json", Path(page["filepath"]).parent)
    # The old file went with the copy taken of it.
    assert _files(after) == {"": _JSON}


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [True, False])
async def test_a_kill_while_the_type_changes_leaves_the_rows_file_alone(
    harness: SiteHarness, fake_site: FakeSite, committed: bool
) -> None:
    """Both files are there after a kill: the next check keeps the one the row names."""
    site_id, page = await _committed_page(harness, fake_site)
    if committed:
        _serve_json(fake_site)
        await harness.run(site_id, refresh=True)
        harness.adapter.update_file(page["id"], DB, {"status": SourceStatus.COMMITTED})
    row = harness.pages()[_A]
    path = Path(row["filepath"])
    path.with_suffix(".md" if committed else ".json").write_text("the other", encoding="utf-8")
    path.with_name(f"{Path(page['filepath']).name}.0123.kept").write_text(
        "a copy", encoding="utf-8"
    )
    kept = _JSON if committed else markdown_page("A")

    result = await harness.run(site_id, refresh=True)

    assert result["unchanged"] == 1
    assert harness.pages()[_A]["filepath"] == row["filepath"]
    assert _files(row) == {"": kept}


def test_a_file_outside_the_pages_own_folder_leaves_its_neighbours(tmp_path: Path) -> None:
    """In a shared folder only the page's own copies go; ``a.pdf`` may be another page's."""
    path = tmp_path / "a.html"
    for name in ("a.html", "a.html.0123.kept", "a.pdf"):
        (tmp_path / name).write_text(name, encoding="utf-8")

    page_reimport._settle_file("page-1", path, None)

    assert sorted(f.name for f in tmp_path.iterdir()) == ["a.html", "a.pdf"]


@pytest.mark.asyncio
async def test_a_failed_commit_of_another_type_keeps_the_old_file(
    harness: SiteHarness, fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    site_id, page = await _committed_page(harness, fake_site)
    session = type(harness.adapter.session)
    real_commit = session.commit
    failed: list[int] = []

    def fails(self: Any) -> None:
        if Path(page["filepath"]).with_suffix(".json").exists():
            failed.append(1)
            raise OSError("disk full")
        real_commit(self)

    _serve_json(fake_site)
    with monkeypatch.context() as patched:
        patched.setattr(session, "commit", fails)
        result = await harness.run(site_id, refresh=True)

    assert (result["failed"], failed) == (1, [1])
    after = harness.pages()[_A]
    assert (after["status"], after["filepath"]) == ("committed", page["filepath"])
    assert _files(page) == {"": markdown_page("A")}


@pytest.mark.asyncio
async def test_the_new_text_replaces_the_file_in_one_step(
    harness: SiteHarness, fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page's own file is never open for writing, so a kill cannot leave half of it."""
    site_id, page = await _committed_page(harness, fake_site)
    written: list[str] = []
    real_write = Path.write_bytes

    def write(self: Path, data: Any) -> int:
        written.append(str(self))
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", write)
    _serve(fake_site, markdown_page("A, edited"))

    await harness.run(site_id, refresh=True)

    assert written and page["filepath"] not in written
    assert _files(page) == {"": markdown_page("A, edited")}


@pytest.mark.asyncio
async def test_a_page_another_process_took_meanwhile_is_left_alone(
    harness: SiteHarness, fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its status is read again under the writer lock: two refreshes never both replace it."""
    from chaoscypher_core.operations.sources import site_import_handler

    site_id, page = await _committed_page(harness, fake_site)
    real = site_import_handler.reimport_page_in_place

    async def taken_first(*args: Any, **kwargs: Any) -> None:
        harness.adapter.update_file(page["id"], DB, {"status": SourceStatus.INDEXING})
        await real(*args, **kwargs)

    monkeypatch.setattr(site_import_handler, "reimport_page_in_place", taken_first)
    _serve(fake_site, markdown_page("A, edited"))

    result = await harness.run(site_id, refresh=True)

    assert (result["busy"], result["updated"], result["failed"]) == (1, 0, 0)
    after = harness.pages()[_A]
    assert (after["status"], after["error_message"]) == ("indexing", None)
    assert _files(page) == {"": markdown_page("A")}
    assert harness.queue.calls == []
