// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import type { GraphEdgeData, GraphNodeData } from '../../types';
import { useGraphSelection } from '../useGraphSelection';

const navigate = vi.hoisted(() => vi.fn());
vi.mock('react-router', () => ({ useNavigate: () => navigate }));

function node(nodeId: string, extra: Partial<GraphNodeData> = {}): GraphNodeData {
  return {
    nodeId, title: nodeId, content: {}, templateId: 't', tags: [], createdAt: '', updatedAt: '',
    ...extra,
  };
}

const EDGE: GraphEdgeData = {
  edgeId: 'e1', sourceId: 'a', targetId: 'b', templateId: 't', label: 'knows',
  properties: {}, createdAt: '', updatedAt: '',
};

describe('useGraphSelection', () => {
  it('opening the editor on a node selects that node, not the one selected before', () => {
    // The panel saves and deletes by selectedNodeId. Opening node B's form
    // while A stayed selected wrote B's fields onto A.
    const { result } = renderHook(() => useGraphSelection());
    act(() => result.current.handleNodeClick('a', node('a')));
    act(() => result.current.openNodeEditor('b', node('b')));

    expect(result.current.selectedNodeId).toBe('b');
    expect(result.current.selectedNodeData?.nodeId).toBe('b');
    expect(result.current.isPropertiesPanelOpen).toBe(true);
  });

  it('opening the editor on a node clears an edge selection', () => {
    const { result } = renderHook(() => useGraphSelection());
    act(() => result.current.handleEdgeClick('e1', EDGE));
    act(() => result.current.openNodeEditor('b', node('b')));

    expect(result.current.selectedEdgeId).toBeNull();
    expect(result.current.selectedNodeId).toBe('b');
  });

  it('selecting an edge clears the node selection and opens the panel', () => {
    const { result } = renderHook(() => useGraphSelection());
    act(() => result.current.handleNodeClick('a', node('a')));
    act(() => result.current.handleEdgeClick('e1', EDGE));

    expect(result.current.selectedEdgeId).toBe('e1');
    expect(result.current.selectedNodeId).toBeNull();
    expect(result.current.selectedNodeData).toBeNull();
    expect(result.current.isPropertiesPanelOpen).toBe(true);
  });

  it('views a node\'s home source at /sources/:id', () => {
    // The canvas payload carries the home source as sourceDocumentId; its
    // content holds only pipeline flags.
    const { result } = renderHook(() => useGraphSelection());
    act(() => result.current.handleViewSourceDocument(node('a', { sourceDocumentId: 'src-1' })));
    expect(navigate).toHaveBeenCalledWith('/sources/src-1');
  });

  it('does not navigate for a node with no home source', () => {
    navigate.mockClear();
    const { result } = renderHook(() => useGraphSelection());
    act(() => result.current.handleViewSourceDocument(node('a')));
    expect(navigate).not.toHaveBeenCalled();
  });
});
