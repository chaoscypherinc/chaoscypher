# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Shared Constants.

System-wide constants used across features.
"""

INCLUDE_WORKFLOWS_HELP = (
    "Include workflow trigger rows only (no workflow definitions or steps); the importer skips them"
)
"""What a CCX export's ``include_workflows`` option puts in the package, as every surface that
offers it says so (the API's query description, the CLI's ``--workflows`` help). The
``chaoscypher.workflows`` graph is built from trigger rows only and ChaosCypher's own importer
skips it (ccx-format.md § 10); the docs and the web label are pinned to the same fact by
``test_public_docs_guards``."""

# Queue names
SOURCE_ROW_FILTERING_MODE = "balanced"
"""The extraction filtering mode a source row carries when nothing set one: the default the
storage port, the SQLite adapter and the extraction plan all read (one fact, one place; audit
wave 4 found it hard-coded three times)."""

WAITING_SINCE_KEY = "waiting_since"
"""The ``file_info`` key that carries a taken waiter's ``extraction_queued_at`` through its queue
task, so a source that goes back to waiting for the extraction slot keeps its place."""

QUEUE_LLM = "llm"
QUEUE_OPERATIONS = "operations"

# Queue operation types
OP_IMPORT_INDEXING = "import_indexing"
OP_IMPORT_ANALYSIS = "import_analysis"
OP_EXTRACT_CHUNK = "extract_chunk"
OP_FINALIZE_EXTRACTION = "finalize_extraction"
OP_VISION_PAGE = "vision_page"
OP_VISION_FINALIZE = "vision_finalize"
OP_IMPORT_COMMIT = "import_commit"
OP_IMPORT_CCX = "import_ccx"
OP_INDEX_DOCUMENT = "index_document"
OP_EMBED_CHUNKS = "embed_chunks"
# Make an already-committed IMPORTED source searchable: re-embed its chunks
# (CCX bundles carry no chunk vectors) and push node + chunk vectors into the
# search index — without re-running extraction or regressing its committed
# status (the reason OP_EMBED_CHUNKS can't be reused here). LLM-bound (embeds).
OP_INDEX_IMPORTED_SOURCE = "index_imported_source"
# Make a KNOWLEDGE-ONLY import's nodes searchable: re-embed + index the imported
# nodes directly off an id list. Knowledge-only imports (lexicon, CLI) land a
# graph with no source/chunks, so OP_INDEX_IMPORTED_SOURCE doesn't apply. Same
# LLM queue (re-embeds node text).
OP_INDEX_IMPORTED_NODES = "index_imported_nodes"
# URL imports moved to the queue 2026-04-28: the /sources/url route used to
# block its connection on a synchronous WebScraper fetch. Now the route
# enqueues OP_FETCH_URL and returns 202 immediately; the worker fetches and
# feeds the bytes through the standard upload_file pipeline.
OP_FETCH_URL = "fetch_url"
# Site import (spec 2026-10-22): discover a docs site's pages and import or
# refresh each through the fetch_url path, paced by the site's crawl delay.
OP_IMPORT_SITE = "import_site"
OP_REBUILD_SEARCH_INDEXES = "rebuild_search_indexes"
OP_CHAT_BACKGROUND = "chat_background"
# Reset / cleanup operations — moved to queue + 202 per 2026-04-18 decision 3.
# These used to block the API synchronously (could take 30s+ for knowledge-
# base wipes); now they dispatch to a worker handler and return a task id.
OP_RESET_KNOWLEDGE_BASE = "reset_knowledge_base"
OP_RESET_ALL = "reset_all"
OP_GRAPH_CLEANUP = "graph_cleanup"
OP_CLEANUP_ORPHANS = "cleanup_orphans"
OP_BUILD_GRAPH_SNAPSHOT = "build_graph_snapshot"

SYSTEM_TEMPLATE_ID_PREFIX = "system_template_"
"""The id prefix of every shipped entity template (``templates/default_templates.py``)."""


def is_system_template_id(template_id: str | None) -> bool:
    """Whether ``template_id`` is a shipped entity template's (``system_template_*``), owned by no source.

    The workflow and lens templates (:data:`SYSTEM_TEMPLATE_IDS`) are shipped too, but hold
    no entities.
    """
    return bool(template_id) and str(template_id).startswith(SYSTEM_TEMPLATE_ID_PREFIX)


# System template IDs
SYSTEM_TEMPLATE_IDS = [
    "system_workflow",
    "system_workflow_step",
    "system_lens",
]


# -----------------------------------------------------------------------------
# Queue routing — single source of truth for op-name → queue mapping.
#
# Every handler registered via queue_client.register_handlers(queue, {op: fn})
# MUST appear here, and the queue in the call MUST match the value below.
# Enforced by CC044 in scripts/lint_claude_rules.py.
#
# Decision rule: if the handler calls an LLM provider, generates embeddings,
# or otherwise consumes GPU/LLM capacity, it goes on QUEUE_LLM. Everything
# else goes on QUEUE_OPERATIONS. See the queue routing constants and tests.
# -----------------------------------------------------------------------------
OPERATION_QUEUE_ROUTING: dict[str, str] = {
    # QUEUE_LLM — LLM/embedding work, 1 concurrent worker, blocking.
    "chat_completion": QUEUE_LLM,
    "tool_execution": QUEUE_LLM,
    OP_EXTRACT_CHUNK: QUEUE_LLM,
    OP_FINALIZE_EXTRACTION: QUEUE_LLM,
    OP_VISION_PAGE: QUEUE_LLM,
    OP_EMBED_CHUNKS: QUEUE_LLM,
    OP_INDEX_IMPORTED_SOURCE: QUEUE_LLM,
    OP_INDEX_IMPORTED_NODES: QUEUE_LLM,
    OP_CHAT_BACKGROUND: QUEUE_LLM,
    "regenerate_template_embeddings": QUEUE_LLM,
    # QUEUE_OPERATIONS — I/O-bound work, 8 concurrent workers, parallel.
    "bulk_nodes": QUEUE_OPERATIONS,
    "bulk_edges": QUEUE_OPERATIONS,
    "bulk_templates": QUEUE_OPERATIONS,
    "export_graph": QUEUE_OPERATIONS,
    "export_by_sources": QUEUE_OPERATIONS,
    OP_IMPORT_CCX: QUEUE_OPERATIONS,
    OP_IMPORT_COMMIT: QUEUE_OPERATIONS,
    OP_IMPORT_ANALYSIS: QUEUE_OPERATIONS,
    OP_INDEX_DOCUMENT: QUEUE_OPERATIONS,
    OP_FETCH_URL: QUEUE_OPERATIONS,
    OP_IMPORT_SITE: QUEUE_OPERATIONS,
    "lexicon_import": QUEUE_OPERATIONS,
    "execute_workflow": QUEUE_OPERATIONS,
    "execute_step": QUEUE_OPERATIONS,
    "recalculate_quality_scores": QUEUE_OPERATIONS,
    OP_REBUILD_SEARCH_INDEXES: QUEUE_OPERATIONS,
    OP_RESET_KNOWLEDGE_BASE: QUEUE_OPERATIONS,
    OP_RESET_ALL: QUEUE_OPERATIONS,
    OP_GRAPH_CLEANUP: QUEUE_OPERATIONS,
    OP_CLEANUP_ORPHANS: QUEUE_OPERATIONS,
    OP_BUILD_GRAPH_SNAPSHOT: QUEUE_OPERATIONS,
    OP_VISION_FINALIZE: QUEUE_OPERATIONS,
}


# -----------------------------------------------------------------------------
# Retry-on-crash policy — single source of truth for op-name -> retry_on_crash,
# correct in ANY process, including one that never registered a single
# handler.
#
# QueueClient._retry_policy was historically populated only as a side effect
# of register_handlers(), which only Neuron ever calls (see
# chaoscypher_neuron.setup). Cortex holds the same shared queue_client
# singleton and drives POST /queue/reconcile from it, but never registers
# handlers, so QueueClient.get_retry_policy() always answered False in the
# Cortex process — permanently failing every task abandoned by a crashed
# worker regardless of the handler's actual policy (entry 566, fixed
# 2026-08-15). QueueClient.get_retry_policy() now falls back to this table
# for any (queue, operation) it has no in-process registration for.
#
# QueueClient.register_handlers() also validates every incoming HandlerSpec's
# retry_on_crash against this table whenever the operation is present here:
# a contradicting value raises TypeError at registration time, so drift
# between a service's HandlerSpec and this table fails loudly at Neuron
# startup instead of silently corrupting reconcile decisions later.
#
# Decision rule: True only for handlers whose work is safe to re-run —
# idempotent via a DB checkpoint, an id-keyed upsert, or a terminal-status
# guard. See each True handler's own HandlerSpec call site for its specific
# idempotency argument. Every operation in OPERATION_QUEUE_ROUTING must have
# an entry here (enforced by
# test_retry_policy_canonical_table.test_canonical_table_covers_every_routed_operation);
# operations absent from both tables (ad hoc/test op names) keep the safe
# False default.
# -----------------------------------------------------------------------------
OPERATION_RETRY_ON_CRASH: dict[str, bool] = {
    # QUEUE_LLM
    "chat_completion": False,  # user-facing chat turn, not idempotent
    "tool_execution": False,  # LLM tool-call dispatch, not idempotent
    OP_EXTRACT_CHUNK: True,  # row-status guard on both transitions + DB short-circuit
    OP_FINALIZE_EXTRACTION: True,  # status short-circuit makes re-running safe
    OP_VISION_PAGE: True,  # row-status guard + single-terminal-observation guarantee
    OP_EMBED_CHUNKS: True,  # embedded_at checkpoint
    OP_INDEX_IMPORTED_SOURCE: True,  # embedded_at checkpoint + id-keyed vector upserts
    OP_INDEX_IMPORTED_NODES: True,  # right-dim-vector skip + id-keyed upserts
    OP_CHAT_BACKGROUND: False,  # not idempotent
    "regenerate_template_embeddings": False,  # not idempotent
    # QUEUE_OPERATIONS
    "bulk_nodes": False,  # bare-callable registration; no idempotency guard declared
    "bulk_edges": False,  # bare-callable registration; no idempotency guard declared
    "bulk_templates": False,  # bare-callable registration; no idempotency guard declared
    "export_graph": True,  # pure read, no database writes or side effects
    "export_by_sources": True,  # pure read, no database writes or side effects
    OP_IMPORT_CCX: False,  # bare-callable registration; no idempotency guard declared
    OP_IMPORT_COMMIT: True,  # resumable commit pipeline
    OP_IMPORT_ANALYSIS: True,  # resumable analysis pipeline
    OP_INDEX_DOCUMENT: True,  # resumable indexing pipeline
    "lexicon_import": False,  # bare-callable registration; no idempotency guard declared
    OP_FETCH_URL: False,  # bare-callable registration; no idempotency guard declared
    OP_IMPORT_SITE: False,  # the site is failed at startup; its refresh resumes from the cursor
    "execute_workflow": True,  # terminal rows skip; a crashed RUNNING row is failed, not replayed
    "execute_step": True,  # stateless step handler, safe to re-run
    "recalculate_quality_scores": False,  # bare-callable registration; no idempotency guard declared
    OP_REBUILD_SEARCH_INDEXES: False,  # bare-callable registration; no idempotency guard declared
    OP_RESET_KNOWLEDGE_BASE: False,  # bare-callable registration; no idempotency guard declared
    OP_RESET_ALL: False,  # bare-callable registration; no idempotency guard declared
    OP_GRAPH_CLEANUP: False,  # bare-callable registration; no idempotency guard declared
    OP_CLEANUP_ORPHANS: False,  # bare-callable registration; no idempotency guard declared
    OP_BUILD_GRAPH_SNAPSHOT: False,  # bare-callable registration; no idempotency guard declared
    OP_VISION_FINALIZE: True,  # aggregation + terminal state transition only
}


# -----------------------------------------------------------------------------
# What a caller may enqueue through POST /queue/tasks.
#
# Every other operation is internal: its payload is written by our own code
# (a pipeline step, an import, a tool call, a reset with its own confirmation),
# so its handler trusts it: a file path, an address, a row id. An operation
# belongs here only when any payload is safe: no path, no address, no code,
# nothing destroyed that the data does not already call for.
# -----------------------------------------------------------------------------
CALLER_OPERATIONS: frozenset[str] = frozenset(
    {
        "export_graph",
        "export_by_sources",
        "recalculate_quality_scores",
        "regenerate_template_embeddings",
        OP_REBUILD_SEARCH_INDEXES,
        OP_CLEANUP_ORPHANS,
    }
)


SOURCE_FETCH_LIMIT = 100_000
"""Bulk ceiling for a read that wants every source of a database.

``list_files`` declares ``limit: int = 100`` and applies it as a SQL LIMIT, so an
omitted argument silently returns only the newest 100 sources. Every caller that
filters or aggregates the whole source set (quality reports, ``source confirm
--all``, the ``source add --resume`` picker) passes this instead. Sized like the
other internal bulk-fetch ceilings (the source table is orders of magnitude
smaller than the chunk table they bound).
"""


# ============================================================================
# LLM providers
# ============================================================================

# The real OpenAI endpoint; anything else is an OpenAI-compatible server.
OPENAI_BASE_URL = "https://api.openai.com/v1"

# Anthropic's API host, where a key is checked.
ANTHROPIC_API_BASE = "https://api.anthropic.com"

# Google's Gemini API host, for chat keys and embeddings alike.
GEMINI_API_BASE = "https://generativelanguage.googleapis.com"
