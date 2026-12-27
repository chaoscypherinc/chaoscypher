// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import type { Edge, EdgeEndpoint } from '../../types';

function named(node: EdgeEndpoint | null | undefined, id: string): EdgeEndpoint {
  return { id, label: node?.label || id, template_id: node?.template_id ?? id };
}

/** The two entities of a listed relationship; one that is gone goes by its id. */
export function edgeEnds(edge: Edge): { source: EdgeEndpoint; target: EdgeEndpoint } {
  return {
    source: named(edge.source_node, edge.source_node_id),
    target: named(edge.target_node, edge.target_node_id),
  };
}
