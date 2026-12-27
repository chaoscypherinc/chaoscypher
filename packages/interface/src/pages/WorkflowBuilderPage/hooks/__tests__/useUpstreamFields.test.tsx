// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it } from 'vitest';
import { renderHook } from '@testing-library/react';
import type { Node } from '@xyflow/react';
import { useUpstreamFields } from '../useUpstreamFields';
import { isFieldReference } from '../../utils/fieldReference';

describe('useUpstreamFields', () => {
  it('names what a trigger carries the way the engine does, under inputs', () => {
    const trigger: Node = {
      id: 'trigger-t1',
      type: 'eventTriggerNode',
      position: { x: 0, y: 0 },
      data: { name: 'New node', eventSource: 'node.create' },
    };
    const step: Node = { id: 's1', type: 'stepNode', position: { x: 0, y: 0 }, data: {} };
    const edges = [{ id: 'e', source: 'trigger-t1', target: 's1' }];

    const { result } = renderHook(() =>
      useUpstreamFields(step, [trigger, step], edges, () => null),
    );

    const references = result.current.map((f) => f.reference);
    expect(references).toEqual(['{{ inputs.entity_type }}', '{{ inputs.entity_id }}']);
    expect(references.every(isFieldReference)).toBe(true);
  });
});
