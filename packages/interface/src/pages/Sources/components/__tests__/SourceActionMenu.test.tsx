// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Stop / Pause are offered only for the statuses the backend's abort accepts
 * (`STOPPABLE_STATUSES`). `mcp_extracting` is driven by an MCP client: the
 * abort refuses it ("Source is not currently processing"), so neither the
 * Sources list menu nor the source page's header menu offers Stop / Pause
 * for it; the source page's MCP banner offers Reset / Finalize instead.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { makeWrapper } from '../../../../test/renderWithProviders';
import { useSourceActionMenu } from '../SourceActionMenu';
import { SourceActionsMenu } from '../../../SourcePage/components/header/SourceActionsMenu';
import type { Source, UnifiedSource } from '../../../../types';

function makeSource(status: string): UnifiedSource {
  return {
    id: 'doc-a',
    stage: 'processing',
    title: 'Doc A',
    source_type: 'pdf',
    size: 1,
    status,
    created_at: '2026-11-01T00:00:00Z',
  };
}

function ListMenuHarness({ source }: { source: UnifiedSource }) {
  const { openMenu, menuElement } = useSourceActionMenu({
    onRowClick: vi.fn(),
    onStop: vi.fn(),
    onDelete: vi.fn(),
    onToggleEnabled: vi.fn(),
    onPauseSource: vi.fn(),
    onResumeSource: vi.fn(),
  });
  return (
    <>
      <button type="button" onClick={(e) => openMenu(e, source)}>open</button>
      {menuElement}
    </>
  );
}

async function openListMenu(status: string) {
  render(<ListMenuHarness source={makeSource(status)} />, { wrapper: makeWrapper() });
  await userEvent.click(screen.getByRole('button', { name: 'open' }));
}

async function openHeaderMenu(status: string) {
  render(
    <SourceActionsMenu
      source={{ id: 'doc-a', status, is_paused: false } as unknown as Source}
      onToggleEnabled={vi.fn()}
      onChat={vi.fn()}
      onAbort={vi.fn()}
      onDelete={vi.fn()}
      onPause={vi.fn()}
    />,
    { wrapper: makeWrapper() },
  );
  await userEvent.click(screen.getByRole('button', { name: 'More actions' }));
}

describe('Stop / Pause menu items', () => {
  it.each(['pending', 'indexing', 'vision_pending', 'extracting', 'committing'])(
    'the Sources list offers Stop and Pause for %s',
    async (status) => {
      await openListMenu(status);
      expect(screen.getByRole('menuitem', { name: /Stop Processing/ })).toBeInTheDocument();
      expect(screen.getByRole('menuitem', { name: /Pause Processing/ })).toBeInTheDocument();
    },
  );

  it('the Sources list offers neither for mcp_extracting', async () => {
    await openListMenu('mcp_extracting');
    expect(screen.getByRole('menuitem', { name: /Delete/ })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /Stop Processing/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /Pause Processing/ })).not.toBeInTheDocument();
  });

  it('the source page header offers Abort and Pause for extracting', async () => {
    await openHeaderMenu('extracting');
    expect(screen.getByRole('menuitem', { name: /Abort processing/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /Pause Processing/ })).toBeInTheDocument();
  });

  it('the source page header offers neither for mcp_extracting', async () => {
    await openHeaderMenu('mcp_extracting');
    expect(screen.getByRole('menuitem', { name: /Delete/ })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /Abort processing/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /Pause Processing/ })).not.toBeInTheDocument();
  });
});
