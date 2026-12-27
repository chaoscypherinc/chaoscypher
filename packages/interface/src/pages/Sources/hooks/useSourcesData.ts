// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { useCallback, useMemo } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  useSourcesList,
  useExtractionDomains,
  useExtractionCapacity,
  useSourceQualityScores,
  DEFAULT_EXTRACTION_CAPACITY,
  type ExtractionCapacitySettings,
} from '../../../services/api/useSources';
import { useLlmStats } from '../../../services/api/useLlm';
import { SITES_QUERY_KEY } from '../../../services/api/sites';
import { useSites } from '../../../services/api/useSites';
import type { ExtractionDomain } from '../../../services/api/sources';
import type { Site, UnifiedSource, SourceQualityScore, TagMatch } from '../../../types';
import type { LlmStats } from '../../../types/queue';
import { isSourceInFlight } from '../../../types';
import { combineLoads } from '../../../utils/loadState';

interface UseSourcesDataOptions {
  pollInterval?: number;
  pauseWhenHidden?: boolean;
}

interface UseSourcesDataReturn {
  sources: UnifiedSource[];
  /** The imported sites, one row each (empty while the list is filtered). */
  sites: Site[];
  /** How many sources there are when the list shows only the newest of them, else null. */
  cut: { shown: number; total: number } | null;
  /** Any filter is on, so an empty list is not an empty library. */
  filtered: boolean;
  loading: boolean;
  /** Everything asked for has arrived: only then can an empty list be called empty. */
  ready: boolean;
  /** Why the last load failed, or null. The rows it brought before stay. */
  error: unknown;
  domains: ExtractionDomain[];
  queueStats: LlmStats | null;
  extractionCapacity: ExtractionCapacitySettings;
  qualityScores: Map<string, SourceQualityScore>;
  refresh: (silent?: boolean) => Promise<void>;
}

interface Filters {
  stage: 'all' | 'queued' | 'processing' | 'active';
  status: string;
  source_type: string;
  search: string;
  /** Tag names to filter by (none: no tag filter). */
  tags: string[];
  /** With two or more tags: any of them, or all of them. */
  match: TagMatch;
}

/** How often the sources list (and an expanded site's pages) polls while work is in flight. */
export const SOURCES_POLL_INTERVAL_MS = 3000;

const EMPTY_SOURCES: UnifiedSource[] = [];
const EMPTY_SITES: Site[] = [];

/**
 * Whether the list is unfiltered, so each imported site shows as one row with
 * its pages beneath it. A filtered list (search, status, type, stage, tags) searches
 * every source, a site's pages included, and sets the site rows aside.
 */
function groupsSites(filters: Filters): boolean {
  return (
    filters.stage === 'all' &&
    !filters.status &&
    !filters.source_type &&
    !filters.search &&
    filters.tags.length === 0
  );
}
const EMPTY_DOMAINS: ExtractionDomain[] = [];
const EMPTY_QUALITY_SCORES = new Map<string, SourceQualityScore>();

// Any source that will move on by itself keeps the list + queue queries polling.
export function hasProcessingSources(sources: UnifiedSource[] | undefined): boolean {
  return !!sources?.some(isSourceInFlight);
}

/**
 * Sources-list data hook, backed by TanStack Query.
 *
 * Server state (the list, domains, queue stats, settings-derived extraction
 * capacity, quality scores) is owned by the query hooks in `services/api/`. This hook composes them and adapts the result
 * to the shape the Sources page already consumed: a flat `sources` array,
 * its load state, and a `refresh()` that re-runs the list + queue queries.
 *
 * Polling: while any source is in flight (`isSourceInFlight`) the list and queue queries poll on `pollInterval`; once
 * everything settles, polling stops. TanStack already pauses background
 * refetches for a hidden tab and refetches on window focus, which replaces
 * the old manual `usePolling` + visibilitychange wiring. The imported sites
 * poll the same way while any of them is being imported or checked.
 */
export function useSourcesData(
  filters: Filters,
  options: UseSourcesDataOptions = {}
): UseSourcesDataReturn {
  const { pollInterval = SOURCES_POLL_INTERVAL_MS } = options;

  const queryClient = useQueryClient();
  const grouped = groupsSites(filters);
  const listFilters = useMemo(
    () => ({ ...filters, in_site: grouped ? false : undefined }),
    [filters, grouped],
  );
  const sourcesQuery = useSourcesList(listFilters, {
    pollInterval,
    shouldPoll: hasProcessingSources,
  });
  const list = sourcesQuery.data;
  const sources = list?.sources ?? EMPTY_SOURCES;
  const sitesQuery = useSites({ pollInterval, enabled: grouped });
  const sites = grouped ? (sitesQuery.data ?? EMPTY_SITES) : EMPTY_SITES;

  const queueRefetchInterval = hasProcessingSources(list?.sources)
    ? pollInterval
    : false;

  const domainsQuery = useExtractionDomains();
  const queueStatsQuery = useLlmStats({ refetchInterval: queueRefetchInterval });
  const capacityQuery = useExtractionCapacity();
  const qualityQuery = useSourceQualityScores(sources);

  const refresh = useCallback(
    async (_silent = false) => {
      await Promise.all([
        sourcesQuery.refetch(),
        queueStatsQuery.refetch(),
        queryClient.invalidateQueries({ queryKey: SITES_QUERY_KEY }),
      ]);
    },
    [sourcesQuery, queueStatsQuery, queryClient],
  );

  const { loading, ready, error } = combineLoads(
    grouped ? [sourcesQuery, sitesQuery] : [sourcesQuery],
  );

  return {
    sources,
    sites,
    cut: list && list.total > list.loaded ? { shown: list.loaded, total: list.total } : null,
    filtered: !grouped,
    loading,
    ready,
    error,
    domains: domainsQuery.data ?? EMPTY_DOMAINS,
    queueStats: queueStatsQuery.data ?? null,
    extractionCapacity: capacityQuery.data ?? DEFAULT_EXTRACTION_CAPACITY,
    qualityScores: qualityQuery.data ?? EMPTY_QUALITY_SCORES,
    refresh,
  };
}
