// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/** What the API answers for one page of a list, as `apiClient.get` returns it. */
export function pageOf<T>(
  rows: T[],
  params: { page?: number; page_size?: number } = {},
  /** The server's `pagination.max_page_size`: a larger page is cut to it. */
  maxPageSize = 1000,
) {
  const page = params.page ?? 1;
  const size = Math.min(params.page_size ?? 50, maxPageSize);
  const pages = Math.max(1, Math.ceil(rows.length / size));
  return {
    data: {
      data: rows.slice((page - 1) * size, page * size),
      pagination: {
        total: rows.length,
        page,
        page_size: size,
        total_pages: pages,
        has_next: page < pages,
        has_prev: page > 1,
      },
    },
  };
}

/** `count` rows, the first made from 1. */
export function rowsOf<T>(count: number, make: (n: number) => T): T[] {
  return Array.from({ length: count }, (_, i) => make(i + 1));
}
