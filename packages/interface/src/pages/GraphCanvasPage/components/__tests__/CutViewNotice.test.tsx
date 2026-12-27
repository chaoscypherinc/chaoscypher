// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { CutViewNotice } from '../CutViewNotice';

describe('CutViewNotice', () => {
  it('says how much of a larger graph is shown', () => {
    render(<CutViewNotice cutTo={{ nodes: 5000, edges: 812 }} />);
    expect(screen.getByRole('alert')).toHaveTextContent(
      /Not the whole graph: 5.?000 entities and 812 relationships are shown/,
    );
  });

  it('says nothing when the canvas holds the whole view', () => {
    const { container } = render(<CutViewNotice cutTo={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});
