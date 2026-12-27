// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { useEffect, useState, type ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ThemeProvider, createTheme } from '@mui/material';
import { installApiClientMock } from '../../../../test/mocks/apiClient';
import { apiClient } from '../../../../services/api/client';
import Graph from 'graphology';
import { useNodeEdgeManager } from '../../hooks/useNodeEdgeManager';
import { useSourceGroups } from '../../hooks/useSourceGroups';
import { PropertiesPanel } from '../PropertiesPanel';
import type { EdgeAttributes, GraphNodeData, NodeAttributes } from '../../types';
import { SOURCE_GROUP_PREFIX, unresolvedBucketId } from '../../types';

/** The hub for unresolved nodes with no known source. */
const UNRESOLVED_BUCKET_ID = unresolvedBucketId(null);

vi.mock('../../../../services/api/client', () => installApiClientMock());

const mockedApiClient = apiClient as unknown as ReturnType<
  typeof installApiClientMock
>['apiClient'];

function Providers({ children }: { children: ReactNode }) {
  // The app's own fresh time (`queryClient.ts`): within it a reselected node is read from the cache.
  const [qc] = useState(
    () => new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } }),
  );
  return (
    <QueryClientProvider client={qc}>
      <ThemeProvider theme={createTheme({ palette: { mode: 'dark' } })}>{children}</ThemeProvider>
    </QueryClientProvider>
  );
}

const HUB: GraphNodeData = {
  nodeId: UNRESOLVED_BUCKET_ID,
  title: 'Unresolved',
  content: {},
  templateId: '__unresolved__',
  tags: [],
  createdAt: '',
  updatedAt: '',
};

describe('PropertiesPanel', () => {
  it('shows the Unresolved hub read-only: what it holds, nothing to edit or delete', () => {
    mockedApiClient.get.mockResolvedValue({ data: {} });
    render(
      <PropertiesPanel
        open
        onClose={vi.fn()}
        selectedNodeId={UNRESOLVED_BUCKET_ID}
        selectedNodeData={HUB}
        selectedEdgeId={null}
        selectedEdgeData={null}
        onNodeUpdate={vi.fn()}
        onNodeDelete={vi.fn()}
        onEdgeDelete={vi.fn()}
        unresolvedCount={3}
      />,
      { wrapper: Providers },
    );

    expect(screen.getByText('Unresolved (3)')).toBeInTheDocument();
    expect(screen.getByText(/Double-click it to show or hide them/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Save/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Delete/ })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Title')).not.toBeInTheDocument();
    expect(mockedApiClient.get).not.toHaveBeenCalled();
  });
});

