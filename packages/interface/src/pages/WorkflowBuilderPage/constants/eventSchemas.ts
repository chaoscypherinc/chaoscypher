// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * The events that can start a workflow, and what they carry.
 *
 * The backend publishes these two and no others, when an extraction is
 * committed to the graph (`operations/importing/import_service.py`).
 */

import type { FieldSchema } from '../types/dataflow';

interface EventSourceInfo {
  /** The `event_source` a trigger stores */
  id: string;
  label: string;
  /** When this event fires */
  description: string;
}

/** What every graph event carries; the engine passes it to the run as inputs. */
export const EVENT_PAYLOAD_FIELDS: FieldSchema[] = [
  {
    name: 'entity_type',
    type: 'string',
    required: true,
    description: 'What was created: "node" or "edge"',
  },
  {
    name: 'entity_id',
    type: 'string',
    required: true,
    description: 'Its id',
  },
];

export const EVENT_SOURCES: EventSourceInfo[] = [
  {
    id: 'node.create',
    label: 'Node Created',
    description: 'Fires when an extraction adds a node to the knowledge graph',
  },
  {
    id: 'edge.create',
    label: 'Edge Created',
    description: 'Fires when an extraction adds a relationship between nodes',
  },
];

/** The event a trigger listens for, or undefined for one that is never published. */
export function findEventSource(id: string | undefined): EventSourceInfo | undefined {
  return EVENT_SOURCES.find((source) => source.id === id);
}
