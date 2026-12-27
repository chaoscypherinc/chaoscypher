// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Triggers API Service
 *
 * API client for trigger CRUD operations.
 */

import { apiClient } from './client';
import { listAll, type PaginationMetadata } from '../crudApiFactory';

// ============================================================================
// Types
// ============================================================================

interface Trigger {
  id: string;
  name: string;
  event_source: string;
  workflow_id: string;
  filters: Record<string, unknown>;
  workflow_inputs: Record<string, unknown> | null;
  enabled: boolean;
  priority: number;
  /** An update switched it off, because its workflow has steps that never ran before. */
  switched_off_by_update?: boolean;
  created_at: string;
  updated_at: string;
}

interface TriggerCreate {
  name: string;
  event_source: string;
  workflow_id: string;
  filters?: Record<string, unknown>;
  workflow_inputs?: Record<string, unknown>;
  enabled?: boolean;
  priority?: number;
}

interface TriggerUpdate {
  name?: string;
  event_source?: string;
  workflow_id?: string;
  filters?: Record<string, unknown>;
  workflow_inputs?: Record<string, unknown>;
  enabled?: boolean;
  priority?: number;
  switched_off_by_update?: false;
}

export interface TriggerStats {
  total_executions: number;
  successful_executions: number;
  failed_executions: number;
  success_rate: number;
  average_duration_ms: number;
}

export type { Trigger, TriggerCreate, TriggerUpdate };

// ============================================================================
// API Client
// ============================================================================

export const triggersApi = {
  // Trigger CRUD
  /** The triggers an update switched off; `total` counts them all, `triggers` has the first 100. */
  listSwitchedOff: () =>
    apiClient
      .get<{ data: Trigger[]; pagination: PaginationMetadata }>('/triggers', {
        params: { switched_off_by_update: true, page_size: 100 },
      })
      .then((r) => ({ triggers: r.data.data, total: r.data.pagination.total })),

  /** Every trigger, all pages. */
  list: (params?: { event_source?: string; enabled?: boolean }) =>
    listAll<Trigger>(apiClient, '/triggers', params),

  get: (triggerId: string) =>
    apiClient.get<Trigger>(`/triggers/${triggerId}`).then((r) => r.data),

  create: (data: TriggerCreate) =>
    apiClient.post<Trigger>('/triggers', data).then((r) => r.data),

  update: (triggerId: string, data: TriggerUpdate) =>
    apiClient.patch<Trigger>(`/triggers/${triggerId}`, data).then((r) => r.data),

  delete: (triggerId: string) =>
    apiClient.delete(`/triggers/${triggerId}`),

  getStats: (triggerId: string) =>
    apiClient.get<TriggerStats>(`/triggers/${triggerId}/stats`).then((r) => r.data),
};
