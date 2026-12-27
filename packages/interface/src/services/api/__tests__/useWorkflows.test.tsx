// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/** The server deletes a workflow's triggers with it, so the trigger lists are read again. */

import type { ReactNode } from 'react';
import { expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { installApiClientMock } from '../../../test/mocks/apiClient';
import { TRIGGERS_QUERY_KEY } from '../useTriggers';
import { useDeleteWorkflow } from '../useWorkflows';

vi.mock('../client', () => installApiClientMock());

it('deleting a workflow refreshes the triggers', async () => {
  const client = new QueryClient();
  client.setQueryData(TRIGGERS_QUERY_KEY, []);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const { result } = renderHook(() => useDeleteWorkflow(), { wrapper });

  await act(async () => {
    await result.current.mutateAsync('wf-1');
  });

  expect(client.getQueryState(TRIGGERS_QUERY_KEY)?.isInvalidated).toBe(true);
});
