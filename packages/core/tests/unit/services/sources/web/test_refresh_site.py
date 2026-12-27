# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A site refresh: discovery again, every page fetched, only what changed is touched (decision 7).

Between two runs the fake site changes: one page stays the same, one is
edited, one is added, one is removed. The unchanged page is left alone; the
edited one is re-imported in place (same source id: its graph rows released
through ``force_re_extract``, its new content staged and indexing queued);
the new one is added with the site's id; the removed one is marked gone on
the site, never deleted.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository import GraphRepository
from chaoscypher_core.models import NodeCreate, SourceStatus, TemplateCreate

from .site_harness import (
    BODY,
    DB,
    ROOT,
    SiteHarness,
    build_harness,
    close_harness,
    markdown_page,
)


if TYPE_CHECKING:
    from .conftest import FakeSite


_MD = "text/markdown; charset=utf-8"


@pytest.fixture
def harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_site: FakeSite
) -> Iterator[SiteHarness]:
    built = build_harness(tmp_path, monkeypatch)
    yield built
    close_harness(built, tmp_path)


def _serve(site: FakeSite, pages: dict[str, str]) -> None:
    site.routes.clear()
    site.page(ROOT, "Example Docs", [])
    links = "".join(f"- [{name}]({ROOT}/{name}.md)\n" for name in pages)
    site.add(f"{ROOT}/llms.txt", f"# Example Docs\n\n{links}", content_type=_MD)
    for name, body in pages.items():
        site.add(f"{ROOT}/{name}.md", body, content_type=_MD)


def _settle(harness: SiteHarness) -> None:
    """The pipeline ran: every page is committed."""
    for source in harness.pages().values():
        harness.adapter.update_file(
            source["id"],
            DB,
            {"status": SourceStatus.COMMITTED, "indexing_complete": True, "commit_complete": True},
        )


def _staged_text(filepath: str) -> str:
    return Path(filepath).read_text(encoding="utf-8")


def _url(name: str) -> str:
    return f"{ROOT}/{name}.md"


@pytest.mark.asyncio
async def test_a_refresh_touches_only_what_changed(
    harness: SiteHarness, fake_site: FakeSite
) -> None:
    _serve(
        fake_site,
        {
            "same": markdown_page("Same"),
            "edited": markdown_page("Edited"),
            "removed": markdown_page("Removed"),
        },
    )
    site_id = harness.create_site()
    await harness.run(site_id)
    _settle(harness)
    before = harness.pages()
    first_check = harness.adapter.get_site(site_id, DB)
    assert first_check is not None
    # The edited page has a node in the graph, homed at it alone.
    graph = GraphRepository(harness.adapter.session, database_name=DB)
    graph.create_template(TemplateCreate(name="Topic", template_type="node"), custom_id="t")
    node = graph.create_node(
        NodeCreate(template_id="t", label="Old fact", source_id=before[_url("edited")]["id"])
    )
    harness.queue.calls.clear()

    new_body = markdown_page("Edited, now with more words")
    _serve(
        fake_site,
        {"same": markdown_page("Same"), "edited": new_body, "added": markdown_page("Added")},
    )
    result = await harness.run(site_id, refresh=True)

    after = harness.pages()
    assert sorted(after) == sorted(_url(n) for n in ("same", "edited", "removed", "added"))

    same = after[_url("same")]
    assert same["id"] == before[_url("same")]["id"]
    assert same["status"] == "committed" and same["site_gone_at"] is None

    edited = after[_url("edited")]
    assert edited["id"] == before[_url("edited")]["id"]  # re-imported in place
    assert edited["content_hash"] == hashlib.sha256(new_body.encode()).hexdigest()
    assert edited["status"] == "pending"
    assert _staged_text(edited["filepath"]) == new_body
    assert graph.get_node(node.id) is None  # its graph rows released

    removed = after[_url("removed")]
    assert removed["site_gone_at"] is not None  # marked, never deleted
    assert removed["status"] == "committed"

    added = after[_url("added")]
    assert added["site_id"] == site_id and added["status"] == "pending"

    queued = sorted(call["file_id"] for call in harness.queue.calls)
    assert queued == sorted([edited["id"], added["id"]])

    site = harness.adapter.get_site(site_id, DB)
    assert site is not None
    assert site["status"] == "imported"
    assert site["page_count"] == 3
    assert site["last_checked_at"] is not None
    assert first_check["last_checked_at"] is not None
    assert site["last_checked_at"] >= first_check["last_checked_at"]
    assert result["unchanged"] == 1
    assert result["updated"] == 1
    assert result["added"] == 1
    assert result["gone"] == 1


