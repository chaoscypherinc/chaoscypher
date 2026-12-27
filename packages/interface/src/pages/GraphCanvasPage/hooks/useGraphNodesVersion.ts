// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * useGraphNodesVersion: a number that changes when the graph's nodes do.
 *
 * The canvas graph is one instance, changed in place, so a memo that reads
 * its nodes needs this beside `graph` in its dependencies. It counts real
 * nodes and document roots added or dropped, the graph cleared, and a real
 * node's title, template or properties replaced. Moves (drags, layouts) and
 * the Unresolved hubs' own changes do not count.
 */

import { useEffect, useState } from 'react';
import type Graph from 'graphology';
import type { NodeAttributes, EdgeAttributes } from '../types';
import { isUnresolvedBucketNode, isSyntheticNode } from '../types';

interface NodeAttributesUpdatedPayload {
  key: string;
  type: string;
  name?: string;
}

/** The attributes that say what a node is, not where or how it is drawn. */
const MEANING: ReadonlySet<string | undefined> = new Set(['content', 'templateId', 'title']);

export function useGraphNodesVersion(graph: Graph<NodeAttributes, EdgeAttributes>): number {
  const [version, setVersion] = useState(0);

  useEffect(() => {
    const bump = () => setVersion((v) => v + 1);
    const onNode = ({ key }: { key: string }) => {
      if (!isUnresolvedBucketNode(key)) bump();
    };
    const onAttributes = (payload: NodeAttributesUpdatedPayload) => {
      if (isSyntheticNode(payload.key)) return;
      if (payload.type !== 'set' || MEANING.has(payload.name)) bump();
    };
    graph.on('nodeAdded', onNode);
    graph.on('nodeDropped', onNode);
    graph.on('cleared', bump);
    graph.on('nodeAttributesUpdated', onAttributes);
    return () => {
      graph.off('nodeAdded', onNode);
      graph.off('nodeDropped', onNode);
      graph.off('cleared', bump);
      graph.off('nodeAttributesUpdated', onAttributes);
    };
  }, [graph]);

  return version;
}
