// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * TanStack Query hooks for the Sources list view.
 *
 * Introduced with the Sources-list migration off raw fetch+useState+usePolling.
 * `useSourcesList` is the unified list query (server-state for the table) and
 * accepts the same filter params the page already had; the others back the
 * upload dialog's domain chips and the per-source quality scores. While any
 * source is still processing the page bumps the `refetchInterval` so the list
 * polls like the old `usePolling` loop did, then settles to no polling once
 * everything is active.
 *
 * Detail queries use the `['source', id]` key (`sourceDetailQueryKey`, shared
 * by the source page and `useSourcesByIds`) — the list uses the `['sources']`
 * key so it never collides with them.
 */

import {
  keepPreviousData,
  useQuery,
  useQueries,
  useMutation,
  useQueryClient,
} from '@tanstack/react-query';
import type { QueryClient } from '@tanstack/react-query';

import { sourcesApi } from './sources';
import type { ExtractionDomain } from './sources';
import type { ConfirmExtractionOptions, UnifiedSourceList } from './sourceProcessing';
import { useAppConfig } from '../../contexts/useAppConfig';
import { settingsApi } from './settings';
import { qualityApi } from './quality';
import type {
  PaginatedSourcesResponse,
  Source,
  UnifiedSource,
  SourceQualityScore,
  SourceTagFilter,
} from '../../types';

/** Every list of sources, whatever its filters. */
const SOURCES_QUERY_KEY = ['sources'] as const;
const SOURCE_DOMAINS_QUERY_KEY = ['sources', 'domains'] as const;
/** Outside `['sources']`: a changed source does not change what the server reads. */
const UPLOAD_FORMATS_QUERY_KEY = ['upload-formats'] as const;
const EXTRACTION_CAPACITY_QUERY_KEY = ['sources', 'extraction-capacity'] as const;

function sourceSummariesQueryKey(pageSize: number, search: string) {
  return ['sources', 'summaries', { pageSize, search }] as const;
}

/** One source's detail query key; the source page and `useSourcesByIds` share its cache. */
export function sourceDetailQueryKey(id: string) {
  return ['source', id] as const;
}

/**
 * A source changed: refresh its page and every list it is in. Any write to a
 * source calls this, so no list is left showing the source as it was.
 */
export async function invalidateSource(queryClient: QueryClient, id: string): Promise<void> {
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: sourceDetailQueryKey(id) }),
    invalidateSourceLists(queryClient),
  ]);
}

/** Refresh every list of sources (one was deleted, or many changed). */
export function invalidateSourceLists(queryClient: QueryClient): Promise<void> {
  return queryClient.invalidateQueries({ queryKey: SOURCES_QUERY_KEY });
}

export interface SourcesListFilters extends SourceTagFilter {
  stage?: 'all' | 'queued' | 'processing' | 'active';
  status?: string;
  source_type?: string;
  search?: string;
  /** false: only sources outside any imported site (the sites are rows of their own). */
  in_site?: boolean;
}

export interface ExtractionCapacitySettings {
  contextWindow: number;
  groupSize: number;
  inputPerChunk: number;
  outputPerChunk: number;
}

// Defaults match backend defaults (used while settings are loading).
const DEFAULT_EXTRACTION_CAPACITY: ExtractionCapacitySettings = {
  contextWindow: 8192,
  groupSize: 4,
  inputPerChunk: 150,
  outputPerChunk: 2000,
};

interface UseSourcesListOptions {
  /**
   * Poll interval in ms. While any source is still processing the caller
   * wants the list to keep refetching; once everything settles it should
   * stop. `refetchInterval` is evaluated from the latest query data so the
   * caller passes a predicate rather than re-subscribing.
   */
  pollInterval?: number;
  shouldPoll?: (sources: UnifiedSource[] | undefined) => boolean;
}

/**
 * Unified source list. `listUnified` maps the paginated source summaries to
 * `UnifiedSource` and applies the stage filter client-side, so the query key
 * carries the full filter set.
 */
export function useSourcesList(
  filters: SourcesListFilters,
  options: UseSourcesListOptions = {},
) {
  const { pollInterval, shouldPoll } = options;
  const { batch_graph_source_page_size: pageSize } = useAppConfig();
  return useQuery<UnifiedSourceList>({
    queryKey: [...SOURCES_QUERY_KEY, filters, pageSize],
    queryFn: () =>
      sourcesApi.listUnified({
        stage: filters.stage === 'all' ? undefined : filters.stage,
        status: filters.status || undefined,
        source_type: filters.source_type || undefined,
        search: filters.search || undefined,
        in_site: filters.in_site,
        tags: filters.tags,
        match: filters.match,
        page_size: pageSize,
      }),
    refetchInterval:
      pollInterval && shouldPoll
        ? (query) => (shouldPoll(query.state.data?.sources) ? pollInterval : false)
        : false,
  });
}

interface UseSourceSummariesOptions {
  /** Defer the fetch until truthy (e.g. only when a filter menu is open). */
  enabled?: boolean;
  /** Server-side title/filename search, so a match past the first page is found. */
  search?: string;
}

