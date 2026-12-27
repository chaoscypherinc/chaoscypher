// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * TanStack Query hooks for the queue feature.
 *
 * Consumed by:
 *   - `DashboardPage`'s activity-log (one-shot snapshot + adaptive
 *     poll); reads tasks and stats but no mutations.
 *   - `QueueMonitorPage` (paginated table + 5s auto-refresh, plus
 *     cancel, retry and clear-history mutations).
 *
 * Both pages share cache when query keys line up (same params = same
 * key). Polling is opt-in via `refetchInterval` so callers decide
 * cadence per use case.
 *
 * Mutations:
 *   - `useCancelTask` — DELETE /queue/tasks/{id}
 *   - `useRetryTask` — POST /queue/tasks/{id}/retry
 *   - `useCancelAllTasks` — DELETE /queue/tasks (server-side cancel-all)
 *   - `useClearTaskHistory` — DELETE /queue/tasks/history
 * All invalidate the tasks + stats keys on success (a retry always) so the UI re-syncs.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { apiClient } from './client';
import type { components } from '../../types/generated/api';

const QUEUE_TASKS_QUERY_KEY = 'queue-tasks';
const QUEUE_STATS_QUERY_KEY = ['queue', 'stats'] as const;

export type QueueTask = components['schemas']['TaskDetailResponse'];
export type QueueStatsEntry = components['schemas']['QueueStatsByName'];
type QueueTasksResponse = components['schemas']['TaskListResponse'];
type QueueStatsResponse = components['schemas']['QueueStatsResponse'];

interface QueueTasksParams {
  page: number;
  page_size: number;
  queues?: string;
}

export function useQueueTasks(
  params: QueueTasksParams,
  opts: { refetchInterval?: number | false } = {},
) {
  return useQuery({
    queryKey: [QUEUE_TASKS_QUERY_KEY, params],
    queryFn: async (): Promise<QueueTasksResponse> => {
      const response = await apiClient.get<QueueTasksResponse>('/queue/tasks', { params });
      return response.data;
    },
    refetchInterval: opts.refetchInterval ?? false,
  });
}

export function useQueueStats(opts: { refetchInterval?: number | false } = {}) {
  return useQuery({
    queryKey: QUEUE_STATS_QUERY_KEY,
    queryFn: async (): Promise<QueueStatsResponse> => {
      const response = await apiClient.get<QueueStatsResponse>('/queue/stats');
      return response.data;
    },
    refetchInterval: opts.refetchInterval ?? false,
  });
}

/**
 * Invalidate every cached `/queue/tasks` entry plus the stats key. The
 * tasks query key is `[QUEUE_TASKS_QUERY_KEY, params]` so we match by
 * the constant prefix.
 */
function invalidateQueue(qc: ReturnType<typeof useQueryClient>) {
  void qc.invalidateQueries({ queryKey: [QUEUE_TASKS_QUERY_KEY] });
  void qc.invalidateQueries({ queryKey: QUEUE_STATS_QUERY_KEY });
}

export function useCancelTask() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (taskId: string) => apiClient.delete(`/queue/tasks/${taskId}`),
    onSuccess: () => invalidateQueue(qc),
  });
}

/** Queue a failed task again; the failed row then reads "retried". */
export function useRetryTask() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (taskId: string) => apiClient.post(`/queue/tasks/${taskId}/retry`),
    // Also when it fails: another tab may have retried the task first.
    onSettled: () => invalidateQueue(qc),
  });
}

type CancelAllTasksResponse = components['schemas']['CancelAllResponse'];

/**
 * Cancel ALL active tasks server-side via `DELETE /queue/tasks` —
 * not limited to the task IDs the caller happens to have on the
 * current page (the bug the old per-ID batch call had).
 */
export function useCancelAllTasks() {
  const qc = useQueryClient();
  return useMutation<CancelAllTasksResponse, Error, void>({
    mutationFn: async () => {
      const response = await apiClient.delete<CancelAllTasksResponse>('/queue/tasks');
      return response.data;
    },
    onSuccess: () => invalidateQueue(qc),
  });
}

type ClearHistoryResponse = components['schemas']['ClearHistoryResponse'];

export function useClearTaskHistory() {
  const qc = useQueryClient();
  return useMutation<ClearHistoryResponse, Error, void>({
    mutationFn: async () => {
      const response = await apiClient.delete<ClearHistoryResponse>('/queue/tasks/history');
      return response.data;
    },
    onSuccess: () => invalidateQueue(qc),
  });
}
