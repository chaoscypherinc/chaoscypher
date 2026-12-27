// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

import QuickActions from '../QuickActions';

describe('QuickActions', () => {
  it.each([
    ['Reply yes', 'Yes, please proceed.'],
    ['Reply no', 'No, please stop.'],
  ])('"%s" says what it sends, and sends that', (label, reply) => {
    const onQuickAction = vi.fn();
    const { container } = render(<QuickActions onQuickAction={onQuickAction} />);

    const button = screen.getByRole('button', { name: `${label}. Sends: ${reply}` });
    expect(button).toHaveTextContent(new RegExp(`^${label}$`));
    fireEvent.click(button);

    expect(onQuickAction).toHaveBeenCalledExactlyOnceWith(reply);
    // Not the tool approval: neither its words nor a tick.
    expect(container).not.toHaveTextContent(/approve/i);
    expect(container.querySelector('svg')).toBeNull();
  });
});
