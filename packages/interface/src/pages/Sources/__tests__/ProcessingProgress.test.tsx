// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { ProcessingProgress } from '../ProcessingProgress';
import type { UnifiedSource } from '../../../types';

const at = (status: string, more: Partial<UnifiedSource> = {}): UnifiedSource => ({
  id: status, stage: 'queued', title: status, source_type: 'pdf', size: 1, status, created_at: '2026-05-28T00:00:00Z', ...more,
});

describe('ProcessingProgress', () => {
  it('counts as queued only what is waiting for a worker', () => {
    render(
      <ProcessingProgress
        sources={[at('pending'), at('awaiting_confirmation'), at('indexed', { auto_analyze: false }), at('error')]}
        queueStats={null}
      />,
    );
    expect(screen.getByText('1 queued')).toBeInTheDocument();
  });

  it('is not shown for sources that only wait for a person', () => {
    const { container } = render(
      <ProcessingProgress sources={[at('awaiting_confirmation')]} queueStats={null} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
