// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * The chat scope badge and panel load their sources through the shared query
 * cache, and the panel searches on the server.
 *
 * Before: each component looped `await sourcesApi.get(id)` serially with no
 * cache (badge + panel = two requests per id), and the panel fetched one page
 * of 100 and filtered it in the browser, so an older source could not be found.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

import ScopeBadge from '../ScopeBadge';
import ScopePanel from '../ScopePanel';
import { makeWrapper } from '../../../test/renderWithProviders';
import { sourcesApi } from '../../../services/api/sources';
import type { PaginatedSourcesResponse, Source, SourceSummary } from '../../../types';

vi.mock('../../../services/api/sources', () => ({
  sourcesApi: { get: vi.fn(), list: vi.fn() },
}));

const get = vi.mocked(sourcesApi.get);
const list = vi.mocked(sourcesApi.list);

function source(id: string): Source {
  return { id, title: `Title ${id}`, filename: `${id}.pdf`, file_type: 'pdf' } as unknown as Source;
}

function page(items: SourceSummary[], total: number): PaginatedSourcesResponse {
  return {
    data: items,
    pagination: {
      total,
      page: 1,
      page_size: 100,
      total_pages: Math.ceil(total / 100),
      has_next: total > items.length,
      has_prev: false,
    },
  };
}

function summary(id: string, title: string): SourceSummary {
  return { id, title, filename: `${id}.pdf`, created_at: '2026-01-01T00:00:00Z' } as SourceSummary;
}

const noop = async () => {};

beforeEach(() => {
  get.mockReset();
  list.mockReset();
  get.mockImplementation(async (id: string) => source(id));
});

describe('chat scope sources', () => {
  it('badge and panel showing one scope fetch each source once', async () => {
    list.mockResolvedValue(page([], 0));
    const ids = ['s1', 's2', 's3'];
    const Wrapper = makeWrapper();
    render(
      <Wrapper>
        <ScopeBadge sourceIds={ids} />
        <ScopePanel open onClose={() => {}} sourceIds={ids} onUpdateScope={noop} onClearScope={noop} />
      </Wrapper>,
    );

    expect(await screen.findByText('Title s3')).toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(3);
    expect(new Set(get.mock.calls.map(([id]) => id))).toEqual(new Set(ids));
  });

  it('panel search runs on the server and says when the list is partial', async () => {
    list.mockImplementation(async (params) =>
      params?.search
        ? page([summary('old', 'An old report')], 1)
        : page([summary('new', 'A new note')], 250),
    );
    const Wrapper = makeWrapper();
    render(
      <Wrapper>
        <ScopePanel open onClose={() => {}} sourceIds={[]} onUpdateScope={noop} onClearScope={noop} />
      </Wrapper>,
    );

    expect(await screen.findByText(/first 1 of 250/)).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('Filter sources...'), {
      target: { value: 'old' },
    });

    expect(await screen.findByText('An old report')).toBeInTheDocument();
    await waitFor(() =>
      expect(list).toHaveBeenCalledWith({ page_size: 100, search: 'old' }),
    );
    expect(screen.queryByText(/first \d+ of/)).not.toBeInTheDocument();
  });

  it('keeps the list up while the next search loads', async () => {
    let answer: (value: PaginatedSourcesResponse) => void = () => {};
    list.mockImplementation((params) =>
      params?.search
        ? new Promise((resolve) => { answer = resolve; })
        : Promise.resolve(page([summary('new', 'A new note')], 1)),
    );
    const Wrapper = makeWrapper();
    render(
      <Wrapper>
        <ScopePanel open onClose={() => {}} sourceIds={[]} onUpdateScope={noop} onClearScope={noop} />
      </Wrapper>,
    );
    await screen.findByText('A new note');
    fireEvent.change(screen.getByPlaceholderText('Filter sources...'), { target: { value: 'old' } });
    await waitFor(() => expect(list).toHaveBeenCalledWith({ page_size: 100, search: 'old' }));

    expect(screen.getByText('A new note')).toBeInTheDocument();
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();

    answer(page([], 0));
    expect(await screen.findByText('No matching sources')).toBeInTheDocument();
    expect(screen.queryByText('A new note')).not.toBeInTheDocument();
  });

  it('says one thing when the whole first page is already in scope', async () => {
    list.mockResolvedValue(page([summary('s1', 'Title s1')], 250));
    const Wrapper = makeWrapper();
    render(
      <Wrapper>
        <ScopePanel open onClose={() => {}} sourceIds={['s1']} onUpdateScope={noop} onClearScope={noop} />
      </Wrapper>,
    );

    expect(await screen.findByText(/first 1 of 250 are already added/)).toBeInTheDocument();
    expect(screen.queryByText(/Showing the first/)).not.toBeInTheDocument();
    expect(screen.queryByText('All sources already added')).not.toBeInTheDocument();
  });
});