@pytest.mark.asyncio
async def test_a_gone_page_listed_again_is_no_longer_gone(
    harness: SiteHarness, fake_site: FakeSite
) -> None:
    pages = {"a": markdown_page("A"), "b": markdown_page("B")}
    _serve(fake_site, pages)
    site_id = harness.create_site()
    await harness.run(site_id)
    _settle(harness)

    _serve(fake_site, {"a": pages["a"]})
    await harness.run(site_id, refresh=True)
    assert harness.pages()[_url("b")]["site_gone_at"] is not None

    _serve(fake_site, pages)
    result = await harness.run(site_id, refresh=True)
    assert harness.pages()[_url("b")]["site_gone_at"] is None
    assert result["unchanged"] == 2 and result["gone"] == 0


@pytest.mark.asyncio
async def test_a_page_still_processing_is_left_for_the_next_check(
    harness: SiteHarness, fake_site: FakeSite
) -> None:
    _serve(fake_site, {"a": markdown_page("A")})
    site_id = harness.create_site()
    await harness.run(site_id)
    source = harness.pages()[_url("a")]
    harness.adapter.update_file(source["id"], DB, {"status": SourceStatus.EXTRACTING})
    harness.queue.calls.clear()

    _serve(fake_site, {"a": markdown_page("A, edited")})
    result = await harness.run(site_id, refresh=True)

    row = harness.pages()[_url("a")]
    assert row["status"] == "extracting" and row["content_hash"] == source["content_hash"]
    assert harness.queue.calls == []
    assert result["busy"] == 1


@pytest.mark.asyncio
async def test_a_page_that_cannot_be_fetched_on_a_refresh_keeps_its_content(
    harness: SiteHarness, fake_site: FakeSite
) -> None:
    _serve(fake_site, {"a": markdown_page("A")})
    site_id = harness.create_site()
    await harness.run(site_id)
    _settle(harness)
    source = harness.pages()[_url("a")]

    _serve(fake_site, {"a": markdown_page("A")})
    fake_site.add(_url("a"), "down", content_type="text/plain", status=503)
    result = await harness.run(site_id, refresh=True)

    row = harness.pages()[_url("a")]
    assert row["status"] == "committed" and row["content_hash"] == source["content_hash"]
    assert result["unreachable"] == 1


@pytest.mark.asyncio
async def test_a_capped_or_empty_discovery_marks_nothing_gone(
    harness: SiteHarness, fake_site: FakeSite
) -> None:
    _serve(fake_site, {"a": markdown_page("A"), "b": markdown_page("B")})
    site_id = harness.create_site()
    await harness.run(site_id)
    _settle(harness)

    _serve(fake_site, {})
    fake_site.routes.clear()  # the site is down: nothing discoverable
    result = await harness.run(site_id, refresh=True)

    assert result["status"] == "error"
    assert all(row["site_gone_at"] is None for row in harness.pages().values())
    site = harness.adapter.get_site(site_id, DB)
    assert site is not None and site["status"] == "failed"


def _serve_sitemap(site: FakeSite, names: list[str]) -> None:
    """The same site without llms.txt: a sitemap of its HTML pages (no ``.md`` twins)."""
    site.routes.clear()
    site.page(ROOT, "Example Docs", [])
    locs = "".join(f"<url><loc>{ROOT}/{name}</loc></url>" for name in names)
    site.add(
        f"{ROOT}/sitemap.xml",
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</urlset>',
        content_type="application/xml",
    )
    for name in names:
        site.add(
            f"{ROOT}/{name}",
            f"<html><head><title>{name}</title></head><body><article><h1>{name}</h1>"
            f"<p>{BODY}{name}.</p></article></body></html>",
        )


