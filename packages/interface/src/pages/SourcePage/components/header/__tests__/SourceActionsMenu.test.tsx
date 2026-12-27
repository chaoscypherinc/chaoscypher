// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { SourceActionsMenu } from '../SourceActionsMenu';
import type { Source } from '../../../../../types';

function openMenu(status: string, onChangePacks?: () => void) {
  render(
    <SourceActionsMenu
      source={{ id: 's1', status, enabled: true } as Source}
      onToggleEnabled={vi.fn()}
      onChat={vi.fn()}
      onAbort={vi.fn()}
      onDelete={vi.fn()}
      onChangePacks={onChangePacks}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: /more actions/i }));
}

const changePacks = () => screen.queryByRole('menuitem', { name: /change packs/i });

describe('SourceActionsMenu "Change packs…"', () => {
  it.each(['indexed', 'committed'])('is offered on an %s source', (status) => {
    const onChangePacks = vi.fn();
    openMenu(status, onChangePacks);
    fireEvent.click(changePacks()!);
    expect(onChangePacks).toHaveBeenCalledOnce();
  });

  // the API refuses to reclassify these
  it.each(['indexing', 'extracting', 'extracted', 'error'])('is not on an %s source', (status) => {
    openMenu(status, vi.fn());
    expect(changePacks()).toBeNull();
  });

  it('is not there when the page gives no handler', () => {
    openMenu('committed');
    expect(changePacks()).toBeNull();
  });
});
