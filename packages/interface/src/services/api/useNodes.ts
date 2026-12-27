// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * TanStack Query hooks for nodes.
 *
 * Introduced with the EdgeDetailPage migration off raw fetch+useState
 * (`useNode` as a dependent single-item query). Extended with the
 * NodeDetailPage migration: `useUpdateNode` / `useDeleteNode` are the detail
 * page mutations (invalidate the node + the nodes list), and the read hooks
 * `useNodeConnections` (infinite, sortable) / `useNodeCitations` (lazy) /
 * `useNodeSourceImages` (derived from a source-document id) back the detail
 * page's Connections / Sources tabs and its source-image sidebar.
 *
 * `useNode` accepts a nullable id and stays disabled until one is present, so
 * it composes cleanly as a dependent query (e.g. an edge's source/target node
 * fetched after the edge resolves). The other read hooks follow the same
 * nullable-id + `enabled` gating so callers can defer them (lazy tabs).
 */

import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';

import { nodeApi } from './nodes';
import { apiClient } from './client';
import { saveEdits, type Edits } from './edits';
import type {
  Node,
  Citation,
  CitationListResponse,
  ConnectedNode,
  ConnectionsResponse,
  EdgeEndpoint,
} from '../../types';

const NODES_QUERY_KEY = ['nodes'] as const;

function nodeQueryKey(nodeId: string) {
  return ['node', nodeId] as const;
}

function nodeConnectionsQueryKey(nodeId: string, sortBy: string) {
  return ['node', nodeId, 'connections', sortBy] as const;
}

function nodeCitationsQueryKey(nodeId: string) {
  return ['node', nodeId, 'citations'] as const;
}

function nodeSourceImagesQueryKey(sourceDocId: string) {
  return ['node', 'source-images', sourceDocId] as const;
}

export function useNode(nodeId: string | null | undefined) {
  return useQuery<Node>({
    queryKey: nodeId ? nodeQueryKey(nodeId) : ['node', 'none'],
    queryFn: () => nodeApi.get(nodeId as string),
    enabled: nodeId != null,
  });
}

const NODE_SEARCH_SIZE = 20;

/**
 * The first entities whose name contains `text` (any, for ''), and how many
 * there are in all. For picking one: never loads every entity.
 */
export function useNodeSearch(text: string) {
  return useQuery<{ nodes: EdgeEndpoint[]; total: number }>({
    queryKey: [...NODES_QUERY_KEY, 'search', text],
    queryFn: async () => {
      const response = await nodeApi.listPaginated(1, NODE_SEARCH_SIZE, {
        minimal: true,
        search: text,
      });
      return {
        nodes: (response.data ?? []).map(({ id, label, template_id }) => ({
          id,
          label: label || id,
          template_id,
        })),
        total: response.pagination?.total ?? 0,
      };
    },
    placeholderData: keepPreviousData,
    staleTime: 0,
  });
}

interface NodeEdits extends Edits {
  position?: { x: number; y: number };
}

/** Save a person's edits to a node ({@link saveEdits}) and refresh every cached copy of it. */
export function useUpdateNode() {
  const qc = useQueryClient();
  return useMutation<Node, Error, { id: string; edits: NodeEdits }>({
    mutationFn: ({ id, edits }) => saveEdits<Node, NodeEdits>(nodeApi, id, edits),
    onSuccess: (data) => {
      // Shown at once: an editor opened before the refetch must not start from the old item.
      qc.setQueryData<Node>(nodeQueryKey(data.id), (old) => old && { ...old, ...data });
      void qc.invalidateQueries({ queryKey: nodeQueryKey(data.id) });
      void qc.invalidateQueries({ queryKey: NODES_QUERY_KEY });
    },
  });
}

export function useDeleteNode() {
  const qc = useQueryClient();
  return useMutation<void, Error, string>({
    mutationFn: (id) => nodeApi.delete(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: NODES_QUERY_KEY });
    },
  });
}

interface NodeItemsPage<T> {
  items: T[];
  total: number;
  hasNext: boolean;
  page: number;
}

const nextPage = (last: NodeItemsPage<unknown>) => (last.hasNext ? last.page + 1 : undefined);

/**
 * Infinite, sortable list of a node's connected entities. The Connections tab
 * appends pages via `fetchNextPage`; changing `sortBy` swaps the query key so
 * the list resets to page 1. Stays disabled until a node id is present.
 */
export function useNodeConnections(
  nodeId: string | null | undefined,
  sortBy: string,
) {
  return useInfiniteQuery<NodeItemsPage<ConnectedNode>>({
    queryKey: nodeId
      ? nodeConnectionsQueryKey(nodeId, sortBy)
      : ['node', 'none', 'connections', sortBy],
    queryFn: async ({ pageParam }) => {
      const page = (pageParam as number) ?? 1;
      const response: ConnectionsResponse = await nodeApi.getConnections(
        nodeId as string,
        sortBy,
        page,
      );
      return {
        items: response.data,
        total: response.pagination.total,
        hasNext: response.pagination.has_next,
        page,
      };
    },
    initialPageParam: 1,
    getNextPageParam: nextPage,
    enabled: nodeId != null,
  });
}

/**
 * A node's source citations, a page at a time (`fetchNextPage`). Disabled by default (`enabled` flag) so the
 * detail page can defer the fetch until the Sources tab is opened.
 */
export function useNodeCitations(
  nodeId: string | null | undefined,
  enabled: boolean,
) {
  return useInfiniteQuery<NodeItemsPage<Citation>>({
    queryKey: nodeId ? nodeCitationsQueryKey(nodeId) : ['node', 'none', 'citations'],
    queryFn: async ({ pageParam }) => {
      const page = pageParam as number;
      const response: CitationListResponse = await nodeApi.getCitations(nodeId as string, page);
      return {
        items: response.data,
        total: response.pagination.total,
        hasNext: response.pagination.has_next,
        page,
      };
    },
    initialPageParam: 1,
    getNextPageParam: nextPage,
    enabled: nodeId != null && enabled,
  });
}

interface SourceImage {
  filename: string;
  url: string;
}

/**
 * Images attached to the node's originating source document. Derived from the
 * entity payload's `source_document_id`; disabled until that id is known.
 * Mirrors the legacy detail-page behaviour: the raw ``{filename, url}[]`` from
 * the directory-scan endpoint is returned as-is (no API_BASE rewrite — the
 * sidebar consumes the bare urls), and a missing/404 source surfaces as a
 * query error the caller treats as "no images" by falling back to an empty
 * list.
 */
export function useNodeSourceImages(sourceDocId: string | null | undefined) {
  return useQuery<SourceImage[]>({
    queryKey: sourceDocId
      ? nodeSourceImagesQueryKey(sourceDocId)
      : ['node', 'source-images', 'none'],
    queryFn: async () => {
      const response = await apiClient.get<SourceImage[]>(
        `/sources/${sourceDocId as string}/images`,
      );
      return response.data;
    },
    enabled: sourceDocId != null,
  });
}
