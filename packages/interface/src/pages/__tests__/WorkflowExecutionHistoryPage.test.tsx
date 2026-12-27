// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * WorkflowExecutionHistoryPage smoke tests.
 *
 * Pins the page's behaviour across the TanStack Query migration: it loads the
 * workflow, its executions list, and stats in parallel; renders the header,
 * stats cards, and execution rows, a page at a time from the server; surfaces a load error with a Retry control;
 * and fetches + shows execution detail on demand when a row is opened. Mocks at
 * the apiClient layer so the real service modules and query hooks run unchanged.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { Routes, Route } from 'react-router';
import { installApiClientMock } from '../../test/mocks/apiClient';
import { pageOf, rowsOf } from '../../test/mocks/listEndpoint';
import { makeWrapper } from '../../test/renderWithProviders';
import WorkflowExecutionHistoryPage from '../WorkflowExecutionHistoryPage';
import { apiClient } from '../../services/api/client';
import {
  DEFAULT_PUBLIC_SETTINGS,
  PublicSettingsContext,
} from '../../contexts/publicSettingsContextValue';
import { POLLING_INTERVALS } from '../../constants/config';
import type { PublicSettings } from '../../services/api/publicSettings';

vi.mock('../../services/api/client', () => installApiClientMock());

const mockedApiClient = apiClient as unknown as ReturnType<
  typeof installApiClientMock
>['apiClient'];

const WORKFLOW = {
  id: 'wf1',
  database_name: 'test-db',
  name: 'Nightly Sync',
  description: 'Syncs the graph each night',
  is_system: false,
  is_active: true,
  expose_as_ai_tool: false,
  input_schema: {},
  created_at: '2026-05-20T00:00:00Z',
  updated_at: '2026-05-20T00:00:00Z',
};

const EXECUTION = {
  id: 'exec-abcdef12',
  workflow_id: 'wf1',
  triggered_by: 'manual',
  inputs: {},
  status: 'completed',
  duration_ms: 1234,
  created_at: '2026-05-21T00:00:00Z',
};

const STATS = {
  workflow_id: 'wf1',
  total_executions: 7,
  successful_executions: 5,
  failed_executions: 2,
  cancelled_executions: 0,
  avg_duration_ms: 1500,
};

const EXECUTION_DETAIL = {
  ...EXECUTION,
  step_executions: [],
};

function mockHappyPath() {
  mockedApiClient.get.mockImplementation((url: string) => {
    if (url === '/workflows/wf1') return Promise.resolve({ data: WORKFLOW });
    if (url === '/workflows/wf1/executions/exec-abcdef12') {
      return Promise.resolve({ data: EXECUTION_DETAIL });
    }
    if (url === '/workflows/wf1/executions') {
      return Promise.resolve(pageOf([EXECUTION]));
    }
    if (url === '/workflows/wf1/stats') return Promise.resolve({ data: STATS });
    return Promise.resolve({ data: {} });
  });
}

type Run = Omit<typeof EXECUTION, 'id'> & { id: string };
type RunParams = { page?: number; page_size?: number; status?: string };

/** Serve these runs as the API does, filtered and cut into pages; the array can change. */
function serveRuns(runs: Run[], stats = STATS) {
  mockedApiClient.get.mockImplementation((url: string, config?: { params?: RunParams }) => {
    if (url === '/workflows/wf1') return Promise.resolve({ data: WORKFLOW });
    if (url === '/workflows/wf1/stats') return Promise.resolve({ data: stats });
    if (url === '/workflows/wf1/executions') {
      const { status } = config?.params ?? {};
      return Promise.resolve(
        pageOf(runs.filter((run) => !status || run.status === status), config?.params),
      );
    }
    return Promise.resolve({ data: {} });
  });
}

const run = (n: number, status = 'completed'): Run => ({
  ...EXECUTION,
  id: `r${String(n).padStart(4, '0')}-of-the-workflow`,
  status,
});

async function filterByStatus(name: string) {
  fireEvent.mouseDown(screen.getByRole('combobox', { name: /status/i }));
  fireEvent.click(await screen.findByRole('option', { name }));
}

function renderPage(config: Partial<PublicSettings> = {}) {
  return render(
    <PublicSettingsContext.Provider value={{ ...DEFAULT_PUBLIC_SETTINGS, ...config }}>
      <Routes>
        <Route path="/automations/:workflowId/history" element={<WorkflowExecutionHistoryPage />} />
        <Route path="/automations" element={<div>Automations List</div>} />
      </Routes>
    </PublicSettingsContext.Provider>,
    { wrapper: makeWrapper({ initialEntries: ['/automations/wf1/history'] }) },
  );
}

describe('WorkflowExecutionHistoryPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('loads the workflow, stats, and executions and renders them', async () => {
    mockHappyPath();
    renderPage();

    // Header shows the workflow name (appears in breadcrumb + heading).
    expect((await screen.findAllByText(/Nightly Sync/)).length).toBeGreaterThan(0);
    // Stats card total.
    expect(await screen.findByText('7')).toBeTruthy();
    // Execution row status chip.
    expect(await screen.findByText('completed')).toBeTruthy();
    // Truncated execution id appears in the row.
    expect(await screen.findByText(/exec-abc/)).toBeTruthy();
  });

  it('shows an error with a Retry control when loading fails', async () => {
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/workflows/wf1') return Promise.reject(new Error('boom'));
      if (url === '/workflows/wf1/executions') return Promise.resolve(pageOf([]));
      return Promise.resolve({ data: {} });
    });
    renderPage();

    expect(await screen.findByText('Failed to load execution history')).toBeTruthy();
    expect(screen.getByRole('button', { name: /retry/i })).toBeTruthy();
  });

  it('fetches execution detail when a row is opened', async () => {
    mockHappyPath();
    renderPage();

    const viewButton = await screen.findByRole('button', { name: 'View Details' });
    fireEvent.click(viewButton);

    await waitFor(() => {
      expect(mockedApiClient.get).toHaveBeenCalledWith(
        '/workflows/wf1/executions/exec-abcdef12',
      );
    });
    // The detail dialog opens and renders.
    expect(await screen.findByRole('dialog')).toBeTruthy();
  });

  it('counts every run and reaches those past the newest 100', async () => {
    serveRuns(rowsOf(101, (n) => run(n)), { ...STATS, total_executions: 100 });
    renderPage();

    expect(await screen.findByText(/1.10 of 101/)).toBeTruthy();
    // The card says how many there are, and what the others were counted over.
    expect(screen.getByText('101')).toBeTruthy();
    expect(screen.getByText(/cover the newest 100 runs/)).toBeTruthy();

    for (let page = 2; page <= 11; page++) {
      const first = `r${String(page * 10 - 9).padStart(4, '0')}`;
      fireEvent.click(screen.getByRole('button', { name: /next page/i }));
      expect(await screen.findByText(new RegExp(first))).toBeTruthy();
    }
    expect(screen.getByText(/101.101 of 101/)).toBeTruthy();
    expect(screen.queryByText(/can be listed/)).toBeNull();
  });

  it('filters by status over all runs, and starts at the first page', async () => {
    serveRuns(rowsOf(130, (n) => run(n, n > 120 ? 'failed' : 'completed')));
    renderPage();
    await screen.findByText(/1.10 of 130/);
    fireEvent.click(screen.getByRole('button', { name: /next page/i }));
    await screen.findByText(/11.20 of 130/);

    await filterByStatus('Failed');

    expect(await screen.findByText(/1.10 of 10$/)).toBeTruthy();
    expect(screen.getByText(/r0121/)).toBeTruthy();
    expect(within(screen.getByRole('table')).queryByText('completed')).toBeNull();
    // The card still counts the runs of every status.
    expect(screen.getByText('130')).toBeTruthy();
  });

  it('keeps a filtered list up to date while a run is going', async () => {
    const runs = [run(2, 'running'), run(1)];
    serveRuns(runs);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderPage();
      await screen.findByText(/r0002/);
      await filterByStatus('Completed');
      expect(await screen.findByText(/1.1 of 1$/)).toBeTruthy();

      runs[0] = run(2);
      await vi.advanceTimersByTimeAsync(POLLING_INTERVALS.EXECUTION_HISTORY);

      expect(await screen.findByText(/1.2 of 2$/)).toBeTruthy();
      expect(screen.getByText(/r0002/)).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });

  it('steps back when the page it is on is gone', async () => {
    const runs = rowsOf(11, (n) => run(n));
    serveRuns(runs);
    renderPage();
    await screen.findByText(/1.10 of 11/);
    fireEvent.click(screen.getByRole('button', { name: /next page/i }));
    await screen.findByText(/r0011/);

    runs.splice(3);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));

    expect(await screen.findByText(/1.3 of 3/)).toBeTruthy();
    expect(screen.getByText(/r0001/)).toBeTruthy();
  });

  it('says so when the server lists only the newest runs', async () => {
    serveRuns(rowsOf(20, (n) => run(n)));
    renderPage({ pagination_workflow_executions_fetch_limit: 20 });

    expect(await screen.findByText(/only the newest 20 runs can be listed/i)).toBeTruthy();
  });

  it('asks for no more rows than the server gives on a page', async () => {
    serveRuns(rowsOf(12, (n) => run(n)));
    renderPage({ pagination_max_page_size: 5 });

    expect(await screen.findByText(/1.5 of 12/)).toBeTruthy();
    expect(mockedApiClient.get).toHaveBeenCalledWith('/workflows/wf1/executions', {
      params: { page: 1, page_size: 5, status: undefined },
    });
  });
});
