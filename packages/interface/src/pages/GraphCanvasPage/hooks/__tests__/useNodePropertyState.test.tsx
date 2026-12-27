// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Tests for useNodePropertyState — the selected-node editor state hook.
 *
 * Pins the behaviour across the TanStack Query migration: it seeds the editor
 * from the (minimal) canvas node data, then overlays the richer
 * properties/tags from the full-node query and loads the template for property
 * field definitions. Mocks at the apiClient layer so the real `templateApi` /
 * `nodeApi` services and the `useTemplate` / `useNode` hooks run unchanged.
 */

import type { ReactNode } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { installApiClientMock } from '../../../../test/mocks/apiClient';
import { useNodePropertyState } from '../useNodePropertyState';
import type { GraphNodeData } from '../../types';
import { SOURCE_GROUP_PREFIX, unresolvedBucketId } from '../../types';
import { apiClient } from '../../../../services/api/client';

/** The hub for unresolved nodes with no known source. */
const UNRESOLVED_BUCKET_ID = unresolvedBucketId(null);

vi.mock('../../../../services/api/client', () => installApiClientMock());

const mockedApiClient = apiClient as unknown as ReturnType<
  typeof installApiClientMock
>['apiClient'];

function makeWrapper(): React.FC<{ children: ReactNode }> {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return function Wrapper({ children }) {
    return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  };
}

const SELECTED: GraphNodeData = {
  nodeId: 'n-1',
  title: 'Canvas Title',
  content: { canvasProp: 'canvas' },
  templateId: 'tpl-1',
  tags: ['canvas-tag'],
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-02T00:00:00Z',
};

describe('useNodePropertyState', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('seeds the editor from the minimal canvas node data', () => {
    mockedApiClient.get.mockResolvedValue({ data: {} });
    const { result } = renderHook(() => useNodePropertyState(SELECTED), {
      wrapper: makeWrapper(),
    });

    expect(result.current.nodeTitle).toBe('Canvas Title');
    expect(result.current.nodeProperties).toEqual({ canvasProp: 'canvas' });
    expect(result.current.nodeTags).toEqual(['canvas-tag']);
    expect(result.current.hasChanges).toBe(false);
  });

  it('loads the template and overlays full-node properties/tags', async () => {
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/templates/tpl-1') {
        return Promise.resolve({ data: { id: 'tpl-1', name: 'Person', template_type: 'node', properties: [], is_system: false } });
      }
      if (url === '/nodes/n-1') {
        return Promise.resolve({
          data: { id: 'n-1', properties: { rich: 'value' }, tags: ['server-tag'] },
        });
      }
      return Promise.resolve({ data: {} });
    });

    const { result } = renderHook(() => useNodePropertyState(SELECTED), {
      wrapper: makeWrapper(),
    });

    await waitFor(() => expect(result.current.template?.name).toBe('Person'));
    await waitFor(() => expect(result.current.nodeProperties).toEqual({ rich: 'value' }));
    expect(result.current.nodeTags).toEqual(['server-tag']);
  });

  it('names only what changed, and markSaved drops what was sent', () => {
    mockedApiClient.get.mockResolvedValue({ data: {} });
    const { result } = renderHook(() => useNodePropertyState(SELECTED), {
      wrapper: makeWrapper(),
    });

    expect(result.current.hasChanges).toBe(false);
    act(() => result.current.handlePropertyChange('canvasProp', 'edited'));
    expect(result.current.hasChanges).toBe(true);
    expect(result.current.nodeProperties).toEqual({ canvasProp: 'edited' });

    const sent = result.current.edits;
    expect(sent).toEqual({ properties: { canvasProp: 'edited' } });
    act(() => result.current.setNodeTitle('Typed while saving'));
    act(() => result.current.markSaved('n-1', sent));
    expect(result.current.edits).toEqual({ label: 'Typed while saving' });
    expect(result.current.hasChanges).toBe(true);
  });

  it('keeps unsaved typing when the full node arrives after it', async () => {
    let answer: (node: unknown) => void = () => {};
    mockedApiClient.get.mockImplementation((url: string) =>
      url === '/nodes/n-1'
        ? new Promise((resolve) => {
            answer = (data) => resolve({ data });
          })
        : Promise.resolve({ data: {} }),
    );
    const { result } = renderHook(() => useNodePropertyState(SELECTED), {
      wrapper: makeWrapper(),
    });
    act(() => result.current.handlePropertyChange('role', 'typed'));
    act(() => result.current.setNodeTitle('Typed title'));

    act(() => answer({ id: 'n-1', label: 'Stored', properties: { role: 'stored', age: 4 } }));

    await waitFor(() => expect(result.current.nodeProperties).toEqual({ role: 'typed', age: 4 }));
    expect(result.current.nodeTitle).toBe('Typed title');
    expect(result.current.edits).toEqual({ label: 'Typed title', properties: { role: 'typed' } });
  });

  it('drops the edits when another node is selected', () => {
    mockedApiClient.get.mockResolvedValue({ data: {} });
    const { result, rerender } = renderHook(({ node }) => useNodePropertyState(node), {
      wrapper: makeWrapper(),
      initialProps: { node: SELECTED },
    });
    act(() => result.current.setNodeTitle('Typed'));
    rerender({ node: { ...SELECTED, nodeId: 'n-2', title: 'Other' } });
    expect(result.current.nodeTitle).toBe('Other');
    expect(result.current.hasChanges).toBe(false);
  });

  it('adds and removes tags', () => {
    mockedApiClient.get.mockResolvedValue({ data: {} });
    const { result } = renderHook(() => useNodePropertyState(SELECTED), {
      wrapper: makeWrapper(),
    });

    act(() => result.current.setNewTag('extra'));
    act(() => result.current.handleAddTag());
    expect(result.current.nodeTags).toContain('extra');
    expect(result.current.hasChanges).toBe(true);

    act(() => result.current.handleDeleteTag('extra'));
    expect(result.current.nodeTags).not.toContain('extra');
  });

  it.each([UNRESOLVED_BUCKET_ID, `${SOURCE_GROUP_PREFIX}src-1`])(
    'never fetches a node or template for the synthetic node %s',
    async (id) => {
      mockedApiClient.get.mockResolvedValue({ data: {} });
      const synthetic: GraphNodeData = { ...SELECTED, nodeId: id, templateId: '__hub__' };
      const { result } = renderHook(() => useNodePropertyState(synthetic), {
        wrapper: makeWrapper(),
      });
      // Let any query that would have been enabled start.
      await act(async () => {
        await Promise.resolve();
      });
      expect(mockedApiClient.get).not.toHaveBeenCalled();
      expect(result.current.template).toBeNull();
    },
  );

  it('returns an empty template and pristine state when no node is selected', () => {
    mockedApiClient.get.mockResolvedValue({ data: {} });
    const { result } = renderHook(() => useNodePropertyState(null), {
      wrapper: makeWrapper(),
    });

    expect(result.current.template).toBeNull();
    expect(result.current.nodeTitle).toBe('');
    expect(result.current.nodeProperties).toEqual({});
    expect(result.current.nodeTags).toEqual([]);
  });
});
