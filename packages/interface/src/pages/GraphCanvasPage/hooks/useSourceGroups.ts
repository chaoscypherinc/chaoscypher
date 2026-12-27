// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Source group state management for the graph canvas.
 *
 * Manages virtual source group nodes: loading from API, expand/collapse
 * behavior, and visibility toggling.
 *
 * Visibility is driven by the node/edge reducers (not graph mutations)
 * so toggling is O(1) regardless of member count.
 */

import { useCallback, useMemo, useRef, useState } from 'react';
import type Graph from 'graphology';
import type { SourceGroup } from '../../../types/graph';
import { graphApi } from '../../../services/api/graph';
import { logger } from '../../../utils/logger';
import {
  addSourceGroupNode,
  addProvenanceEdges,
} from '../utils/transformers';
import type { NodeAttributes, EdgeAttributes } from '../types';
import { SOURCE_GROUP_PREFIX, isSourceGroupNode } from '../types';

export interface SourceGroupState {
  group: SourceGroup;
  memberNodeIds: string[];
  expanded: boolean;
}

interface UseSourceGroupsReturn {
  groups: Map<string, SourceGroupState>;
  /** Set of node IDs that should be hidden due to collapsed source groups. */
  collapsedMemberIds: Set<string>;
  /** Set of source IDs that are currently collapsed. */
  collapsedSourceIds: Set<string>;
  loadSourceGroups: (graph: Graph<NodeAttributes, EdgeAttributes>) => Promise<void>;
  toggleGroup: (sourceId: string) => void;
  expandAll: () => void;
  collapseAll: () => void;
  /** Open every collapsed group that hides a node: those it is in, and `sourceId`'s. */
  openGroupsOf: (nodeId: string, sourceId: string | null) => void;
  /** The group a node belongs to; for a group's own node, that group. */
  getNodeSourceGroup: (nodeId: string) => SourceGroupState | undefined;
  loading: boolean;
}

export function useSourceGroups(): UseSourceGroupsReturn {
  const [groups, setGroups] = useState<Map<string, SourceGroupState>>(new Map());
  const [loading, setLoading] = useState(false);
  const groupsRef = useRef(groups);
  groupsRef.current = groups;

  // Compute collapsed member IDs from state — drives reducer visibility
  const collapsedMemberIds = useMemo(() => {
    const ids = new Set<string>();
    for (const state of groups.values()) {
      if (!state.expanded) {
        for (const nodeId of state.memberNodeIds) {
          ids.add(nodeId);
        }
      }
    }
    return ids;
  }, [groups]);

  // Compute collapsed source IDs — drives provenance edge hiding in reducer
  const collapsedSourceIds = useMemo(() => {
    const ids = new Set<string>();
    for (const [sourceId, state] of groups) {
      if (!state.expanded) ids.add(sourceId);
    }
    return ids;
  }, [groups]);

  const loadSourceGroups = useCallback(async (graph: Graph<NodeAttributes, EdgeAttributes>) => {
    setLoading(true);
    try {
      const response = await graphApi.fetchSourceGroups();
      const newGroups = new Map<string, SourceGroupState>();

      for (const group of response.groups) {
        const memberNodeIds = addSourceGroupNode(graph, group);
        if (memberNodeIds.length === 0) continue;

        const state: SourceGroupState = {
          group,
          memberNodeIds,
          expanded: true,
        };

        newGroups.set(group.source_id, state);

        // Create provenance edges once — never removed, visibility via reducer
        addProvenanceEdges(graph, group.source_id, memberNodeIds);
      }

      setGroups(newGroups);
    } catch (err) {
      logger.error('Failed to load source groups:', err);
    } finally {
      setLoading(false);
    }
  }, []);

  // Flip state only: the reducer handles visibility, the graph is not touched
  const setExpanded = useCallback(
    (pick: (sourceId: string, state: SourceGroupState) => boolean, expanded: boolean) => {
      setGroups((current) => {
        const flips = [...current].filter(([id, s]) => s.expanded !== expanded && pick(id, s));
        if (flips.length === 0) return current;
        const next = new Map(current);
        for (const [sourceId, state] of flips) next.set(sourceId, { ...state, expanded });
        return next;
      });
    },
    [],
  );

  const toggleGroup = useCallback(
    (sourceId: string) => {
      const state = groupsRef.current.get(sourceId);
      if (state) setExpanded((id) => id === sourceId, !state.expanded);
    },
    [setExpanded],
  );

  const expandAll = useCallback(() => setExpanded(() => true, true), [setExpanded]);

  const collapseAll = useCallback(() => setExpanded(() => true, false), [setExpanded]);

  const openGroupsOf = useCallback(
    (nodeId: string, sourceId: string | null) =>
      setExpanded((id, state) => id === sourceId || state.memberNodeIds.includes(nodeId), true),
    [setExpanded],
  );

  const getNodeSourceGroup = useCallback((nodeId: string) => {
    if (isSourceGroupNode(nodeId)) {
      return groupsRef.current.get(nodeId.slice(SOURCE_GROUP_PREFIX.length));
    }
    for (const state of groupsRef.current.values()) {
      if (state.memberNodeIds.includes(nodeId)) return state;
    }
    return undefined;
  }, []);

  return {
    groups,
    collapsedMemberIds,
    collapsedSourceIds,
    loadSourceGroups,
    toggleGroup,
    expandAll,
    collapseAll,
    openGroupsOf,
    getNodeSourceGroup,
    loading,
  };
}