/**
 * One page of source summaries at a caller-supplied page size, with its
 * pagination (so a caller can say "first N of M" when `pagination.total`
 * exceeds the page). Unlike `useSourcesList` this does no stage filtering or
 * `UnifiedSource` mapping — it backs the graph-canvas filter dropdown and the
 * chat scope panel, which need the summary projection (title/filename)
 * verbatim. `enabled` lets a popover defer the fetch until it opens.
 */
export function useSourceSummaries(
  pageSize: number,
  options: UseSourceSummariesOptions = {},
) {
  const search = options.search?.trim() ?? '';
  return useQuery<PaginatedSourcesResponse>({
    queryKey: sourceSummariesQueryKey(pageSize, search),
    queryFn: () => sourcesApi.list({ page_size: pageSize, ...(search ? { search } : {}) }),
    enabled: options.enabled ?? true,
    // The last page stays up while the next search loads (`isPlaceholderData`).
    placeholderData: keepPreviousData,
  });
}

/**
 * The full records of the given source ids, fetched in parallel through the
 * shared `['source', id]` cache (a badge and a panel showing the same scope
 * ask once). Ids that fail to load are left out; `isLoading` is true until
 * every query has settled.
 */
export function useSourcesByIds(ids: string[], enabled = true) {
  return useQueries({
    queries: ids.map((id) => ({
      queryKey: sourceDetailQueryKey(id),
      queryFn: () => sourcesApi.get(id),
      enabled,
    })),
    combine: (results) => ({
      sources: results.flatMap((r) => (r.data ? [r.data as Source] : [])),
      isLoading: results.some((r) => r.isPending && r.fetchStatus !== 'idle'),
    }),
  });
}

export function useExtractionDomains() {
  return useQuery<ExtractionDomain[]>({
    queryKey: SOURCE_DOMAINS_QUERY_KEY,
    queryFn: () => sourcesApi.listDomains(),
  });
}

/** The file extensions the server takes as uploads; undefined until read (or when the read failed). */
export function useUploadFormats(enabled: boolean): string[] | undefined {
  return useQuery<string[]>({
    queryKey: UPLOAD_FORMATS_QUERY_KEY,
    queryFn: () => sourcesApi.listFormats(),
    enabled,
  }).data;
}

/**
 * Extraction-capacity inputs for the upload dialog's domain chips, derived
 * from the settings endpoint with backend-default fallbacks.
 */
export function useExtractionCapacity() {
  return useQuery<ExtractionCapacitySettings>({
    queryKey: EXTRACTION_CAPACITY_QUERY_KEY,
    queryFn: async () => {
      const settings = await settingsApi.get();
      return {
        contextWindow:
          settings.llm?.ollama_num_ctx || settings.llm?.ai_context_window || DEFAULT_EXTRACTION_CAPACITY.contextWindow,
        groupSize: settings.chunking?.group_size || DEFAULT_EXTRACTION_CAPACITY.groupSize,
        inputPerChunk: Math.floor((settings.chunking?.small_chunk_size || 600) / 4),
        outputPerChunk: settings.chunking?.output_tokens_per_chunk || DEFAULT_EXTRACTION_CAPACITY.outputPerChunk,
      };
    },
  });
}

/** IDs of active sources that actually carry extraction data worth scoring. */
function activeSourceIdsForScoring(sources: UnifiedSource[]): string[] {
  return sources
    .filter(
      (s) =>
        s.stage === 'active' &&
        ((s.active?.entities_count ?? 0) > 0 || (s.active?.relationships_count ?? 0) > 0),
    )
    .map((s) => s.id);
}

/**
 * Quality scores for active sources, keyed by source id. Disabled (and resolves
 * to an empty map) when no active source carries extraction data, mirroring the
 * old hook's "skip the call entirely" behaviour.
 */
export function useSourceQualityScores(sources: UnifiedSource[]) {
  const ids = activeSourceIdsForScoring(sources);
  return useQuery<Map<string, SourceQualityScore>>({
    // Key on the id set so the scores refetch when the active sources change.
    queryKey: ['sources', 'quality', [...ids].sort()],
    queryFn: async () => {
      if (ids.length === 0) return new Map<string, SourceQualityScore>();
      const result = await qualityApi.analyze({ source_ids: ids, min_entities: 0 });
      const scoresMap = new Map<string, SourceQualityScore>();
      for (const score of result.sources) {
        scoresMap.set(score.source_id, score);
      }
      return scoresMap;
    },
  });
}

/**
 * Confirm the domain + extraction options for a parked source. On success
 * the row drops out of the awaiting filter and the badge count refreshes.
 */
export function useConfirmExtraction() {
  const qc = useQueryClient();
  return useMutation<
    { source_id: string; status: string },
    Error,
    { sourceId: string; options: ConfirmExtractionOptions }
  >({
    mutationFn: ({ sourceId, options }) =>
      sourcesApi.confirmExtraction(sourceId, options),
    onSuccess: (_answer, { sourceId }) => {
      void invalidateSource(qc, sourceId);
    },
  });
}

export { DEFAULT_EXTRACTION_CAPACITY };
