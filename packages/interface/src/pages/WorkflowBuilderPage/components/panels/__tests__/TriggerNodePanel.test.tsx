// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { TriggerNodePanel } from '../TriggerNodePanel';
import { jsonToFilters } from '../../forms/filterTypes';

function renderPanel(
  nodeType: string,
  nodeData: Record<string, unknown> = {},
  filters: Record<string, unknown> = {},
) {
  render(
    <TriggerNodePanel
      nodeType={nodeType}
      nodeData={nodeData}
      localFilterRules={jsonToFilters(filters)}
      onChange={vi.fn()}
      onFilterChange={vi.fn()}
    />,
  );
}

function offeredEvents(): (string | null)[] {
  fireEvent.mouseDown(screen.getByRole('combobox', { name: /event source/i }));
  return within(screen.getByRole('listbox'))
    .getAllByRole('option')
    .map((option) => option.textContent);
}

describe('TriggerNodePanel', () => {
  it('offers the events the backend sends', () => {
    renderPanel('eventTriggerNode', { eventSource: 'node.create' });

    expect(offeredEvents()).toEqual(['Node Created', 'Edge Created']);
  });

  it('keeps a saved event nothing sends, and says so', () => {
    renderPanel('eventTriggerNode', { eventSource: 'file.upload' });

    expect(offeredEvents()).toContain('file.upload (never fires)');
  });

  it('says when a saved filter can never match', () => {
    renderPanel(
      'eventTriggerNode',
      { eventSource: 'node.create' },
      { entity_type: { operator: 'contains', value: 'no' } },
    );

    expect(screen.getByText(/this trigger never fires/i)).toBeTruthy();
  });

  it('offers no settings for the start box, which could not keep any', () => {
    renderPanel('triggerNode', { eventSource: 'manual' });

    expect(screen.getByText(/run by hand/i)).toBeTruthy();
    expect(screen.queryByRole('combobox')).toBeNull();
    expect(screen.queryByRole('textbox')).toBeNull();
  });
});
