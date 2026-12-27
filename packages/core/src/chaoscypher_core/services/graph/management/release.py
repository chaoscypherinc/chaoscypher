# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Release a source from the graph and rebuild what it leaves behind (#795, spec 2026-10-17 D3/D5).

Every path that takes a source out of the graph (single delete, re-commit
cleanup, force re-extract) calls :func:`release_source_graph` inside its own
transaction, then :func:`refresh_released_graph` (or its adapter forms
:func:`refresh_after_release` / :func:`refresh_after_release_sync`) once that
transaction has committed. The reset paths release every source at once
(``release_all_sources``) and leave no survivor to rebuild.

The release (``GraphRepositoryProtocol.release_source``) takes the source's
memberships and deletes what no source attests any more. A survivor, a node or
edge another source still attests, is then rebuilt from the readings its
remaining members wrote (:func:`~chaoscypher_core.services.graph.resolution.apply.member_readings`):
the survivor ranking (``plan._keep``) picks the reading whose label it keeps,
the others fold into it through the merge's own fold
(:func:`~chaoscypher_core.services.graph.resolution.apply.fold_members`), and
its home ``source_id`` becomes that reading's source. An edge folds its readings
with ``merge_edge_properties`` and is homed at its lowest remaining member
(:func:`rebuild_from_members`, which a commit also runs on the reused rows its
source attests again). What a person changed on a survivor is laid over the fold
(``resolution.person_edits``): those fields stay, the others follow the sources.
The release and the rebuild join the caller's transaction: they are the integrity
guarantee.

Everything else runs after the commit, in :func:`refresh_released_graph`:
``resolve_graph`` scoped to the rebuilt nodes and the ends of the surviving
edges, so alias drops, flags and merges apply to them again (it loads and
plans the whole graph, so it may not hold the writer lock; each merge takes
it for its own read and write), the search-index cleanup and the
re-embedding (an awaited provider call). They are best-effort and logged, as
the post-commit identity pass is, and cover only the rows ``ReleasedRows``
names (``deleted_node_ids``, ``stale_node_ids``, ``resolve_node_ids``).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import AsyncIterator, Callable, Iterable
from typing import TYPE_CHECKING, Any, cast

import structlog

from chaoscypher_core.models import EdgeUpdate, NodeUpdate
from chaoscypher_core.services.embedding_skips import SkippedText, embed_readable, tell_skipped
from chaoscypher_core.services.events import event_bus
from chaoscypher_core.services.graph.memory.supersession import edge_valid_from
from chaoscypher_core.services.graph.resolution.apply import (
    ResolutionReport,
    distinct_readings,
    edge_as_sources_say,
    fold_members,
    member_readings,
    resolve_graph,
)
from chaoscypher_core.services.graph.resolution.person_edits import lay_over
from chaoscypher_core.services.graph.resolution.plan import _keep
from chaoscypher_core.services.sources.engine.deduplication.embedding_generator import (
    node_embedding_text,
)
from chaoscypher_core.services.sources.engine.deduplication.name_identity import (
    DEFAULT_NAME_CONVENTIONS,
)


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
    from chaoscypher_core.adapters.sqlite.repos import GraphRepository, SearchRepository
    from chaoscypher_core.models import Node, ReleasedRows
    from chaoscypher_core.ports.embedding import EmbeddingProviderProtocol
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol
    from chaoscypher_core.ports.search import SearchRepositoryProtocol
    from chaoscypher_core.ports.storage_sources import SourceStorageProtocol
    from chaoscypher_core.services.sources.engine.deduplication.name_identity import (
        NameConventions,
    )
    from chaoscypher_core.settings import EngineSettings


logger = structlog.get_logger(__name__)


# ---- The graph's naming conventions (shared with the post-commit identity pass) ----


