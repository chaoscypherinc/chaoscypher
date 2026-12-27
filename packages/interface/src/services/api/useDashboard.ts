// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * TanStack Query hooks for dashboard-scoped reads.
 *
 * `/counts` and `/quality/summary` are one-shot reads — refreshed at the
 * normal `cache_default_stale_time_ms` cadence, not polled. The polled
 * LLM cost comes from `useLlmStats` (`useLlm.ts`).
 */

import { useQuery } from '@tanstack/react-query';
import { apiClient } from './client';
import { qualityApi } from './quality';
import { databaseApi } from './databases';
import type { components } from '../../types/generated/api';

const COUNTS_QUERY_KEY = ['dashboard', 'counts'] as const;
const QUALITY_SUMMARY_QUERY_KEY = ['quality', 'summary'] as const;
const CURRENT_DATABASE_QUERY_KEY = ['databases', 'current'] as const;

type CountsResponse = components['schemas']['CountsResponse'];
type QualitySummary = components['schemas']['QualitySummaryResponse'];

export function useCounts() {
  return useQuery({
    queryKey: COUNTS_QUERY_KEY,
    queryFn: async (): Promise<CountsResponse> => {
      const response = await apiClient.get<CountsResponse>('/counts');
      return response.data;
    },
  });
}

export function useQualitySummary() {
  return useQuery({
    queryKey: QUALITY_SUMMARY_QUERY_KEY,
    queryFn: (): Promise<QualitySummary> => qualityApi.getSummary(),
  });
}

/**
 * The active database's one-line notice, or null: set for a database made
 * before the core entity types (export it with the previous version,
 * update, import the export). Read once; a failed read shows nothing.
 */
export function useDatabaseNotice() {
  return useQuery({
    queryKey: CURRENT_DATABASE_QUERY_KEY,
    queryFn: async (): Promise<string | null> => {
      const current = await databaseApi.getCurrent();
      return current?.notice ?? null;
    },
  });
}
