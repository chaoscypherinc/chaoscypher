// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * TanStack Query hooks backing the ChunksTab on the Source detail page.
 *
 * Migrated from raw fetch+useState+useEffect. Four reads:
 *
 *   - `useSourceChunks(sourceId, page, pageSize)` — the paginated chunk
 *     list (`['source', sourceId, 'chunks', page, pageSize]`). Each page
 *     is its own cache entry so paginating back and forth is instant.
 *   - `useGroupTasks(sourceId)` — the extraction tasks, one per chunk
 *     group: which groups have an OUTPUT to show.
 *   - `useChunkOutputFeeds(sourceId)` — every entity and relationship of
 *     the source, which an open OUTPUT view filters by `chunk_index`.
 *     Large: only an open OUTPUT view may mount it.
 *   - `useResolveHighlightChunkPage(sourceId, highlightChunkId, pageSize)`
 *     — resolves a deep-linked chunk id to the page it lives on so the
 *     list opens on the right page. Returns `{ page, resolved }`.
 *
 * Keys live under `['source', sourceId, …]` so any source-scoped
 * mutation that invalidates the parent key cascades to them.
 */

import { useQuery } from '@tanstack/react-query';

import { sourcesApi } from '../../../services/api/sources';
import type {
  SourceChunk,
  SourceChunkListResponse,
  ExtractedEntity,
  InferredRelationship,
  ExtractionTask,
} from '../../../types';

// ========================================
// Query keys (module-local — exporting trips knip)
// ========================================

const sourceChunksQueryKey = (sourceId: string, page: number, pageSize: number) =>
  ['source', sourceId, 'chunks', page, pageSize] as const;

const chunkOutputFeedsQueryKey = (sourceId: string) =>
  ['source', sourceId, 'chunk-output-feeds'] as const;

const groupTasksQueryKey = (sourceId: string) => ['source', sourceId, 'group-tasks'] as const;

const highlightChunkPageQueryKey = (sourceId: string, chunkId: string) =>
  ['source', sourceId, 'highlight-chunk-page', chunkId] as const;

// ========================================
// Chunk list
// ========================================

export interface UseSourceChunksResult {
  chunks: SourceChunk[];
  total: number;
  isLoading: boolean;
  error: unknown;
}

/**
 * Paginated chunk list for a source. `enabled` lets the caller defer the
 * fetch until the initial highlight page has been resolved (otherwise it
 * would fetch page 1 and then immediately re-fetch the resolved page).
 */
export function useSourceChunks(
  sourceId: string,
  page: number,
  pageSize: number,
  enabled: boolean = true,
): UseSourceChunksResult {
  const query = useQuery<SourceChunkListResponse>({
    queryKey: sourceChunksQueryKey(sourceId, page, pageSize),
    queryFn: () => sourcesApi.getChunks(sourceId, { page, page_size: pageSize }),
    enabled,
  });

  return {
    chunks: query.data?.data ?? [],
    total: query.data?.pagination.total ?? 0,
    isLoading: query.isLoading,
    error: query.error,
  };
}

// ========================================
// Extraction tasks, and the OUTPUT-view feeds (entities + relationships)
// ========================================

export interface ChunkOutputFeeds {
  entities: ExtractedEntity[];
  relationships: InferredRelationship[];
}

// Rows requested per feed page. The backend clamps to its configured
// max_page_size, so the effective page may be smaller — has_next paging
// below absorbs the difference.
const FEED_PAGE_SIZE = 1000;
// Backstop against a server that keeps reporting more pages. 20 pages at
// 1000 rows is far beyond what the OUTPUT view can usefully render.
const MAX_FEED_PAGES = 20;

/** Accumulate every page of a paginated feed until `hasNext` goes false. */
async function fetchAllFeedPages<T>(
  fetchPage: (page: number) => Promise<{ items: T[]; hasNext: boolean }>,
): Promise<T[]> {
  const all: T[] = [];
  for (let page = 1; page <= MAX_FEED_PAGES; page++) {
    const { items, hasNext } = await fetchPage(page);
    all.push(...items);
    if (!hasNext || items.length === 0) break;
  }
  return all;
}

/** The source's extraction tasks, without their prompt and answer text. */
export function useGroupTasks(sourceId: string) {
  return useQuery<ExtractionTask[]>({
    queryKey: groupTasksQueryKey(sourceId),
    queryFn: () =>
      fetchAllFeedPages(async (page) => {
        const r = await sourcesApi.getExtractionTasks(sourceId, {
          page,
          page_size: FEED_PAGE_SIZE,
          include_content: false,
        });
        // The tasks list response carries flat page/page_size/total
        // instead of a pagination block — derive has_next from those.
        return { items: r.tasks, hasNext: r.page * r.page_size < r.total };
      }),
  });
}

/**
 * The source's entities and relationships, loaded once for every open
 * OUTPUT view and filtered there by `chunk_index`.
 *
 * Each feed pages through `has_next` rather than trusting one oversized
 * request: the backend clamps page size server-side, and a truncated feed
 * silently breaks the OUTPUT view (groups whose entities fell outside the
 * returned window rendered "ENTITIES KEPT (0)").
 */
export function useChunkOutputFeeds(sourceId: string) {
  return useQuery<ChunkOutputFeeds>({
    queryKey: chunkOutputFeedsQueryKey(sourceId),
    queryFn: async () => {
      const [entities, relationships] = await Promise.all([
        fetchAllFeedPages(async (page) => {
          const r = await sourcesApi.getEntities(sourceId, page, FEED_PAGE_SIZE);
          return { items: r.entities, hasNext: r.pagination?.has_next ?? false };
        }),
        fetchAllFeedPages(async (page) => {
          const r = await sourcesApi.getRelationships(sourceId, page, FEED_PAGE_SIZE);
          return { items: r.relationships, hasNext: r.pagination?.has_next ?? false };
        }),
      ]);
      return { entities, relationships };
    },
  });
}

// ========================================
// Highlight deep-link page resolution
// ========================================

export interface ResolvedHighlightPage {
  /** Page the highlighted chunk lives on (1-indexed), or null while unknown. */
  page: number | null;
  /**
   * True once the resolution has settled — either we found the page, the
   * lookup failed, or there was no highlight to resolve. Gates the chunk
   * list query so it fetches the right page first time.
   */
  resolved: boolean;
}

/**
 * Resolve a deep-linked chunk id to the 1-indexed page it sits on so the
 * chunk list can open directly on that page. With no highlight, resolves
 * immediately (`page: null`, `resolved: true`).
 */
export function useResolveHighlightChunkPage(
  sourceId: string,
  highlightChunkId: string | null | undefined,
  pageSize: number,
): ResolvedHighlightPage {
  const query = useQuery<number>({
    queryKey: highlightChunkPageQueryKey(sourceId, highlightChunkId ?? ''),
    queryFn: async () => {
      const chunk = await sourcesApi.getChunk(sourceId, highlightChunkId as string);
      return Math.ceil((chunk.chunk_index + 1) / pageSize);
    },
    enabled: !!highlightChunkId,
    staleTime: 60_000,
  });

  if (!highlightChunkId) {
    return { page: null, resolved: true };
  }
  // `isFetched` flips true on success OR error — either way the list should
  // stop waiting and load (falling back to page 1 on a failed lookup).
  return { page: query.data ?? null, resolved: query.isFetched };
}