@pytest.mark.asyncio
async def test_a_change_of_discovery_method_neither_duplicates_nor_marks_gone(
    harness: SiteHarness, fake_site: FakeSite
) -> None:
    """llms.txt links ``/a.md``, a sitemap lists ``/a``: the same page, matched, not added."""
    _serve(fake_site, {"intro": markdown_page("Intro"), "install": markdown_page("Install")})
    site_id = harness.create_site()
    await harness.run(site_id)
    _settle(harness)
    before = harness.pages()

    # The site now has only a sitemap, which no longer lists the install page.
    _serve_sitemap(fake_site, ["intro", "new"])
    result = await harness.run(site_id, refresh=True)

    after = harness.pages()
    assert sorted(after) == [_url("install"), _url("intro"), f"{ROOT}/new"]
    assert after[_url("intro")]["id"] == before[_url("intro")]["id"]
    # A run whose method differs from the stored one marks nothing gone.
    assert all(row["site_gone_at"] is None for row in after.values())
    assert result["added"] == 1 and result["gone"] == 0
    site = harness.adapter.get_site(site_id, DB)
    assert site is not None and site["discovery_method"] == "sitemap"

    # The next check by the same method may mark the unlisted page gone.
    _settle(harness)
    again = await harness.run(site_id, refresh=True)
    assert harness.pages()[_url("install")]["site_gone_at"] is not None
    assert again["gone"] == 1


def _serve_sitemap_index(site: FakeSite, children: dict[str, list[str]]) -> None:
    """The sitemap site, its pages split across the child sitemaps of an index."""
    _serve_sitemap(site, [name for names in children.values() for name in names])
    xml = "application/xml"
    entries = "".join(f"<sitemap><loc>{ROOT}/{child}</loc></sitemap>" for child in children)
    site.add(
        f"{ROOT}/sitemap.xml",
        f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}'
        "</sitemapindex>",
        content_type=xml,
    )
    for child, names in children.items():
        locs = "".join(f"<url><loc>{ROOT}/{name}</loc></url>" for name in names)
        site.add(
            f"{ROOT}/{child}",
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</urlset>',
            content_type=xml,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body"),
    [
        (503, ""),  # the server failed
        (200, '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>'),
    ],
    ids=["server-error", "truncated-xml"],
)
async def test_a_listed_sitemap_that_fails_to_load_marks_nothing_gone(
    harness: SiteHarness, fake_site: FakeSite, status: int, body: str
) -> None:
    """A partial listing is not a complete one: its missing pages are not gone."""
    children = {"sm-1.xml": ["intro", "install"], "sm-2.xml": ["guide", "faq"]}
    _serve_sitemap_index(fake_site, children)
    site_id = harness.create_site()
    await harness.run(site_id)
    _settle(harness)
    assert sorted(harness.pages()) == sorted(
        f"{ROOT}/{n}" for n in ("intro", "install", "guide", "faq")
    )

    # The second child sitemap fails on the refresh; the first still lists pages.
    fake_site.add(f"{ROOT}/sm-2.xml", body, content_type="application/xml", status=status)
    result = await harness.run(site_id, refresh=True)

    assert all(row["site_gone_at"] is None for row in harness.pages().values())
    assert result["gone"] == 0
    site = harness.adapter.get_site(site_id, DB)
    assert site is not None and site["discovery_method"] == "sitemap"


@pytest.mark.asyncio
async def test_a_sitemap_listed_and_answered_not_found_lists_nothing(
    harness: SiteHarness, fake_site: FakeSite
) -> None:
    """A listed sitemap that is gone (404) is a complete answer: its pages may be gone."""
    _serve_sitemap_index(fake_site, {"sm-1.xml": ["intro"], "sm-2.xml": ["guide"]})
    site_id = harness.create_site()
    await harness.run(site_id)
    _settle(harness)

    del fake_site.routes[f"{ROOT}/sm-2.xml"]  # the fake answers 404
    result = await harness.run(site_id, refresh=True)

    assert harness.pages()[f"{ROOT}/guide"]["site_gone_at"] is not None
    assert result["gone"] == 1


