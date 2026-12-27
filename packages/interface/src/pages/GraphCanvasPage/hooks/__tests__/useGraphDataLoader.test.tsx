// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import Graph from 'graphology';
import type { NodeAttributes, EdgeAttributes, LayoutType } from '../../types';
import { graphApi } from '../../../../services/api/graph';
import { useGraphDataLoader } from '../useGraphDataLoader';

vi.mock('../../../../services/api/graph', () => ({
  graphApi: {
    fetchCanvasData: vi.fn(async () => ({
      truncated: false,
      nodes: [{ id: 'n1', template_id: 't', label: 'One', source_id: 's1' }],
      edges: [],
      templates: [],
    })),
  },
}));

describe('useGraphDataLoader', () => {
  it('calls onLoaded after every load, the first and each reload (a source-filter change)', async () => {
    const graph = new Graph<NodeAttributes, EdgeAttributes>({ type: 'directed' });
    const seen: number[] = [];
    const onLoaded = vi.fn((g: Graph<NodeAttributes, EdgeAttributes>) => {
      seen.push(g.order);
    });
    const { result } = renderHook(() =>
      useGraphDataLoader({
        graph,
        applyLayout: async () => {},
        layoutType: 'manual',
        onLoaded,
      }),
    );

    await act(async () => {
      await result.current.loadGraphData();
    });
    // A reload clears and repopulates the graph; whatever hung off it (the
    // source roots) must be rebuilt, so onLoaded runs again.
    await act(async () => {
      await result.current.loadGraphData();
    });

    expect(onLoaded).toHaveBeenCalledTimes(2);
    expect(seen).toEqual([1, 1]);
  });

  it.each<LayoutType>(['mindmap', 'force', 'grid', 'radial', 'hierarchical'])(
    'lays the graph out again on a reload in the %s layout',
    async (layoutType) => {
      const graph = new Graph<NodeAttributes, EdgeAttributes>({ type: 'directed' });
      const applyLayout = vi.fn(async () => {});
      const { result } = renderHook(() => useGraphDataLoader({ graph, applyLayout, layoutType }));

      await act(async () => {
        await result.current.loadGraphData();
      });
      await act(async () => {
        await result.current.loadGraphData();
      });

      expect(applyLayout.mock.calls).toEqual([[layoutType], [layoutType]]);
    },
  );

  it('says how much is shown when the server left some out, and stops when a filter fits', async () => {
    const whole = { truncated: false, nodes: [], edges: [], templates: [], total_nodes: 0, total_edges: 0 };
    vi.mocked(graphApi.fetchCanvasData)
      .mockResolvedValueOnce({ ...whole, truncated: true, total_nodes: 5000, total_edges: 12 })
      .mockResolvedValueOnce(whole);
    const graph = new Graph<NodeAttributes, EdgeAttributes>({ type: 'directed' });
    const { result } = renderHook(() =>
      useGraphDataLoader({ graph, applyLayout: async () => {}, layoutType: 'manual' }),
    );

    await act(async () => {
      await result.current.loadGraphData();
    });
    expect(result.current.cutTo).toEqual({ nodes: 5000, edges: 12 });

    await act(async () => {
      await result.current.loadGraphData();
    });
    expect(result.current.cutTo).toBeNull();
  });
});
