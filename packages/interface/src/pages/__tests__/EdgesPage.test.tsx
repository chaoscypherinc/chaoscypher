// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, it, expect, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Routes, Route } from 'react-router';
import { installApiClientMock } from '../../test/mocks/apiClient';
import { makeWrapper } from '../../test/renderWithProviders';
import EdgesPage from '../EdgesPage';
import { apiClient } from '../../services/api/client';

vi.mock('../../services/api/client', () => installApiClientMock());

const page = (data: unknown[]) => ({
  data: { data, pagination: { total: data.length, page: 1, page_size: 50, total_pages: 1, has_next: false, has_prev: false } },
});

describe('EdgesPage', () => {
  it('renders the Relationships page heading once loading settles', async () => {
    render(
      <Routes>
        <Route path="/edges" element={<EdgesPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/edges'] }) },
    );

    // The page shows a full-page LoadingState until the initial data fetch
    // resolves, so wait for the page's own "Relationships" heading to appear.
    // This proves the page mounted, finished loading, and rendered its real
    // content (not a blank screen, the loading spinner, or a different page).
    const heading = await screen.findByRole('heading', { name: /relationships/i });
    expect(heading).toBeInTheDocument();
  });

  it('names the two entities of a row, and finds others by name, without loading every entity', async () => {
    const people = [
      { id: 'n1', template_id: 'person', label: 'Ada' },
      { id: 'n2', template_id: 'org', label: 'Acme' },
      { id: 'n900', template_id: 'person', label: 'Zoe' },
    ];
    const get = vi.mocked(apiClient.get);
    get.mockReset();
    vi.mocked(apiClient.post).mockClear();
    get.mockImplementation((async (url: string, config?: { params?: Record<string, unknown> }) => {
      if (url === '/edges') {
        return page([{
          id: 'e1', template_id: 'works_at', source_node_id: 'n1', target_node_id: 'gone',
          label: 'works at', properties: {}, created_at: '2026-01-02T03:04:05Z',
          source_node: people[0], target_node: null,
        }]);
      }
      if (url === '/nodes') {
        const search = String(config?.params?.search ?? '').toLowerCase();
        // The first page of a graph too large to load: Zoe is not on it.
        const found = search ? people.filter((n) => n.label.toLowerCase().includes(search)) : people.slice(0, 2);
        return { data: { data: found, pagination: { ...page(found).data.pagination, total: search ? found.length : 90000, has_next: !search } } };
      }
      if (url === '/templates') {
        return page([{ id: 'works_at', name: 'Works at', template_type: 'edge', properties: [] }]);
      }
      return { data: {} };
    }) as typeof apiClient.get);

    render(
      <Routes>
        <Route path="/edges" element={<EdgesPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/edges'] }) },
    );

    expect(await screen.findByText('Ada')).toBeInTheDocument();
    // An entity that is gone goes by its id.
    expect(screen.getByText('gone')).toBeInTheDocument();
    const nodeCalls = () => get.mock.calls.filter(([url]) => url === '/nodes');
    expect(nodeCalls()).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: 'Create Relationship' }));
    const pick = async (field: RegExp, text: string, name: string) => {
      const input = await screen.findByRole('combobox', { name: field });
      // As when typing: a field without the focus puts its own text back.
      act(() => input.focus());
      fireEvent.change(input, { target: { value: text } });
      // The matches of an earlier text are not offered for this one.
      expect(screen.getByText('Loading…')).toBeInTheDocument();
      expect(screen.queryByRole('option')).not.toBeInTheDocument();
      fireEvent.click(await screen.findByRole('option', { name }));
    };
    await pick(/Source Entity/, 'zo', 'Zoe');
    await pick(/Target Entity/, 'acm', 'Acme');
    expect(screen.getByRole('combobox', { name: /Source Entity/ })).toHaveValue('Zoe');
    fireEvent.change(screen.getByLabelText(/^Label/), { target: { value: 'joined' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(apiClient.post).toHaveBeenCalled());
    expect(apiClient.post).toHaveBeenCalledWith('/edges', {
      template_id: 'works_at', source_node_id: 'n900', target_node_id: 'n2', label: 'joined', properties: {},
    });
    // Only ever a first page: no walk over the 90,000.
    for (const [, config] of nodeCalls()) {
      expect((config as { params: Record<string, unknown> }).params.page).toBe(1);
    }
  });

  it('an edit of the label sends the label alone', async () => {
    // The update replaces the whole property bag: one sent from a list row
    // erased what the row lacked, or what was saved since the list loaded.
    const stored = { inverse_of: 'employs', confidence: 0.9 };
    const get = vi.mocked(apiClient.get);
    get.mockImplementation((async (url: string) => {
      if (url === '/edges') {
        return page([{
          id: 'e1', template_id: 'works_at', source_node_id: 'n1', target_node_id: 'n2',
          label: 'works at', properties: stored, created_at: '2026-01-02T03:04:05Z',
        }]);
      }
      if (url === '/nodes') {
        return page([
          { id: 'n1', template_id: 'person', label: 'Ada' },
          { id: 'n2', template_id: 'org', label: 'Acme' },
        ]);
      }
      if (url === '/templates') {
        return page([{ id: 'works_at', name: 'Works at', template_type: 'edge', properties: [] }]);
      }
      return { data: {} };
    }) as typeof apiClient.get);

    render(
      <Routes>
        <Route path="/edges" element={<EdgesPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/edges'] }) },
    );

    fireEvent.click(await screen.findByRole('button', { name: 'Edit edge' }));
    fireEvent.change(await screen.findByLabelText(/Label/), { target: { value: 'employed by' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Save' }));

    await waitFor(() => expect(apiClient.patch).toHaveBeenCalled());
    expect(apiClient.patch).toHaveBeenCalledWith('/edges/e1', { label: 'employed by' });

    const edgeListCalls = get.mock.calls.filter(([url]) => url === '/edges');
    expect(edgeListCalls.length).toBeGreaterThan(0);
    for (const [, config] of edgeListCalls) {
      expect((config as { params?: Record<string, unknown> }).params).not.toHaveProperty('minimal');
    }
  });
});
