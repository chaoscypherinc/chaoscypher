// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * TanStack Query hooks for workflow executions and stats.
 *
 * Introduced with the WorkflowExecutionHistoryPage / ExecutionHistoryPanel
 * migration off raw fetch+useState. `useWorkflowExecutions` lists a
 * workflow's executions a page at a time; `useWorkflowExecution` fetches a single execution's
 * detail (steps + inputs/outputs); `useWorkflowStats` fetches aggregate stats.
 *
 * The list query supports an optional `pollInterval` so callers that
 * previously polled with `setInterval` while an execution was running can
 * pass `POLLING_INTERVALS.EXECUTION_HISTORY`; the query then refetches on that
 * cadence only while at least one execution is `running`/`pending`, and
 * TanStack tears the timer down on unmount. Pass `0` (or omit) to disable
 * polling entirely.
 */

import { useQuery } from '@tanstack/react-query';

import {
  workflowsApi,
  type PaginatedWorkflowExecutionsResponse,
  type WorkflowExecution,
  type WorkflowExecutionDetail,
  type WorkflowStats,
} from './workflows';

interface ExecutionPage {
  page: number;
  pageSize: number;
  status?: string;
}

function executionsQueryKey(workflowId: string, shown: ExecutionPage) {
  return ['workflows', workflowId, 'executions', shown] as const;
}

function executionDetailQueryKey(workflowId: string, executionId: string) {
  return ['workflows', workflowId, 'executions', executionId] as const;
}

function workflowStatsQueryKey(workflowId: string) {
  return ['workflows', workflowId, 'stats'] as const;
}

interface UseWorkflowExecutionsOptions {
  /** Which page, from 1 (the newest runs, the default). */
  page?: number;
  /** Runs on a page. */
  pageSize: number;
  /** Only runs with this status, picked by the server from all of them. */
  status?: string;
  /**
   * Poll interval in ms. When > 0 the page refetches on that cadence while at
   * least one execution on it is `running` or `pending`; pass 0 (the default)
   * to disable polling.
   */
  pollInterval?: number;
}

function hasRunningExecution(executions: WorkflowExecution[] | undefined): boolean {
  return !!executions?.some((e) => e.status === 'running' || e.status === 'pending');
}

function isExecutionRunning(execution: WorkflowExecutionDetail | undefined): boolean {
  return execution?.status === 'running' || execution?.status === 'pending';
}

interface UseWorkflowExecutionOptions {
  /**
   * Poll interval in ms. When > 0 the detail refetches on that cadence while
   * the execution is `running` or `pending`; pass 0 (the default) to disable
   * polling. Mirrors `useWorkflowExecutions` so the builder's test-run modal
   * can poll a single execution to completion then settle.
   */
  pollInterval?: number;
}

/**
 * One page of a workflow's runs, newest first, with how many there are in all
 * (`pagination.total`, of the status asked for). While another page or status
 * loads, the last one of the same workflow stays (`isPlaceholderData`).
 */
export function useWorkflowExecutions(
  workflowId: string | null | undefined,
  { page = 1, pageSize, status, pollInterval = 0 }: UseWorkflowExecutionsOptions,
) {
  const id = workflowId ?? 'none';
  return useQuery<PaginatedWorkflowExecutionsResponse>({
    queryKey: executionsQueryKey(id, { page, pageSize, status }),
    queryFn: () => workflowsApi.listExecutions(id, { page, page_size: pageSize, status }),
    enabled: workflowId != null,
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === id ? previous : undefined,
    refetchInterval:
      pollInterval > 0
        ? (query) => (hasRunningExecution(query.state.data?.data) ? pollInterval : false)
        : false,
  });
}

export function useWorkflowExecution(
  workflowId: string | null | undefined,
  executionId: string | null | undefined,
  { pollInterval = 0 }: UseWorkflowExecutionOptions = {},
) {
  return useQuery<WorkflowExecutionDetail>({
    queryKey:
      workflowId && executionId
        ? executionDetailQueryKey(workflowId, executionId)
        : ['workflows', 'none', 'executions', 'none'],
    queryFn: () => workflowsApi.getExecution(workflowId as string, executionId as string),
    enabled: workflowId != null && executionId != null,
    refetchInterval:
      pollInterval > 0
        ? (query) => (isExecutionRunning(query.state.data) ? pollInterval : false)
        : false,
  });
}

/** How many runs a workflow has; undefined until known. */
export function useWorkflowExecutionCount(workflowId: string | null) {
  return useQuery<number>({
    queryKey: ['workflows', workflowId ?? 'none', 'executions', 'count'],
    queryFn: () => workflowsApi.countExecutions(workflowId as string),
    enabled: workflowId != null,
    staleTime: 0,
  });
}

/** How many triggers start a workflow; undefined until known. */
export function useWorkflowTriggerCount(workflowId: string | null) {
  return useQuery<number>({
    queryKey: ['workflows', workflowId ?? 'none', 'triggers', 'count'],
    queryFn: async () => (await workflowsApi.listTriggers(workflowId as string)).length,
    enabled: workflowId != null,
    staleTime: 0,
  });
}

export function useWorkflowStats(workflowId: string | null | undefined) {
  return useQuery<WorkflowStats>({
    queryKey: workflowId ? workflowStatsQueryKey(workflowId) : ['workflows', 'none', 'stats'],
    queryFn: () => workflowsApi.getStats(workflowId as string),
    enabled: workflowId != null,
  });
}