def graph_source_ids(repo: GraphRepositoryProtocol) -> set[str]:
    """Every source that attests a node of the graph (``member_source_ids``).

    Read off the membership table's ``source_id`` index in one ``SELECT
    DISTINCT``. Until #795 this paged every node for its home
    ``source_id``: inside a release's transaction it held the writer lock
    across a whole-graph read, and it missed a source that attests merged
    nodes only.
    """
    return repo.member_source_ids()


def graph_packs(
    repo: GraphRepositoryProtocol,
    sources: SourceStorageProtocol,
    database_name: str,
    *,
    include: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> tuple[str, ...]:
    """The union of the packs the graph's sources extracted with, sorted.

    ``domain_resolver.sources_packs`` over the source row of every source with
    a node in the graph, plus ``include`` and less ``exclude``: what the
    identity pass and retrieval's name matcher read names by
    (``domain_resolver.conventions_of_packs``).
    """
    from chaoscypher_core.services.sources.engine.extraction.domain_resolver import (
        sources_packs,
    )

    ids = (graph_source_ids(repo) | set(include)) - set(exclude)
    return sources_packs(sources.get_source_pack_rows(sorted(ids), database_name))


def graph_conventions(
    repo: GraphRepositoryProtocol,
    sources: SourceStorageProtocol,
    database_name: str,
    settings: EngineSettings | None = None,
    *,
    include: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> NameConventions:
    """The naming conventions the graph's sources read by: :func:`graph_packs`' tables over the floor's.

    When the packs' tables cannot be read, the universal ones, logged: a rebuild runs
    inside a delete's or an import's transaction, which must not fail for it.
    """
    from chaoscypher_core.services.sources.engine.extraction.domain_resolver import (
        conventions_of_packs,
    )

    packs = graph_packs(repo, sources, database_name, include=include, exclude=exclude)
    conventions = conventions_of_packs(packs, settings, database_name=database_name)
    if conventions is None:
        logger.warning("graph_conventions_packs_unreadable", packs=list(packs))
        return DEFAULT_NAME_CONVENTIONS
    return conventions


# ---- The rebuild ----


@dataclasses.dataclass(frozen=True)
class _NodeRebuild:
    """One node's rebuild: whether it changed, and the home source and type it now has."""

    changed: bool
    home: str | None
    entity_type: str | None


@dataclasses.dataclass(frozen=True)
class _NodeSaid:
    """A node as its member sources wrote it: its home among them, and its text."""

    home: str
    label: str
    properties: dict[str, Any]
    entity_type: str | None


def _node_as_sources_say(
    repo: GraphRepositoryProtocol, node: Node, conventions: Callable[[], NameConventions | None]
) -> _NodeSaid | None:
    """Fold a node's readings into one text; None when no source has one, or none can be ranked.

    The readings are taken once per content (``distinct_readings``): sources
    that wrote the same thing are one reading, so nothing folds into itself,
    and the row's current home keeps it when it holds that content. One
    reading left is the node as that source wrote it, with no fold. With
    several, the survivor ranking picks the reading whose label the node keeps
    and the others fold into it. A reading's support is the number of sources
    that wrote it, so the name more remaining readings write ranks higher; a
    reading's own edges are not kept apart once merged, so degree plays no part.
    ``conventions`` is asked for only when there is something to rank; None from it is
    "not known here", and so is the fold.
    """
    readings = distinct_readings(member_readings(repo.node_members(node.id)), prefer=node.source_id)
    if not readings:
        return None
    keys = [str(i) for i in range(len(readings))]
    by_key = {k: record for k, (_, record, _n) in zip(keys, readings, strict=True)}
    support = {k: n for k, (_, _r, n) in zip(keys, readings, strict=True)}
    chosen = keys[0]
    if len(keys) > 1:
        read_by = conventions()
        if read_by is None:
            return None
        chosen = _keep(keys, by_key, support, read_by)
    home, survivor, _support = readings[int(chosen)]
    others = [by_key[k] for k in keys if k != chosen]
    return _NodeSaid(
        home=home,
        label=str(survivor.get("label") or node.label),
        properties=fold_members(survivor, others, set())
        if others
        else dict(survivor.get("properties") or {}),
        entity_type=str(survivor.get("type") or "") or node.entity_type,
    )


def _rebuild_node(
    repo: GraphRepositoryProtocol, node_id: str, conventions: NameConventions
) -> _NodeRebuild:
    """Rebuild one survivor from its remaining readings, with what a person changed over them."""
    node = repo.get_node(node_id, include_embedding=False)
    # a node a person made keeps its own text and home, whoever attests it
    said = (
        None
        if node is None or node.person_made
        else _node_as_sources_say(repo, node, lambda: conventions)
    )
    if node is None or said is None:
        return _NodeRebuild(changed=False, home=None, entity_type=None)
    now = (node.label, dict(node.properties or {}))
    text = lay_over(repo.node_person_edits(node_id), said.label, said.properties)
    changed = text != now
    if changed:
        written = repo.update_node(node_id, NodeUpdate(label=text[0], properties=text[1]))
        # the repository takes a stale orphan flag off again: then nothing changed
        changed = written is None or (written.label, dict(written.properties or {})) != now
    return _NodeRebuild(
        changed=changed or said.entity_type != node.entity_type,
        home=said.home,
        entity_type=said.entity_type,
    )


def node_text_of_sources(
    repo: GraphRepositoryProtocol,
    node_id: str,
    conventions: Callable[[], NameConventions | None],
) -> tuple[str, dict[str, Any]] | None:
    """What a node a person has edited would read as without their edits, for setting one back.

    None when there is nothing to set back to: no edits, no reading, or a node a person made.
    """
    node = repo.get_node(node_id, include_embedding=False)
    if node is None or node.person_made or not repo.node_person_edits(node_id):
        return None
    said = _node_as_sources_say(repo, node, conventions)
    return None if said is None else (said.label, said.properties)


def edge_text_of_sources(
    repo: GraphRepositoryProtocol, edge_id: str
) -> tuple[str, dict[str, Any]] | None:
    """:func:`node_text_of_sources` for an edge."""
    edge = repo.get_edge(edge_id)
    if edge is None or edge.person_made or not repo.edge_person_edits(edge_id):
        return None
    said = edge_as_sources_say(repo, edge)
    return None if said is None else said[1:]


def _rebuild_edge(repo: GraphRepositoryProtocol, edge_id: str) -> tuple[str, str, str] | None:
    """Rebuild one surviving edge from its remaining readings: its new home and its endpoints."""
    edge = repo.get_edge(edge_id)
    if edge is None or edge.person_made:  # an edge a person made keeps its own text
        return None
    said = edge_as_sources_say(repo, edge)
    if said is None:
        return None
    home, _label, props = said
    _, props = lay_over(repo.edge_person_edits(edge_id), edge.label, props)
    if props != dict(edge.properties or {}):
        repo.update_edge(edge_id, EdgeUpdate(properties=props))
    valid_from = edge_valid_from(repo, edge_id)
    if valid_from != edge.valid_from:
        repo.set_edge_validity(
            edge_id,
            valid_from=valid_from,
            valid_to=edge.valid_to,
            closed_by_source_id=edge.closed_by_source_id,
        )
    return home, edge.source_node_id, edge.target_node_id


@dataclasses.dataclass(frozen=True)
class Rebuilt:
    """What :func:`rebuild_from_members` changed: the nodes whose text changed, and edge ends."""

    changed_node_ids: frozenset[str]
    endpoint_ids: frozenset[str]

    @property
    def resolve_node_ids(self) -> frozenset[str]:
        """The scope the identity resolution runs over after: the changed nodes and edge ends."""
        return self.changed_node_ids | self.endpoint_ids


def rebuild_from_members(
    repo: GraphRepositoryProtocol,
    node_ids: Iterable[str],
    edge_ids: Iterable[str],
    conventions: NameConventions,
) -> Rebuilt:
    """Rebuild each node and edge from the readings its members wrote, and re-home it.

    The one rebuild both a release (the survivors that lost a member) and a
    commit (the reused rows the committing source attests again,
    ``upsert_nodes_batch(reattested=)``) run, so a row's content is always the
    fold of its members' readings, whichever way the membership changed. A
    node is re-homed to the chosen reading's source with that reading's
    entity type (``rehome``, which also moves it to that source's template of
    the same name when there is one); an edge to its lowest member. Joins the
    caller's transaction: nothing here commits.
    """
    changed: set[str] = set()
    node_homes: dict[str, str] = {}
    entity_types: dict[str, str] = {}
    for node_id in sorted(set(node_ids)):
        rebuilt = _rebuild_node(repo, node_id, conventions)
        if rebuilt.changed:
            changed.add(node_id)
        if rebuilt.home is not None:
            node_homes[node_id] = rebuilt.home
        if rebuilt.entity_type:
            entity_types[node_id] = rebuilt.entity_type
    edge_homes: dict[str, str] = {}
    endpoints: set[str] = set()
    for edge_id in sorted(set(edge_ids)):
        rebuilt_edge = _rebuild_edge(repo, edge_id)
        if rebuilt_edge is not None:
            edge_homes[edge_id] = rebuilt_edge[0]
            endpoints.update(rebuilt_edge[1:])
    repo.rehome(node_homes, edge_homes, entity_types=entity_types)
    return Rebuilt(changed_node_ids=frozenset(changed), endpoint_ids=frozenset(endpoints))


def release_source_graph(
    repo: GraphRepositoryProtocol,
    source_id: str,
    *,
    sources: SourceStorageProtocol,
    database_name: str,
    settings: EngineSettings | None = None,
) -> ReleasedRows:
    """Release ``source_id`` from the graph and rebuild every survivor from its remaining members.

    See the module docstring. ``repo`` must be the caller's transaction
    repository (``get_transaction_graph_repository``): nothing here commits.
    The naming conventions are the graph's remaining sources' (:func:`graph_conventions`
    less ``source_id``, under ``settings``), read only when something survived.
    Survivors are rebuilt and re-homed by :func:`rebuild_from_members`.

    The scoped identity resolution over the rebuilt nodes and both ends of
    every surviving edge is not run here: it loads and plans the whole graph,
    and the release runs inside the caller's write transaction. The returned
    rows carry its scope and conventions (``resolve_node_ids``,
    ``conventions``) for :func:`refresh_released_graph`, which runs it after
    the commit as the post-commit identity pass does (#795). The fold and
    the re-home, the integrity guarantee, stay in the transaction. With
    ``graph.resolve_identities`` off there is no scope to carry: a release
    merges nothing, as a commit does not.

    Returns:
        The release's rows. ``stale_node_ids`` are the nodes whose text changed.
    """
    released = repo.release_source(source_id)
    if not (released.touched_node_ids or released.touched_edge_ids):
        return released
    conventions = graph_conventions(repo, sources, database_name, settings, exclude=[source_id])
    rebuilt = rebuild_from_members(
        repo, released.touched_node_ids, released.touched_edge_ids, conventions
    )
    logger.info(
        "source_graph_released",
        source_id=source_id,
        nodes_deleted=len(released.deleted_node_ids),
        nodes_rebuilt=len(rebuilt.changed_node_ids),
        edges_touched=len(released.touched_edge_ids),
    )
    resolving = settings is None or settings.graph.resolve_identities
    return dataclasses.replace(
        released,
        stale_node_ids=rebuilt.changed_node_ids,
        resolve_node_ids=rebuilt.resolve_node_ids if resolving else frozenset(),
        conventions=conventions,
    )


# ---- After the commit ----


async def reembed_nodes(
    repo: GraphRepositoryProtocol,
    node_ids: Iterable[str],
    provider: EmbeddingProviderProtocol,
    *,
    search: SearchRepositoryProtocol | None = None,
    skipped: list[SkippedText] | None = None,
) -> int:
    """Re-embed each node as it reads now (:func:`node_embedding_text`); the number embedded.

    The one re-embed the post-commit identity pass and :func:`refresh_released_graph`
    share. Nodes are read again by id, so a caller holding an older copy never
    embeds its old text; an id no longer in the graph is skipped. The vectors
    land on ``graph_nodes.embedding`` and, with ``search``, in the search
    index's node rows (full-text and vector, ``index_nodes_batch``).

    A node whose text is longer than the model may read loses its old vector, which is of
    another text, and the others go on. It goes into ``skipped``; left out, the person is
    told here (:func:`tell_skipped`).
    """
    ids = list(dict.fromkeys(node_ids))
    nodes = [n for n in (repo.get_node(i, include_embedding=False) for i in ids) if n]
    if not nodes:
        return 0
    texts = [node_embedding_text(n) for n in nodes]
    vectors, refused = await embed_readable(provider, texts)
    embedded = {
        node.id: vector
        for i, (node, vector) in enumerate(zip(nodes, vectors, strict=True))
        if i not in refused
    }
    repo.update_node_embeddings_batch(embedded)
    if refused:
        too_long = [
            SkippedText.of("node", nodes[i].id, nodes[i].label, texts[i], reason)
            for i, reason in refused.items()
        ]
        _clear_stale_vectors(repo, [row.id for row in too_long], search)
        if skipped is None:
            tell_skipped(too_long)
        else:
            skipped.extend(too_long)
    if search is not None:
        search.index_nodes_batch(
            [n for n in (repo.get_node(i, include_embedding=True) for i in ids) if n]
        )
    return len(embedded)


async def refresh_node_search(
    repo: GraphRepositoryProtocol,
    node_ids: Iterable[str],
    provider: EmbeddingProviderProtocol | None,
    *,
    search: SearchRepositoryProtocol | None,
) -> int:
    """Bring each node's vector and search rows up to date with the node as it reads now; the number re-embedded.

    The one step the post-commit identity pass and :func:`refresh_released_graph`
    share after they change nodes. With a provider it is :func:`reembed_nodes`.
    With None (vector search off) nothing is embedded: each node's search rows
    are rewritten from the node as it reads now (``index_nodes_batch``), so the
    keyword index follows, and 0 is returned. Keyword-only is a configured mode,
    so it logs at info.

    A node that gets no new vector, with None or because embedding failed twice,
    has its old one cleared, stored and in the search index: it is of the node's old
    text (a forgotten source's words, after a release), and only a node with no
    vector is embedded by ``rebuild-search --embed-missing``. The keyword rows are
    written all the same, then the error is raised on. One whose text is too long for the
    model loses its old vector too, and the person is told; that is no error. A failed
    index write clears nothing: the new vectors are stored.
    """
    ids = list(dict.fromkeys(node_ids))
    embedded = 0
    skipped: list[SkippedText] = []
    error: Exception | None = None
    if provider is not None:
        try:
            embedded = await _embed_with_one_retry(repo, ids, provider, skipped)
        except Exception as exc:  # raised below, once the keyword rows are written
            error = exc
    stale = provider is None or error is not None
    cleared = _clear_stale_vectors(repo, ids, search) if stale else True
    if skipped and error is None:  # stored they are cleared: now in the index
        cleared = _clear_stale_vectors(repo, [row.id for row in skipped], search)
        tell_skipped(skipped)
    if error is not None or not cleared:
        tell_not_embedded(len(ids) if stale else len(skipped), old_vectors_left=not cleared)
    if search is not None and ids:
        try:
            # On the graph's session: without one the search repository logs a failure
            # and returns as if it had written.
            with repo.write_locked():
                nodes = (repo.get_node(i, include_embedding=not stale) for i in ids)
                search.index_nodes_batch([n for n in nodes if n], session=repo.session)
        except Exception:
            logger.warning(
                "changed_nodes_not_indexed",
                nodes=len(ids),
                hint="run `chaoscypher source rebuild-search`",
            )
            if error is None:
                raise
    if error is not None:
        raise error
    if provider is None:
        logger.info("nodes_reindexed_for_keywords_only", nodes=len(ids))
    return embedded


async def _embed_with_one_retry(
    repo: GraphRepositoryProtocol,
    node_ids: list[str],
    provider: EmbeddingProviderProtocol,
    skipped: list[SkippedText],
) -> int:
    """Embed the nodes and store their vectors, trying a second time when the first fails."""
    try:
        return await reembed_nodes(repo, node_ids, provider, skipped=skipped)
    except Exception as exc:
        skipped.clear()
        logger.info("node_reembed_retried", nodes=len(node_ids), error_type=type(exc).__name__)
        return await reembed_nodes(repo, node_ids, provider, skipped=skipped)


def tell_not_embedded(nodes: int, *, old_vectors_left: bool = False) -> None:
    """Tell the person that changed entities have no vector, and the command that gives them one.

    One warning (the CLI prints it) and one event (the app shows it). With
    ``old_vectors_left`` both say that search still answers by the earlier text.
    """
    command = "chaoscypher source rebuild-search --embed-missing"
    logger.warning(
        "changed_nodes_not_embedded",
        nodes=nodes,
        old_vectors_left=old_vectors_left,
        hint=f"run `{command}`",
    )
    them = "it" if nodes == 1 else "them"
    effect = (
        f"and the old vectors could not be removed, so search by meaning still finds {them} "
        "by the earlier text"
        if old_vectors_left
        else f"so search by meaning may miss {them}"
    )
    event_bus.emit(
        "task_failed",
        action=(
            f"{nodes} changed {'entity' if nodes == 1 else 'entities'} could not be embedded, "
            f"{effect}. When the embedding model works again, run: {command}"
        ),
        source="worker",
        details={"nodes": nodes, "old_vectors_left": old_vectors_left},
    )


def _clear_stale_vectors(
    repo: GraphRepositoryProtocol, node_ids: list[str], search: SearchRepositoryProtocol | None
) -> bool:
    """Clear the vectors of nodes whose text changed, stored and in the search index.

    Each on its own: a failure of one is logged, never raised, and leaves the other done.

    Returns:
        False when an old vector may be left.
    """
    done = True
    try:
        cleared = repo.clear_node_embeddings(node_ids)
        logger.info("stale_node_vectors_cleared", nodes=cleared)
    except Exception:
        logger.exception("stale_node_vectors_not_cleared", nodes=len(node_ids))
        done = False
    if search is not None and node_ids:
        try:
            with repo.write_locked():
                search.remove_embeddings_batch(node_ids, "node", session=repo.session)
        except Exception:
            logger.exception("stale_search_vectors_not_removed", nodes=len(node_ids))
            done = False
    return done


@dataclasses.dataclass(frozen=True)
class LazyEmbedder:
    """An embedding provider the post-release refresh builds only when something went stale.

    ``build`` makes (or hands over) the provider, or answers None when vector
    search is off (the keyword-only refresh); a failure there (a cloud
    provider with no API key) is the refresh's logged, non-fatal failure,
    never the caller's. ``owned`` says the provider was built for this
    refresh alone: it is closed (``aclose``) once the refresh is done. A
    caller lending its long-lived provider (the CLI's) passes ``owned=False``.
    """

    build: Callable[[], EmbeddingProviderProtocol | None]
    owned: bool


type Embedder = EmbeddingProviderProtocol | LazyEmbedder | None
"""What a refresh re-embeds with: a provider, one built on demand, or none."""


async def _close(provider: Any) -> None:
    """Close an embedding provider built for the refresh; a failure is logged, never raised."""
    close = getattr(provider, "aclose", None)
    if close is None:
        return
    try:
        await close()
    except Exception:
        logger.exception("released_graph_embedder_close_failed_non_fatal")


@contextlib.asynccontextmanager
async def _opened(
    embedder: Embedder, *, unavailable: Callable[[], None] | None = None
) -> AsyncIterator[EmbeddingProviderProtocol | None]:
    """The provider behind ``embedder``, closed after when it is ``owned``.

    None when it does not build: that is logged, and ``unavailable`` is called.
    """
    if not isinstance(embedder, LazyEmbedder):
        yield embedder
        return
    provider: EmbeddingProviderProtocol | None = None
    try:
        provider = embedder.build()
    except Exception:
        logger.exception("released_graph_embedder_unavailable_non_fatal")
        if unavailable is not None:
            unavailable()
    try:
        yield provider
    finally:
        if embedder.owned:
            await _close(provider)


def _resolve_released(
    repo: GraphRepositoryProtocol,
    released: ReleasedRows,
    search: SearchRepositoryProtocol | None,
) -> tuple[set[str], set[str]]:
    """The release's scoped identity resolution: (nodes merged away, nodes whose text it changed).

    ``resolve_graph`` over ``released.resolve_node_ids`` under
    ``released.conventions``, outside any transaction: each merge group takes
    the writer lock only for its own read and write (``write_locked``, in
    ``_apply_merges``) and commits on its own. Best-effort, logged: the
    release stands. On a failure partway the sets name the units that
    committed before it (``resolve_graph(report=)``), so the merged-away
    nodes of those groups still leave the index and their kept nodes are
    still re-embedded; until the #795 follow-up a failure returned nothing.
    """
    if not released.resolve_node_ids or released.conventions is None:
        return set(), set()
    report = ResolutionReport()
    try:
        resolve_graph(
            repo,
            conventions=released.conventions,
            search=search,
            scope=released.resolve_node_ids,
            report=report,
        )
    except Exception:
        logger.exception(
            "released_graph_resolution_failed_non_fatal",
            nodes=len(released.resolve_node_ids),
            committed_merges=len(report.removed_node_ids),
        )
    else:
        logger.info(
            "released_graph_resolved",
            nodes_merged=len(report.removed_node_ids),
            aliases_dropped=len(report.aliases_dropped),
            flagged=report.flagged,
        )
    return set(report.removed_node_ids), set(report.changed_node_ids)


async def refresh_released_graph(
    repo: GraphRepositoryProtocol,
    released: ReleasedRows,
    *,
    embedder: Embedder,
    search: SearchRepositoryProtocol | None,
) -> None:
    """After the release's transaction commits: resolution, search index and embeddings follow the graph.

    The one post-release step every release path runs (a guard in
    ``test_ci_config_guards.py`` holds each caller of a release to it):

    * the scoped identity resolution the release left for after the commit
      (:func:`_resolve_released`: alias drops, flags and merges over the
      rebuilt nodes and the ends of the surviving edges);
    * the deleted nodes' search rows go (``delete_nodes_batch``); the
      resolution's own index step (``apply_resolution(search=)``) takes the
      rows of the nodes it merged away and rewrites the full-text rows of the
      nodes it changed, and no other row;
    * every stale node goes through :func:`refresh_node_search`: re-embedded
      and its search rows rewritten from the node as it reads now, or, with
      no embedding provider (none given, a :class:`LazyEmbedder` that builds
      None because vector search is off, or one that fails to build), its
      search rows rewritten for keywords only.

    A :class:`LazyEmbedder` is built only when a node went stale, and closed
    after when it is ``owned``. Only the rows named in ``released`` (and the
    resolution's) are touched, never the whole index. Best-effort: a failure
    is logged, never raised; the release stands.
    """
    merged_away, resolved = _resolve_released(repo, released, search)
    deleted = sorted(released.deleted_node_ids)
    stale = sorted((released.stale_node_ids | resolved) - merged_away)
    if search is not None and deleted:
        try:
            search.delete_nodes_batch(deleted)
        except Exception:
            logger.exception("released_graph_search_cleanup_failed_non_fatal", nodes=len(deleted))
    if not stale:
        return
    async with _opened(embedder, unavailable=lambda: tell_not_embedded(len(stale))) as provider:
        try:
            await refresh_node_search(repo, stale, provider, search=search)
        except Exception:
            logger.exception("released_graph_refresh_failed_non_fatal", nodes=len(stale))


async def _embed_put_back_templates(
    repo: GraphRepository,
    template_ids: Iterable[str],
    *,
    embedder: Embedder,
    search: SearchRepositoryProtocol | None,
) -> None:
    """Give the types a source's delete put back their vector and search row; best-effort, logged.

    On the spot, with the refresh's own provider, not through the queue: the command line
    has none. With vector search off there is nothing to give.
    """
    from chaoscypher_core.services.graph.management.embedding import (
        TemplateEmbeddingService,
        embed_template,
    )

    ids = sorted(template_ids)
    if search is None or not ids:
        return
    async with _opened(embedder) as provider:
        if provider is None:
            return
        embeddings = TemplateEmbeddingService(provider)
        for template_id in ids:
            try:
                template = repo.get_template(template_id)
                if template is not None:
                    await embed_template(
                        template,
                        embeddings,
                        graph=repo,
                        search=cast("SearchRepository", search),
                    )
            except Exception:
                logger.exception(
                    "put_back_template_embedding_failed_non_fatal", template_id=template_id
                )


async def refresh_after_release(
    storage_adapter: SqliteAdapter,
    database_name: str,
    released: ReleasedRows,
    *,
    embedder: Embedder,
    search: SearchRepositoryProtocol | None,
) -> tuple[str, ...]:
    """:func:`refresh_released_graph` on the graph behind ``storage_adapter``: for the delete and re-extract callers.

    Then the types a delete put back get their vector (``put_back_template_ids``).
    After a memory's delete it then clears the memory's words from the search index and the
    log, also when the refresh is cancelled: last, since the refresh rewrites rows that held
    them. Without a ``search`` the next open of the index does it.

    Returns:
        The places that could not be cleared (``SearchRepositoryProtocol.erase_deleted_text``).
    """
    from chaoscypher_core.repo_factories import get_transaction_graph_repository

    left: tuple[str, ...] = ()
    repo = get_transaction_graph_repository(storage_adapter, database_name)
    try:
        await refresh_released_graph(repo, released, embedder=embedder, search=search)
        await _embed_put_back_templates(
            repo,
            released.put_back_template_ids,
            embedder=embedder,
            search=search,
        )
    finally:
        if search is not None and search.erase_owed:
            left = await asyncio.shield(asyncio.to_thread(search.erase_deleted_text))
    return left


def refresh_after_release_sync(
    storage_adapter: SqliteAdapter,
    database_name: str,
    released: ReleasedRows,
    *,
    embedder: Embedder,
    search: SearchRepositoryProtocol | None,
) -> None:
    """:func:`refresh_after_release` for a one-shot sync caller (a worker thread, a CLI command).

    Runs on a fresh event loop, closed after: a caller that keeps an event
    loop of its own for its providers (the CLI's processing service) runs
    :func:`refresh_after_release` on that loop instead, since a cached async
    client used on a closed loop fails. When this thread already runs a loop,
    the refresh runs on a helper thread under a copy of the caller's context,
    so the adapter's task-bound session (``session_scope``) is the caller's.
    """
    import concurrent.futures
    import contextvars

    def run() -> None:
        asyncio.run(
            refresh_after_release(
                storage_adapter, database_name, released, embedder=embedder, search=search
            )
        )

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        run()
        return
    context = contextvars.copy_context()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(context.run, run).result()


__all__ = [
    "Embedder",
    "LazyEmbedder",
    "Rebuilt",
    "edge_text_of_sources",
    "graph_conventions",
    "graph_packs",
    "graph_source_ids",
    "node_text_of_sources",
    "rebuild_from_members",
    "reembed_nodes",
    "refresh_after_release",
    "refresh_after_release_sync",
    "refresh_node_search",
    "refresh_released_graph",
    "release_source_graph",
    "tell_not_embedded",
]
