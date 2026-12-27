// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Tests for useWorkflowBuilder's tool schema lookups: which steps ask the
 * system tool endpoint, and that no step makes it ask without end.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { ReactFlowProvider, type Edge, type Node } from '@xyflow/react';
import { makeWrapper } from '../../../../test/renderWithProviders';
import { toolsApi } from '../../../../services/api/tools';
import type { WorkflowStepNodeData } from '../../types';
import { useWorkflowBuilder } from '../useWorkflowBuilder';

const canvas = vi.hoisted(() => ({ nodes: [] as unknown[], edges: [] as unknown[] }));

vi.mock('../../../../services/api/tools', () => ({
  toolsApi: { getSystem: vi.fn<(toolId: string) => Promise<never>>() },
}));
vi.mock('../../../../utils/logger', () => ({
  logger: { error: vi.fn<() => void>(), info: vi.fn<() => void>(), warn: vi.fn<() => void>() },
}));
// The canvas itself: persistence hydrates it from the API, stubbed here.
vi.mock('../useWorkflowPersistence', async () => {
  const { useEffect } = await import('react');
  const markDirty = () => {};
  return {
    useWorkflowPersistence: (
      _nodes: Node[],
      _edges: Edge[],
      setNodes: (nodes: Node[]) => void,
      setEdges: (edges: Edge[]) => void,
    ) => {
      useEffect(() => {
        setNodes(canvas.nodes as Node[]);
        setEdges(canvas.edges as Edge[]);
      }, [setNodes, setEdges]);
      return { markDirty };
    },
  };
});

const getSystem = vi.mocked(toolsApi.getSystem);

function step(id: string, toolType: WorkflowStepNodeData['toolType'], toolId: string): Node {
  return {
    id,
    type: 'stepNode',
    position: { x: 0, y: 0 },
    data: { stepId: id, name: id, toolType, toolId, configuration: {} },
  };
}

/** Select `nodeId` and let any request-render-request cycle run for a while. */
async function select(nodeId: string) {
  const Providers = makeWrapper();
  const { result } = renderHook(() => useWorkflowBuilder(), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <Providers>
        <ReactFlowProvider>{children}</ReactFlowProvider>
      </Providers>
    ),
  });
  await waitFor(() => expect(result.current.nodes).toHaveLength(canvas.nodes.length));
  const node = result.current.nodes.find((n) => n.id === nodeId)!;
  act(() => result.current.handleNodeClick({} as React.MouseEvent, node));
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
  expect(result.current.selectedNode?.id).toBe(nodeId);
  return result;
}

describe('useWorkflowBuilder tool schemas', () => {
  beforeEach(() => {
    getSystem.mockReset();
    getSystem.mockRejectedValue(new Error('404'));
    canvas.edges = [{ id: 'e', source: 'first', target: 'second' }];
  });

  it.each(['workflow', 'user_tool'] as const)(
    'asks for no system tool when a %s step, or one after it, is selected',
    async (toolType) => {
      canvas.nodes = [step('first', toolType, 'not-a-system-tool'), step('second', toolType, 'other')];

      await select('first');
      const downstream = await select('second');

      expect(getSystem).not.toHaveBeenCalled();
      // The step still offers its result to the steps after it.
      expect(downstream.current.upstreamFields.map((f) => f.reference)).toEqual([
        '{{ steps.first.result }}',
      ]);
    },
  );

  it('stops asking for a system tool whose lookup failed', async () => {
    canvas.nodes = [step('first', 'system_tool', 'gone'), step('second', 'system_tool', 'gone-too')];

    await select('second');

    // Two getters may ask in one render, before either lookup is known to run.
    expect(new Set(getSystem.mock.calls.map(([id]) => id))).toEqual(new Set(['gone', 'gone-too']));
    expect(getSystem.mock.calls.length).toBeLessThanOrEqual(3);
  });
});
