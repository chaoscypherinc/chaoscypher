// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { installApiClientMock } from '../../../test/mocks/apiClient';
import { apiClient } from '../../../services/api/client';
import type { ChunkCitationSummary } from '../../../types';
import ChunkCitation from '../ChunkCitation';

vi.mock('../../../services/api/client', () => ({ ...installApiClientMock(), API_BASE: '/api/v1' }));

const get = vi.mocked(apiClient.get);

const citation = (page: number, extra: Partial<ChunkCitationSummary> = {}) =>
  ({
    chunk_id: `chunk-${page}`,
    sentence_refs: 'S1',
    label: `page ${page}`,
    source_id: 'src-1',
    page_number: page,
    has_vision_image: true,
    ...extra,
  }) as ChunkCitationSummary;

function renderChips(citations: ChunkCitationSummary[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        {citations.map((c) => (
          <ChunkCitation key={c.chunk_id} citation={c} />
        ))}
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('ChunkCitation images', () => {
  beforeEach(() => {
    get.mockReset();
    get.mockResolvedValue({
      data: [1, 2].map((n) => ({
        filename: `page_${n}.png`,
        url: `/sources/src-1/images/page_${n}.png`,
      })),
    } as never);
  });

  it('asks for the images of a source once, however many chips show them', async () => {
    renderChips([citation(1), citation(2), citation(9)]);
    const src = async (page: number) =>
      (await screen.findByRole('img', { name: `page ${page}` })).getAttribute('src');
    expect(await src(1)).toBe('/api/v1/sources/src-1/images/page_1.png');
    expect(await src(2)).toBe('/api/v1/sources/src-1/images/page_2.png');
    // No render of page 9: the first image stands in.
    expect(await src(9)).toBe('/api/v1/sources/src-1/images/page_1.png');
    expect(get).toHaveBeenCalledTimes(1);
  });

  it('keeps the document icon for text chunks and when the list fails', async () => {
    get.mockRejectedValue(new Error('gone'));
    renderChips([citation(1), citation(2, { has_vision_image: false })]);
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(screen.getAllByTestId('DescriptionIcon')).toHaveLength(2);
  });
});