@pytest.mark.asyncio
async def test_a_page_deleted_during_a_refresh_fails_only_itself(
    harness: SiteHarness, fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chaoscypher_core.exceptions import NotFoundError
    from chaoscypher_core.operations.sources import site_import_handler

    _serve(fake_site, {"a": markdown_page("A"), "b": markdown_page("B")})
    site_id = harness.create_site()
    await harness.run(site_id)
    _settle(harness)
    gone_id = harness.pages()[_url("a")]["id"]
    real_reimport = site_import_handler.reimport_page_in_place

    async def _deleted_meanwhile(seen: Any, *args: Any, **kwargs: Any) -> None:
        if seen["id"] == gone_id:
            raise NotFoundError("Source", gone_id)
        await real_reimport(seen, *args, **kwargs)

    monkeypatch.setattr(site_import_handler, "reimport_page_in_place", _deleted_meanwhile)
    _serve(fake_site, {"a": markdown_page("A, edited"), "b": markdown_page("B, edited")})

    result = await harness.run(site_id, refresh=True)

    assert result["status"] == "ok"
    assert result["updated"] == 1 and result["failed"] == 1
    assert harness.pages()[_url("b")]["status"] == "pending"
    site = harness.adapter.get_site(site_id, DB)
    assert site is not None and site["status"] == "imported"


@pytest.mark.asyncio
async def test_a_keyword_only_refresh_builds_no_embedder(
    harness: SiteHarness, fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vector search off: the release refresh re-indexes a stale node for keywords, embeds nothing."""
    from structlog.testing import capture_logs

    from chaoscypher_core.adapters.embedding import factory
    from chaoscypher_core.operations.sources.site_in_process import run_site_import
    from chaoscypher_core.operations.sources.site_runs import begin_site_refresh
    from chaoscypher_core.services.graph.resolution.apply import apply_resolution
    from chaoscypher_core.services.graph.resolution.plan import Merge, ResolutionPlan
    from chaoscypher_core.settings import EngineSettings

    _serve(fake_site, {"same": markdown_page("Same"), "edited": markdown_page("Edited")})
    site_id = harness.create_site()
    await harness.run(site_id)
    _settle(harness)
    pages = harness.pages()
    # One node attested by both pages: releasing the edited page leaves it stale.
    graph = GraphRepository(harness.adapter.session, database_name=DB)
    graph.create_template(TemplateCreate(name="Topic", template_type="node"), custom_id="t")
    for nid, page in (("keep", "same"), ("drop", "edited")):
        graph.create_node(
            NodeCreate(template_id="t", label="Lyon", source_id=pages[_url(page)]["id"]),
            custom_id=nid,
        )
    graph.session.commit()
    apply_resolution(graph, ResolutionPlan(merges=[Merge(keep="keep", drop="drop", why="t")]))
    graph.session.commit()

    built: list[Any] = []
    # every name of create_embedding_provider builds through this one function
    monkeypatch.setattr(factory, "_build_embedding_provider", built.append)
    off = EngineSettings()
    off.search.enable_vector_search = False
    off.current_database = DB
    _serve(fake_site, {"same": markdown_page("Same"), "edited": markdown_page("Edited again")})
    begin_site_refresh(harness.adapter, site_id, DB, exclude=None)
    with capture_logs() as logs:
        result = await run_site_import(
            harness.adapter,
            site_id=site_id,
            database_name=DB,
            refresh=True,
            engine_settings=off,
            settings=harness.settings,
        )

    assert result["updated"] == 1
    assert built == []
    events = [e["event"] for e in logs]
    assert "source_graph_released" in events  # the release ran and left a node stale
    assert "nodes_reindexed_for_keywords_only" in events
    assert "released_graph_embedder_unavailable_non_fatal" not in events


async def _committed_page_with_a_fact(harness: SiteHarness, site: FakeSite) -> tuple[str, Any, str]:
    """A site of one committed page ``a`` with one node: the site's id, the graph, the node's id."""
    _serve(site, {"a": markdown_page("A")})
    site_id = harness.create_site()
    await harness.run(site_id)
    _settle(harness)
    graph = GraphRepository(harness.adapter.session, database_name=DB)
    graph.create_template(TemplateCreate(name="Topic", template_type="node"), custom_id="t")
    page_id = harness.pages()[_url("a")]["id"]
    node = graph.create_node(NodeCreate(template_id="t", label="Old fact", source_id=page_id))
    graph.session.commit()
    harness.queue.calls.clear()
    return site_id, graph, node.id


@pytest.mark.asyncio
@pytest.mark.parametrize("fails_at", ["the write", "the row"])
async def test_a_refresh_that_fails_half_way_keeps_the_page_whole(
    harness: SiteHarness, fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch, fails_at: str
) -> None:
    """The page keeps its text, its facts and its status, and says why; the next check tries again."""
    site_id, graph, node_id = await _committed_page_with_a_fact(harness, fake_site)
    before = harness.pages()[_url("a")]

    real = type(harness.adapter).restage_site_page

    def fails(self: Any, *args: Any, **kwargs: Any) -> None:
        if fails_at == "the row":
            real(self, *args, **kwargs)
        else:
            Path(before["filepath"]).write_text("half a pa", encoding="utf-8")
        raise OSError("No space left on device")

    _serve(fake_site, {"a": markdown_page("A, edited")})
    with monkeypatch.context() as patched:
        patched.setattr(type(harness.adapter), "restage_site_page", fails)
        result = await harness.run(site_id, refresh=True)

    assert (result["failed"], result["updated"]) == (1, 0)
    after = harness.pages()[_url("a")]
    assert after["status"] == "committed"
    assert after["content_hash"] == before["content_hash"]
    assert _staged_text(after["filepath"]) == markdown_page("A")
    assert [p.name for p in Path(after["filepath"]).parent.iterdir()] == [
        Path(after["filepath"]).name
    ]
    assert graph.get_node(node_id) is not None
    assert after["error_message"] == (
        "Not updated, so this page keeps its earlier text and facts: No space left on device"
    )
    assert harness.queue.calls == []

    result = await harness.run(site_id, refresh=True)

    assert result["updated"] == 1
    after = harness.pages()[_url("a")]
    assert (after["status"], after["error_message"]) == ("pending", None)
    assert graph.get_node(node_id) is None


@pytest.mark.asyncio
async def test_an_unchanged_check_clears_the_last_failed_update(
    harness: SiteHarness, fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    site_id, _graph, _node_id = await _committed_page_with_a_fact(harness, fake_site)

    def fails(self: Any, *args: Any, **kwargs: Any) -> None:
        raise OSError("No space left on device")

    _serve(fake_site, {"a": markdown_page("A, edited")})
    with monkeypatch.context() as patched:
        patched.setattr(type(harness.adapter), "restage_site_page", fails)
        await harness.run(site_id, refresh=True)
    assert harness.pages()[_url("a")]["error_message"]

    _serve(fake_site, {"a": markdown_page("A")})  # the site took its edit back
    result = await harness.run(site_id, refresh=True)

    assert result["unchanged"] == 1
    assert harness.pages()[_url("a")]["error_message"] is None


@pytest.mark.asyncio
async def test_a_page_that_could_not_be_queued_says_so_and_is_tried_again(
    harness: SiteHarness, fake_site: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its new text is in, but nothing would index it: an error, never pending for good."""
    site_id, _graph, _node_id = await _committed_page_with_a_fact(harness, fake_site)

    async def refuses(**kwargs: Any) -> None:
        raise ConnectionError("queue down")

    _serve(fake_site, {"a": markdown_page("A, edited")})
    with monkeypatch.context() as patched:
        patched.setattr(harness.queue, "queue_import_indexing", refuses)
        result = await harness.run(site_id, refresh=True)

    assert (result["failed"], result["updated"]) == (1, 0)
    page = harness.pages()[_url("a")]
    assert (page["status"], page["error_stage"]) == ("error", "indexing")
    assert page["error_message"] == "Failed to queue indexing: queue down"

    result = await harness.run(site_id, refresh=True)

    assert result["updated"] == 1
    assert [call["file_id"] for call in harness.queue.calls] == [page["id"]]
    assert harness.pages()[_url("a")]["status"] == "pending"
