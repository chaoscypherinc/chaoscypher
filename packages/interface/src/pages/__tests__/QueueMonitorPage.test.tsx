// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Routes, Route } from 'react-router';
import { installApiClientMock } from '../../test/mocks/apiClient';
import { apiClient } from '../../services/api/client';
import { makeWrapper } from '../../test/renderWithProviders';
import QueueMonitorPage from '../QueueMonitorPage';

vi.mock('../../services/api/client', () => installApiClientMock());

describe('QueueMonitorPage', () => {
  it('renders the queue monitor with its toolbar and empty task table', async () => {
    render(
      <Routes>
        <Route path="/queues" element={<QueueMonitorPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/queues'] }) },
    );

    // The toolbar's page title proves the correct page (not a blank/loading
    // screen or a different route) finished its initial data load. With the
    // default API mock both queue queries resolve to `{}`, so the loading
    // gate clears and the toolbar renders.
    expect(
      await screen.findByRole('heading', { name: 'Queues' }),
    ).toBeInTheDocument();

    // The task table renders its "Active Tasks" section header and, because
    // the mock yields zero tasks, its empty-state row. This proves the
    // data-loaded branch executed rather than the page rendering nothing.
    expect(screen.getByRole('heading', { name: 'Active Tasks' })).toBeInTheDocument();
    expect(screen.getByText('No active tasks')).toBeInTheDocument();
  });

  it('retries a failed task from its row, and offers it on no other', async () => {
    const task = (task_id: string, status: string) => ({
      task_id,
      status,
      queue: 'llm',
      operation: 'extract_chunk',
      priority: 50,
      created_at: '2026-11-01T00:00:00+00:00',
      attempts: 1,
      data: {},
      metadata: {},
    });
    const tasks = ['failed', 'running', 'completed', 'retried'].map((s) => task(`task-${s}`, s));
    vi.mocked(apiClient.get).mockImplementation((url: string) =>
      Promise.resolve({
        data: url === '/queue/tasks' ? { data: tasks } : { queues: [] },
        status: 200,
        headers: new Headers(),
      }),
    );
    render(<QueueMonitorPage />, { wrapper: makeWrapper({ initialEntries: ['/queues'] }) });

    const retry = await screen.findAllByRole('button', { name: 'Retry task' });
    expect(retry).toHaveLength(1);
    fireEvent.click(retry[0]!);

    await waitFor(() =>
      expect(apiClient.post).toHaveBeenCalledWith('/queue/tasks/task-failed/retry'),
    );
  });

  it('says once why the tasks are unknown while Valkey is down', async () => {
    const reason = 'Queue service unavailable: Valkey cannot be reached';
    vi.mocked(apiClient.get).mockRejectedValue(new Error(reason));
    render(<QueueMonitorPage />, { wrapper: makeWrapper({ initialEntries: ['/queues'] }) });

    expect(await screen.findAllByText(reason)).toHaveLength(1);
    expect(screen.getByText('Tasks could not be loaded')).toBeInTheDocument();
    expect(screen.queryByText('No active tasks')).not.toBeInTheDocument();
  });
});