describe('PropertiesPanel for a source group', () => {
  it.each([
    [2, 'Entities: 2'],
    [12, 'Entities on the canvas: 2 of 12'],
  ])('counts what the group holds (%i) and offers what the click will do', async (total, count) => {
    mockedApiClient.get.mockResolvedValue({
      data: {
        groups: [
          {
            source_id: 'src-1',
            title: 'Letters',
            source_type: 'pdf',
            filename: 'letters.pdf',
            entity_count: total,
            entity_node_ids: ['a', 'b'],
          },
        ],
      },
    });
    const graph = new Graph<NodeAttributes, EdgeAttributes>({ multi: true });
    for (const id of ['a', 'b']) {
      graph.addNode(id, { ...HUB, nodeId: id, x: 0, y: 0, size: 1, color: '#fff', label: id });
    }

    function GroupPanel() {
      const { getNodeSourceGroup, loadSourceGroups, toggleGroup } = useSourceGroups();
      useEffect(() => void loadSourceGroups(graph), [loadSourceGroups]);
      return (
        <PropertiesPanel
          open
          onClose={vi.fn()}
          selectedNodeId={`${SOURCE_GROUP_PREFIX}src-1`}
          selectedNodeData={{ ...HUB, title: 'Letters' }}
          selectedEdgeId={null}
          selectedEdgeData={null}
          onNodeUpdate={vi.fn()}
          onNodeDelete={vi.fn()}
          onEdgeDelete={vi.fn()}
          getNodeSourceGroup={getNodeSourceGroup}
          onToggleSourceGroup={toggleGroup}
        />
      );
    }
    render(<GroupPanel />, { wrapper: Providers });

    expect(await screen.findByText(count)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Collapse Group' }));
    expect(await screen.findByRole('button', { name: 'Expand Group' })).toBeInTheDocument();
  });
});

describe('PropertiesPanel saving a node', () => {
  const CANVAS_NODE: GraphNodeData = { ...HUB, nodeId: 'n1', title: 'Ada', templateId: 'person' };
  const graph = new Graph<NodeAttributes, EdgeAttributes>();

  function Editor({ node }: { node: GraphNodeData }) {
    const { handleNodeUpdate } = useNodeEdgeManager({
      graph,
      setError: vi.fn(),
      setIsPropertiesPanelOpen: vi.fn(),
    });
    return (
      <PropertiesPanel
        open
        onClose={vi.fn()}
        selectedNodeId={node.nodeId}
        selectedNodeData={node}
        selectedEdgeId={null}
        selectedEdgeData={null}
        onNodeUpdate={handleNodeUpdate}
        onNodeDelete={vi.fn()}
        onEdgeDelete={vi.fn()}
      />
    );
  }

  /** A server with one node, whose PATCH replaces the property bag as the real one does. */
  function serve(properties: Record<string, unknown>) {
    const server = { id: 'n1', template_id: 'person', label: 'Ada', properties };
    mockedApiClient.get.mockImplementation((url: string) =>
      Promise.resolve({
        data:
          url === '/nodes/n1'
            ? structuredClone(server)
            : url.startsWith('/nodes/')
              ? { id: 'n2', label: 'Other', properties: {} }
              : { id: 'person', name: 'Person', properties: [] },
      }),
    );
    mockedApiClient.patch.mockImplementation((_url: string, updates: object) => {
      Object.assign(server, updates);
      return Promise.resolve({ data: structuredClone(server) });
    });
    return server;
  }

  it('a second edit keeps the first, and what was changed elsewhere', async () => {
    const server = serve({ role: 'Countess', born: '1815' });
    const { rerender } = render(<Editor node={CANVAS_NODE} />, { wrapper: Providers });
    const title = await screen.findByLabelText('Title');
    await screen.findByText('Countess');

    fireEvent.click(screen.getAllByRole('button', { name: 'Edit property' })[0]);
    fireEvent.change(screen.getByDisplayValue('Countess'), { target: { value: 'Mathematician' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save property' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(server.properties.role).toBe('Mathematician'));
    server.properties = { ...server.properties, died: '1852' }; // another tab, an import

    // away and back within the cache's fresh time
    rerender(<Editor node={{ ...CANVAS_NODE, nodeId: 'n2', title: 'Other' }} />);
    rerender(<Editor node={CANVAS_NODE} />);
    expect(await screen.findByText('Mathematician')).toBeInTheDocument();
    fireEvent.change(title, { target: { value: 'Ada Lovelace' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(server.label).toBe('Ada Lovelace'));
    expect(server.properties).toEqual({ role: 'Mathematician', born: '1815', died: '1852' });
  });

  it('a failed save stays unsaved', async () => {
    serve({ role: 'Countess' });
    mockedApiClient.patch.mockRejectedValue(new Error('offline'));
    render(<Editor node={CANVAS_NODE} />, { wrapper: Providers });
    fireEvent.change(await screen.findByLabelText('Title'), { target: { value: 'Typed' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockedApiClient.patch).toHaveBeenCalled());
    expect(await screen.findByText('You have unsaved changes')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
    expect(screen.getByLabelText('Title')).toHaveValue('Typed');
  });
});
