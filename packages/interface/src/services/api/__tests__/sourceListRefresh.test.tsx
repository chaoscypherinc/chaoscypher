// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/** A write to one source refreshes every list the source is in. */

import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { installApiClientMock } from '../../../test/mocks/apiClient';
import { apiClient } from '../client';
import { useAssignTag, useCreateAndAssignTag, useUnassignTag } from '../useSourceTags';
import { useSourceDetail } from '../../../pages/SourcePage/hooks/useSourceDetail';

vi.mock('../client', () => installApiClientMock());

const LIST = ['sources', { search: '' }];

function setup<T>(hook: () => T) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(LIST, { sources: [] });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const { result } = renderHook(hook, { wrapper });
  return { result, listIsStale: () => client.getQueryState(LIST)?.isInvalidated };
}

describe('a write to a source', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(apiClient.get).mockResolvedValue({ data: { id: 's1', status: 'committed', enabled: true } } as never);
    vi.mocked(apiClient.post).mockResolvedValue({ data: { id: 'new' } } as never);
  });

  it.each([
    ['assigning a tag', () => useAssignTag('s1'), 't1'],
    ['taking a tag off', () => useUnassignTag('s1'), 't1'],
    ['a new tag', () => useCreateAndAssignTag('s1'), { name: 'new', color: '#fff' }],
  ])('%s refreshes the lists', async (_name, hook, argument) => {
    const { result, listIsStale } = setup(hook as () => { mutateAsync: (a: unknown) => Promise<void> });
    await act(() => result.current.mutateAsync(argument));
    expect(listIsStale()).toBe(true);
  });

  it.each(['deleteSource', 'toggleEnabled', 'reextractSource', 'retrySource', 'resetToIndexed'] as const)(
    '%s refreshes the lists',
    async (action) => {
      const { result, listIsStale } = setup(() => useSourceDetail('s1', vi.fn()));
      await waitFor(() => expect(result.current.source).not.toBeNull());
      expect(listIsStale()).toBe(false);
      await act(() => result.current[action]());
      expect(listIsStale()).toBe(true);
    },
  );
});
