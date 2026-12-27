// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/** The export choices are the ones the export writes something for. */

import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import ImportExportSection from '../ImportExportSection';
import type { ExportOptions } from '../../../services/api/data';
import type { Settings } from '../../../types';

const ALL_OFF: ExportOptions = {
  includeTemplates: false,
  includeKnowledge: false,
  includeWorkflows: false,
  includeSources: false,
  includeEmbeddings: false,
};

function openExport(exportOptions: ExportOptions) {
  const setExportOptions = vi.fn();
  render(
    <ImportExportSection
      settings={{ export: { export_license: 'CC-BY-4.0', export_tags: [] } } as unknown as Settings}
      setSettings={vi.fn()}
      importing={false}
      exporting={false}
      importSuccess={false}
      importError={null}
      setImportError={vi.fn()}
      fileInputRef={{ current: null }}
      handleExport={async () => {}}
      handleImport={async () => {}}
      exportOptions={exportOptions}
      setExportOptions={setExportOptions}
    />,
  );
  fireEvent.click(screen.getByText('Import & Export'));
  fireEvent.click(screen.getByRole('button', { name: 'Export' }));
  return setExportOptions;
}

describe('ImportExportSection export choices', () => {
  it('offers one choice for each option the export takes, and no Lenses', () => {
    const setExportOptions = openExport(ALL_OFF);

    const choices = screen.getAllByRole('checkbox');
    choices.forEach((choice) => fireEvent.click(choice));

    const switched = setExportOptions.mock.calls.map(([options]) =>
      Object.keys(options).filter((key) => options[key]),
    );
    expect(switched).toEqual(Object.keys(ALL_OFF).map((key) => [key]));
    expect(screen.queryByText(/lens/i)).toBeNull();
  });

  it('cannot export nothing', () => {
    openExport(ALL_OFF);

    expect(screen.getByRole('button', { name: 'Export Now' })).toBeDisabled();
  });
});
