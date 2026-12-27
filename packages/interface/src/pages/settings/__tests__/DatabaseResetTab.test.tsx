// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import DatabaseResetTab from '../DatabaseResetTab';
import { settingsApi } from '../../../services/api/settings';

vi.mock('../../../services/api/settings', () => ({
  settingsApi: { resetKnowledge: vi.fn(), resetAll: vi.fn() },
}));

const openReset = (heading: string, button: string) => {
  render(<DatabaseResetTab />);
  const row = screen.getByText(heading).closest('.MuiAccordion-root') as HTMLElement;
  fireEvent.click(within(row).getByRole('button', { name: button }));
  return screen.getByRole('dialog');
};

describe('DatabaseResetTab', () => {
  beforeEach(() => vi.clearAllMocks());

  it.each([
    ['Reset Knowledge Base', 'Reset'],
    ['Reset ALL Data', 'Reset Everything'],
  ])('%s says the uploaded files go too, before anything happens', (heading, button) => {
    const dialog = openReset(heading, button);

    expect(dialog).toHaveTextContent('The files you uploaded are deleted from this server too.');
    expect(dialog).toHaveTextContent('Backups do not contain them');
    expect(settingsApi.resetKnowledge).not.toHaveBeenCalled();
    expect(settingsApi.resetAll).not.toHaveBeenCalled();
  });

  it('says when files could not be deleted', async () => {
    vi.mocked(settingsApi.resetKnowledge).mockResolvedValue({
      status: 'success',
      sources_deleted: 3,
      uploads_deleted: 2,
      uploads_left: 1,
    });
    const dialog = openReset('Reset Knowledge Base', 'Reset');
    fireEvent.click(within(dialog).getByRole('checkbox'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Reset' }));

    expect(await screen.findByText(/the uploaded files of 2 sources/)).toHaveTextContent(
      'The files of 1 sources could not be deleted yet',
    );
  });

  it('says when files could not be looked up, and stays on the page', async () => {
    const timer = vi.spyOn(window, 'setTimeout');
    vi.mocked(settingsApi.resetAll).mockResolvedValue({
      status: 'complete',
      uploads_deleted: null,
      uploads_left: null,
    });
    const dialog = openReset('Reset ALL Data', 'Reset Everything');
    fireEvent.click(within(dialog).getByRole('checkbox'));
    fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: 'CONFIRM' } });
    const buttons = within(dialog).getAllByRole('button');
    fireEvent.click(buttons[buttons.length - 1]);

    const note = await screen.findByText(/All data reset/);
    expect(note).toHaveTextContent(
      'The uploaded files could not be looked up, so some may remain on this server.',
    );
    expect(note).not.toHaveTextContent('0 sources');
    expect(timer.mock.calls.filter(([, delay]) => delay === 2000)).toEqual([]);
    timer.mockRestore();
  });
});
