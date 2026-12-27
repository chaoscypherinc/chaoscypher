// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/** The one reader of `GET /llm/stats`: every page shares its cache entry and its shape. */

import { useQuery } from '@tanstack/react-query';
import { apiClient } from './client';
import type { LlmStats } from '../../types/queue';

const LLM_STATS_QUERY_KEY = ['llm', 'stats'] as const;

/** LLM queue and cost stats; read once unless `refetchInterval` asks for polling. */
export function useLlmStats({ refetchInterval = false }: { refetchInterval?: number | false } = {}) {
  return useQuery({
    queryKey: LLM_STATS_QUERY_KEY,
    queryFn: async (): Promise<LlmStats> =>
      (await apiClient.get<{ data: LlmStats }>('/llm/stats')).data.data,
    refetchInterval,
  });
}
