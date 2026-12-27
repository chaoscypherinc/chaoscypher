// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/** The part of a TanStack query a page needs to tell loading, failed and empty apart. */
export interface LoadQuery {
  data: unknown;
  error: unknown;
  isPending: boolean;
  refetch: () => Promise<unknown>;
}

interface LoadState {
  /** Something is still on its way, and nothing has failed. */
  loading: boolean;
  /** The first failure, or null. Older data may still be on screen beside it. */
  error: unknown;
  /** Every query has data: only now can an empty list be called empty. */
  ready: boolean;
  /** Ask again for what failed. */
  retry: () => void;
}

/** One load state for a page that needs several queries. */
export function combineLoads(queries: LoadQuery[]): LoadState {
  const failed = queries.filter((query) => query.error);
  return {
    loading: failed.length === 0 && queries.some((query) => query.isPending),
    error: failed[0]?.error ?? null,
    ready: queries.every((query) => query.data !== undefined),
    retry: () => failed.forEach((query) => void query.refetch()),
  };
}
