// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * TriggersPage smoke tests.
 *
 * Covers the list render path and the optimistic-toggle mutation,
 * including the rollback-on-error behaviour the new TanStack hook
 * gives us (the previous local-state implementation silently left
 * the UI in the wrong state on PATCH failure).
 */

import { describe, it, expect, vi } from 'vitest';
import { render, waitFor, fireEvent, screen } from '@testing-library/react';
import { Routes, Route } from 'react-router';
import { installApiClientMock } from '../../test/mocks/apiClient';
import { pageOf, rowsOf } from '../../test/mocks/listEndpoint';
import { makeWrapper } from '../../test/renderWithProviders';
import TriggersPage from '../TriggersPage';
import { apiClient } from '../../services/api/client';

vi.mock('../../services/api/client', () => installApiClientMock());

interface FakeTrigger {
  id: string;
  name: string;
  event_source: string;
  workflow_id: string;
  filters: Record<string, unknown>;
  workflow_inputs: Record<string, unknown> | null;
  enabled: boolean;
  priority: number;
  created_at: string;
  updated_at: string;
}

function makeFakeTrigger(overrides: Partial<FakeTrigger> = {}): FakeTrigger {
  return {
    id: 't1',
    name: 'Test trigger',
    event_source: 'node.create',
    workflow_id: 'wf1',
    filters: {},
    workflow_inputs: null,
    enabled: false,
    priority: 100,
    created_at: '2026-05-17T00:00:00Z',
    updated_at: '2026-05-17T00:00:00Z',
    ...overrides,
  };
}

const mockedApiClient = apiClient as unknown as ReturnType<typeof installApiClientMock>['apiClient'];

