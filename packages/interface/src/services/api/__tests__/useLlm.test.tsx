// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * `/llm/stats` has one reader and one cached shape: the Dashboard's cost and
 * the Sources page's time estimate come out of the same cache entry, whichever
 * page put it there.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';

import { apiClient } from '../client';
import { makeWrapper } from '../../../test/renderWithProviders';
import { useActivityLog } from '../../../pages/DashboardPage/useActivityLog';
import { useSourcesData } from '../../../pages/Sources/hooks/useSourcesData';

vi.mock('../client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../client')>()),
  apiClient: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

const mockGet = vi.mocked(apiClient.get);

const STATS = {
  data: {
    total_queued: 2,
    total_cost_usd: 1.25,
    total_input_tokens: 10,
    total_output_tokens: 5,
    total_tokens: 15,
    estimated_completion_times_human: { llm: '2m', operations: '30s' },
  },
};

const FILTERS = {
  stage: 'all' as const,
  status: '',
  source_type: '',
  search: '',
  tags: [],
  match: 'any' as const,
};

describe('the LLM stats two pages share', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGet.mockImplementation((url: string) =>
      Promise.resolve({ data: url === '/llm/stats' ? STATS : {} }) as never,
    );
  });

  it('gives the Dashboard its cost and Sources its estimate from one cache entry', async () => {
    const { result } = renderHook(
      () => ({ dashboard: useActivityLog(), sources: useSourcesData(FILTERS) }),
      { wrapper: makeWrapper() },
    );

    await waitFor(() => expect(result.current.sources.queueStats).not.toBeNull());
    expect(result.current.dashboard.totalCostUsd).toBe(1.25);
    expect(result.current.sources.queueStats?.estimated_completion_times_human?.llm).toBe('2m');
  });
});
