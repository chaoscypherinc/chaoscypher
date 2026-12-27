// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, it, expect, vi } from 'vitest';
import type { ComponentProps } from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { makeWrapper } from '../../../../test/renderWithProviders';
import { BulkConfirmDialog } from '../BulkConfirmDialog';
import type { ExtractionDomain } from '../../../../services/api/sourceProcessing';
import type { UnifiedSource } from '../../../../types';

const DOMAINS: ExtractionDomain[] = ['science', 'legal', 'news'].map((name) => ({
  name,
  description: name,
  builtin: true,
  role: 'pack',
}));

function awaiting(
  id: string,
  title: string,
  domain: string,
  lowConfidence?: boolean,
): UnifiedSource {
  return {
    id,
    stage: 'queued',
    title,
    source_type: 'pdf',
    size: 1024,
    status: 'awaiting_confirmation',
    created_at: '2026-05-28T00:00:00Z',
    confirmation_required: true,
    detection_ranking: [{ domain, score: lowConfidence ? 0.4 : 3.0 }],
    detection_low_confidence: lowConfidence,
  };
}

const CONFIDENT_SOURCES = [
  awaiting('a', 'alpha.pdf', 'science'),
  awaiting('b', 'beta.pdf', 'legal'),
];

const LOW_CONF_SOURCE = awaiting('c', 'gamma.pdf', 'news', true);
const NO_RANKING_SOURCE: UnifiedSource = {
  ...awaiting('d', 'delta.pdf', 'news', true),
  detection_ranking: [],
};

function renderDialog(props: Partial<ComponentProps<typeof BulkConfirmDialog>> = {}) {
  const onConfirmAll = vi.fn();
  render(
    <BulkConfirmDialog
      open
      sources={CONFIDENT_SOURCES}
      availableDomains={DOMAINS}
      submitting={false}
      errors={[]}
      onClose={vi.fn()}
      onConfirmAll={onConfirmAll}
      {...props}
    />,
    { wrapper: makeWrapper() },
  );
  return onConfirmAll;
}

describe('<BulkConfirmDialog />', () => {
  // ── confident sources ───────────────────────────────────────────────────

  it('lists each parked source with its recommended domain', () => {
    renderDialog();
    expect(screen.getByText('alpha.pdf')).toBeInTheDocument();
    expect(screen.getByText('beta.pdf')).toBeInTheDocument();
    expect(screen.getByText('Science')).toBeInTheDocument();
    expect(screen.getByText('Legal')).toBeInTheDocument();
  });

  it('confirms all confident sources with their recommended (ranking[0]) domain', () => {
    const onConfirmAll = renderDialog();
    fireEvent.click(screen.getByRole('button', { name: /confirm all/i }));
    expect(onConfirmAll).toHaveBeenCalledWith([
      { source_id: 'a', packs: ['science'] },
      { source_id: 'b', packs: ['legal'] },
    ]);
  });

  it('renders a per-item failure note when an item errored (partial failure, not abort)', () => {
    renderDialog({ errors: [{ source_id: 'b', error: 'Not awaiting confirmation' }] });
    // alpha (no error) still shows; beta carries the error message.
    expect(screen.getByText('alpha.pdf')).toBeInTheDocument();
    expect(screen.getByText(/not awaiting confirmation/i)).toBeInTheDocument();
  });

  // ── the registered packs ────────────────────────────────────────────────

  it('leaves a source whose proposed pack is no longer registered to individual review', () => {
    const removed: UnifiedSource = {
      ...awaiting('e', 'epsilon.pdf', 'genomics'),
      proposed_extraction_options: { packs: ['genomics'] },
    };
    const onConfirmAll = renderDialog({ sources: [...CONFIDENT_SOURCES, removed] });
    expect(screen.queryByText('Genomics')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /confirm 2 detected/i }));
    const [payload] = onConfirmAll.mock.calls[0] as [Array<{ source_id: string }>];
    expect(payload.map((item) => item.source_id)).toEqual(['a', 'b']);
  });

  it('waits for the registered packs without flagging anything', () => {
    renderDialog({ availableDomains: [] });
    expect(screen.getAllByText('Loading the packs…')).toHaveLength(2);
    expect(screen.queryByText(/review individually/i)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /confirm all/i })).toBeDisabled();
  });

  // ── low-confidence guard ─────────────────────────────────────────────────

  it('flags low-confidence rows with a warning chip', () => {
    renderDialog({ sources: [...CONFIDENT_SOURCES, LOW_CONF_SOURCE] });
    expect(screen.getByText('gamma.pdf')).toBeInTheDocument();
    expect(
      screen.getByText(/review individually.*detection wasn't confident/i),
    ).toBeInTheDocument();
  });

  it('excludes low-confidence sources from the onConfirmAll payload (only confident IDs passed)', () => {
    const onConfirmAll = renderDialog({ sources: [...CONFIDENT_SOURCES, LOW_CONF_SOURCE] });
    fireEvent.click(screen.getByRole('button', { name: /confirm 2 detected/i }));
    expect(onConfirmAll).toHaveBeenCalledWith([
      { source_id: 'a', packs: ['science'] },
      { source_id: 'b', packs: ['legal'] },
    ]);
  });

  it('also excludes sources with empty ranking from the payload', () => {
    const onConfirmAll = renderDialog({ sources: [CONFIDENT_SOURCES[0], NO_RANKING_SOURCE] });
    fireEvent.click(screen.getByRole('button', { name: /confirm 1 detected/i }));
    expect(onConfirmAll).toHaveBeenCalledWith([{ source_id: 'a', packs: ['science'] }]);
  });

  it('disables the Confirm-All button when ALL selected sources are low-confidence', () => {
    renderDialog({ sources: [LOW_CONF_SOURCE, NO_RANKING_SOURCE] });
    expect(screen.getByRole('button', { name: /confirm all/i })).toBeDisabled();
  });

  it('shows a summary note about how many sources need individual review in a mixed selection', () => {
    renderDialog({ sources: [...CONFIDENT_SOURCES, LOW_CONF_SOURCE] });
    expect(
      screen.getByText(/1 source.* need individual review and will not be bulk-confirmed/i),
    ).toBeInTheDocument();
  });

  it('shows an all-low-confidence guidance note when every source is low-confidence', () => {
    renderDialog({ sources: [LOW_CONF_SOURCE, NO_RANKING_SOURCE] });
    expect(screen.getByText(/all 2 sources need individual review/i)).toBeInTheDocument();
  });
});