describe('TriggersPage', () => {
  it('renders the trigger list from useTriggers', async () => {
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/triggers') {
        return Promise.resolve({ data: { data: [makeFakeTrigger()] } });
      }
      if (url === '/workflows') {
        return Promise.resolve({ data: { data: [{ id: 'wf1', name: 'My Workflow' }] } });
      }
      return Promise.resolve({ data: {} });
    });

    render(
      <Routes>
        <Route path="/triggers" element={<TriggersPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/triggers'] }) },
    );

    await waitFor(() => {
      expect(screen.getByText('Test trigger')).toBeTruthy();
    });
  });

  it('optimistically toggles enabled and rolls back on PATCH failure', async () => {
    const trigger = makeFakeTrigger({ enabled: false });
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/triggers') {
        return Promise.resolve({ data: { data: [trigger] } });
      }
      if (url === '/workflows') {
        return Promise.resolve({ data: { data: [{ id: 'wf1', name: 'My Workflow' }] } });
      }
      return Promise.resolve({ data: {} });
    });

    mockedApiClient.patch.mockRejectedValueOnce(new Error('Server boom'));

    render(
      <Routes>
        <Route path="/triggers" element={<TriggersPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/triggers'] }) },
    );

    // Wait for the row to render
    const toggle = await screen.findByRole('switch');
    expect((toggle as HTMLInputElement).checked).toBe(false);

    // Click the toggle → optimistic flip to checked
    fireEvent.click(toggle);

    // Rollback fires after PATCH rejects + invalidateQueries re-fetches.
    // Final state: checked=false (matches server truth).
    await waitFor(() => {
      const refreshed = screen.getByRole('switch') as HTMLInputElement;
      expect(refreshed.checked).toBe(false);
    });

    // The error banner surfaces the failure.
    await waitFor(() => {
      expect(screen.getByText(/server boom/i)).toBeTruthy();
    });
  });

  it('event-source filter options match real trigger values', async () => {
    // Real triggers carry backend EventSource enum values like 'node.create'
    // (regression: the filter used to list nonexistent names like
    // 'node.created' so it could never match anything).
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/triggers') {
        return Promise.resolve({
          data: { data: [makeFakeTrigger({ event_source: 'node.create' })] },
        });
      }
      if (url === '/workflows') {
        return Promise.resolve({ data: { data: [{ id: 'wf1', name: 'My Workflow' }] } });
      }
      return Promise.resolve({ data: {} });
    });

    render(
      <Routes>
        <Route path="/triggers" element={<TriggersPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/triggers'] }) },
    );

    await screen.findByText('Test trigger');

    // Open the Event Source filter and pick the option matching the trigger.
    const select = screen.getByRole('combobox', { name: /event source/i });
    fireEvent.mouseDown(select);
    const nodeCreatedOption = await screen.findByRole('option', { name: 'Node Created' });
    fireEvent.click(nodeCreatedOption);

    // The trigger's real event_source value matches the filter → still shown.
    await waitFor(() => {
      expect(screen.getByText('Test trigger')).toBeTruthy();
    });

    // Switching to a non-matching source hides the trigger.
    fireEvent.mouseDown(screen.getByRole('combobox', { name: /event source/i }));
    const edgeCreatedOption = await screen.findByRole('option', { name: 'Edge Created' });
    fireEvent.click(edgeCreatedOption);

    await waitFor(() => {
      expect(screen.queryByText('Test trigger')).toBeNull();
    });
  });

  it('shows a toggle failure again after the same message was dismissed', async () => {
    const trigger = makeFakeTrigger({ enabled: false });
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/triggers') {
        return Promise.resolve({ data: { data: [trigger] } });
      }
      if (url === '/workflows') {
        return Promise.resolve({ data: { data: [{ id: 'wf1', name: 'My Workflow' }] } });
      }
      return Promise.resolve({ data: {} });
    });
    mockedApiClient.patch.mockRejectedValue(new Error('Server boom'));

    render(
      <Routes>
        <Route path="/triggers" element={<TriggersPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/triggers'] }) },
    );

    fireEvent.click(await screen.findByRole('switch'));
    await screen.findByText(/server boom/i);
    fireEvent.click(screen.getByRole('button', { name: /close/i }));
    await waitFor(() => {
      expect(screen.queryByText(/server boom/i)).toBeNull();
    });

    // The second failure has the same message. It was compared with the
    // dismissed one and suppressed: the switch rolled back with no word why.
    fireEvent.click(screen.getByRole('switch'));
    await screen.findByText(/server boom/i);
  });

  it('keeps a dismissed query-sourced error dismissed on re-render', async () => {
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/triggers') {
        return Promise.reject(new Error('trigger list boom'));
      }
      if (url === '/workflows') {
        return Promise.resolve({ data: { data: [] } });
      }
      return Promise.resolve({ data: {} });
    });

    render(
      <Routes>
        <Route path="/triggers" element={<TriggersPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/triggers'] }) },
    );

    // Query error surfaces in the closable alert.
    await screen.findByText(/trigger list boom/i);

    // Dismiss it — it must not immediately re-render (regression: onClose
    // only cleared local error state, so the query error reappeared).
    fireEvent.click(screen.getByRole('button', { name: /close/i }));

    await waitFor(() => {
      expect(screen.queryByText(/trigger list boom/i)).toBeNull();
    });

    // Force a re-render via unrelated state (typing in the search box) and
    // confirm the dismissed error stays gone.
    fireEvent.change(screen.getByLabelText(/search triggers/i), {
      target: { value: 'abc' },
    });
    expect(screen.queryByText(/trigger list boom/i)).toBeNull();
  });

  it('shows and names a trigger and a workflow past the first page of each list', async () => {
    const workflows = rowsOf(120, (n) => ({ id: `wf${n}`, name: `Workflow number ${n}` }));
    const triggers = rowsOf(120, (n) =>
      makeFakeTrigger({ id: `t${n}`, name: `Trigger number ${n}`, workflow_id: 'wf119' }),
    );
    mockedApiClient.get.mockImplementation((url: string, config?: { params?: { page?: number } }) => {
      if (url === '/triggers') return Promise.resolve(pageOf(triggers, config?.params));
      if (url === '/workflows') return Promise.resolve(pageOf(workflows, config?.params));
      return Promise.resolve({ data: {} });
    });

    render(
      <Routes>
        <Route path="/triggers" element={<TriggersPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/triggers'] }) },
    );
    // Searched while the list loads: 120 rows are slow to draw in jsdom.
    fireEvent.change(screen.getByLabelText(/search triggers/i), {
      target: { value: 'Trigger number 119' },
    });

    expect(await screen.findByText('Trigger number 119')).toBeTruthy();
    expect(await screen.findByText(/Workflow number 119/)).toBeTruthy();
  });
});
