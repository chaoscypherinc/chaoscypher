// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { EntitiesView } from '../EntitiesView';
import { getTypeColor, type SourceTemplate } from '../types';
import type { ExtractedEntity } from '../../../../../types';

vi.mock('../../../../../services/api/useSources', () => ({
  useExtractionDomains: () => ({ data: [] }),
}));

const PERSON = { id: 't1', name: 'Person', color: '#123456', icon: null } as SourceTemplate;

function renderEntity(entity: Partial<ExtractedEntity>) {
  render(
    <EntitiesView
      entities={[{ name: 'Ada', type: 'Person', ...entity }]}
      entitiesCount={1}
      entitiesPage={1}
      setEntitiesPage={vi.fn()}
      sortBy="default"
      setSortBy={vi.fn()}
      sortOrder="desc"
      setSortOrder={vi.fn()}
      pageSize={50}
      templateNameMap={new Map([['person', PERSON]])}
      packs={null}
    />,
  );
}

const chip = (label: string) => screen.getByText(label).closest('.MuiChip-root');

describe('EntitiesView type chip', () => {
  it('has the colour of the core type template and names the pack subtype', () => {
    renderEntity({ properties: { entity_subtype: 'character' } });
    expect(chip('Person · Character')).toHaveStyle({ color: '#123456' });
  });

  it('shows the core type alone without a subtype', () => {
    renderEntity({});
    expect(chip('Person')).toHaveStyle({ color: '#123456' });
  });

  it('falls back to the colour of the type name when the source has no template for it', () => {
    renderEntity({ type: 'Location' });
    expect(chip('Location')).toHaveStyle({ color: getTypeColor('Location') });
  });
});
