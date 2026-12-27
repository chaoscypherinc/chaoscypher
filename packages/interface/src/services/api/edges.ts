// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { DEFAULT_PUBLIC_SETTINGS } from '../../contexts/publicSettingsContextValue';
import { createCrudApi } from '../crudApiFactory';
import type { PaginationMetadata } from '../crudApiFactory';
import { apiClient } from './client';
import type { Edge, EdgeCreateRequest } from '../../types';
import type { paths } from '../../types/generated/api';

const edgeCrudApi = createCrudApi<Edge, EdgeCreateRequest, Partial<Edge>>('/edges', apiClient);

type ListQuery = NonNullable<paths['/api/v1/edges']['get']['parameters']['query']>;

/** What the server can order a list of edges by. */
export type EdgeSort = NonNullable<ListQuery['sort_by']>;

interface ListOptions {
  /** Name both entities of each edge (`source_node`, `target_node`). */
  withNodes?: boolean;
  /** Order the whole list, before it is paged. */
  sortBy?: EdgeSort;
  sortOrder?: 'asc' | 'desc';
}

interface PaginatedEdgesResponse {
  data: Edge[];
  pagination: PaginationMetadata;
}

export const edgeApi = {
  /**
   * List edges with pagination (single page).
   */
  listPaginated: async (
    page: number = 1,
    pageSize: number = DEFAULT_PUBLIC_SETTINGS.pagination_default_page_size,
    options?: ListOptions
  ): Promise<PaginatedEdgesResponse> => {
    const params: Record<string, unknown> = { page, page_size: pageSize };
    if (options?.withNodes) params.with_nodes = true;
    if (options?.sortBy) {
      params.sort_by = options.sortBy;
      params.sort_order = options.sortOrder ?? 'asc';
    }

    const response = await apiClient.get<PaginatedEdgesResponse>('/edges', { params });
    return response.data;
  },

  get: edgeCrudApi.get,
  create: edgeCrudApi.create,
  update: edgeCrudApi.update,
  delete: edgeCrudApi.delete,
};
