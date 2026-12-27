// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * ToolsPage smoke tests.
 *
 * Covers list render, the delete-mutation invalidation path, duplicating a tool
 * and a list longer than one page.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, waitFor, screen, fireEvent } from '@testing-library/react';
import { Routes, Route } from 'react-router';
import { installApiClientMock } from '../../test/mocks/apiClient';
import { pageOf, rowsOf } from '../../test/mocks/listEndpoint';
import { makeWrapper } from '../../test/renderWithProviders';
import ToolsPage from '../ToolsPage';
import { apiClient } from '../../services/api/client';

vi.mock('../../services/api/client', () => installApiClientMock());

const mockedApiClient = apiClient as unknown as ReturnType<typeof installApiClientMock>['apiClient'];

function makeUserTool(overrides: Record<string, unknown> = {}) {
  return {
    id: 'ut1',
    database_name: 'test-db',
    name: 'My user tool',
    description: 'A custom tool',
    system_tool_id: 'st1',
    configuration: {},
    tags: ['foo'],
    is_active: true,
    created_at: '2026-05-17T00:00:00Z',
    updated_at: '2026-05-17T00:00:00Z',
    ...overrides,
  };
}

describe('ToolsPage', () => {
  it('renders system and user tool lists', async () => {
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/tools/system') {
        return Promise.resolve({
          data: [
            { id: 'st1', category: 'web', icon: null, name: 'Search', description: 'Search the web', input_schema: {}, output_schema: {}, version: '1.0', is_active: true },
          ],
        });
      }
      if (url === '/tools') {
        return Promise.resolve({ data: { data: [makeUserTool()] } });
      }
      return Promise.resolve({ data: {} });
    });

    render(
      <Routes>
        <Route path="/tools" element={<ToolsPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/tools'] }) },
    );

    // Tool description (the system tool's body) is the most specific match.
    await waitFor(() => {
      expect(screen.getByText('Search the web')).toBeTruthy();
    });

    // Switch to user tools tab
    const myToolsTab = screen.getByRole('tab', { name: /my tools/i });
    fireEvent.click(myToolsTab);

    await waitFor(() => {
      expect(screen.getByText('My user tool')).toBeTruthy();
    });
  });

  it('invokes DELETE through the mutation when delete is confirmed', async () => {
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/tools/system') {
        return Promise.resolve({ data: [] });
      }
      if (url === '/tools') {
        return Promise.resolve({ data: { data: [makeUserTool()] } });
      }
      return Promise.resolve({ data: {} });
    });
    mockedApiClient.delete.mockResolvedValue({ data: {} });

    render(
      <Routes>
        <Route path="/tools" element={<ToolsPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/tools'] }) },
    );

    // Switch to user tools tab
    const myToolsTab = await screen.findByRole('tab', { name: /my tools/i });
    fireEvent.click(myToolsTab);

    // Wait for user tool to render
    await screen.findByText('My user tool');

    // Click delete (aria-label varies; the icon button is the third button on the card).
    // We trigger the underlying handler by querying for the trash icon's button.
    const cardButtons = screen.getAllByRole('button');
    const deleteButton = cardButtons.find((b) => b.querySelector('[data-testid="DeleteIcon"]'));
    expect(deleteButton).toBeTruthy();
    fireEvent.click(deleteButton!);

    // Confirm in the dialog
    const confirmButton = await screen.findByRole('button', { name: /confirm|delete/i });
    fireEvent.click(confirmButton);

    await waitFor(() => {
      expect(mockedApiClient.delete).toHaveBeenCalledWith('/tools/ut1');
    });
  });

  it('keeps a dismissed query-sourced error dismissed on re-render', async () => {
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/tools/system') {
        return Promise.reject(new Error('tool list boom'));
      }
      if (url === '/tools') {
        return Promise.resolve({ data: { data: [] } });
      }
      return Promise.resolve({ data: {} });
    });

    render(
      <Routes>
        <Route path="/tools" element={<ToolsPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/tools'] }) },
    );

    // Query error surfaces in the closable alert.
    await screen.findByText(/tool list boom/i);

    // Dismiss it — it must not immediately re-render (regression: onClose
    // only cleared local error state, so the query error reappeared).
    fireEvent.click(screen.getByRole('button', { name: /close/i }));

    await waitFor(() => {
      expect(screen.queryByText(/tool list boom/i)).toBeNull();
    });

    // Force a re-render via unrelated state (typing in the search box) and
    // confirm the dismissed error stays gone.
    fireEvent.change(screen.getByLabelText(/search tools/i), {
      target: { value: 'abc' },
    });
    expect(screen.queryByText(/tool list boom/i)).toBeNull();
  });

  it('duplicates a tool by creating a copy of it as it is saved now', async () => {
    const listed = makeUserTool();
    // Changed elsewhere since the list was loaded.
    const saved = makeUserTool({ configuration: { top_k: 5 }, tags: ['foo', 'bar'], is_active: false });
    const tools = [listed];
    mockedApiClient.get.mockImplementation((url: string, config?: { params?: { page?: number } }) => {
      if (url === '/tools/system') return Promise.resolve({ data: [] });
      if (url === '/tools') return Promise.resolve(pageOf(tools, config?.params));
      if (url === '/tools/ut1') return Promise.resolve({ data: saved });
      return Promise.resolve({ data: {} });
    });
    mockedApiClient.post.mockReset();
    mockedApiClient.post.mockImplementation((url: string, body: Record<string, unknown>) => {
      if (url !== '/tools') return Promise.reject(new Error(`no such route: ${url}`));
      const copy = makeUserTool({ ...body, id: 'ut2' });
      tools.push(copy);
      return Promise.resolve({ data: copy });
    });

    render(
      <Routes>
        <Route path="/tools" element={<ToolsPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/tools'] }) },
    );
    fireEvent.click(await screen.findByRole('tab', { name: /my tools/i }));
    fireEvent.click(await screen.findByRole('button', { name: 'Duplicate tool' }));

    expect(await screen.findByText('My user tool (Copy)')).toBeTruthy();
    expect(mockedApiClient.post.mock.calls).toEqual([
      [
        '/tools',
        {
          name: 'My user tool (Copy)',
          description: 'A custom tool',
          system_tool_id: 'st1',
          configuration: { top_k: 5 },
          tags: ['foo', 'bar'],
          is_active: false,
        },
      ],
    ]);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('counts and searches every user tool, not the first page of them', async () => {
    const tools = rowsOf(120, (n) => makeUserTool({ id: `ut${n}`, name: `Tool ${n}` }));
    mockedApiClient.get.mockImplementation((url: string, config?: { params?: { page?: number } }) => {
      if (url === '/tools') return Promise.resolve(pageOf(tools, config?.params));
      return Promise.resolve({ data: [] });
    });

    render(
      <Routes>
        <Route path="/tools" element={<ToolsPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/tools'] }) },
    );

    const tab = await screen.findByText('My Tools (120)');
    // Searched before the tab opens: 120 cards are slow to draw in jsdom.
    fireEvent.change(screen.getByLabelText(/search tools/i), { target: { value: 'Tool 119' } });
    fireEvent.click(tab);
    expect(await screen.findByText('Tool 119')).toBeTruthy();
  });
});
