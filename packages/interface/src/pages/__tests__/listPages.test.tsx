// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * What the Entities, Relationships and Templates pages promise in common:
 * a bulk delete takes only rows that are on screen, a failed load says so and
 * offers another try, and an emptied last page steps back.
 *
 * One fake server (a store per resource, paged as the API pages) sits behind
 * the mocked API client, so the real services and hooks run.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { installApiClientMock } from '../../test/mocks/apiClient';
import { makeWrapper } from '../../test/renderWithProviders';
import { apiClient } from '../../services/api/client';
import EdgesPage from '../EdgesPage';
import NodesPage from '../NodesPage';
import TemplatesPage from '../TemplatesPage';

vi.mock('../../services/api/client', () => installApiClientMock());

type Row = Record<string, unknown> & { id: string };

const CREATED = '2026-01-02T03:04:05Z';
const store: Record<string, Row[]> = {};
/** Resources whose list request fails, for as long as they are in the set. */
const failing = new Set<string>();

function rows(count: number, make: (n: number) => Row): Row[] {
  return Array.from({ length: count }, (_, i) => make(i + 1));
}

const padded = (n: number) => String(n).padStart(3, '0');
const node = (n: number): Row => ({
  id: `n${n}`, label: `Node ${padded(n)}`, template_id: 'person', properties: {}, created_at: CREATED, updated_at: CREATED,
});
const edge = (n: number): Row => ({
  id: `e${n}`, label: `Edge ${padded(n)}`, template_id: 'knows', source_node_id: 'n1', target_node_id: 'n2', properties: {}, created_at: CREATED,
});
const template = (n: number): Row => ({
  id: `t${n}`, name: `Template ${padded(n)}`, description: '', template_type: 'node', properties: [], is_system: false, created_at: CREATED, updated_at: CREATED,
});

function serve(resource: string, params: Record<string, unknown> = {}) {
  if (failing.has(resource)) throw new Error('the server is down');
  const all = store[resource].filter(
    (row) =>
      (!params.template_type || row.template_type === params.template_type) &&
      (params.include_system !== false || row.template_id !== 'system_lens'),
  );
  if (params.sort_by === 'label') {
    all.sort((a, b) => String(a.label).localeCompare(String(b.label)));
    if (params.sort_order === 'desc') all.reverse();
  }
  const page = Number(params.page ?? 1);
  const size = Number(params.page_size ?? 50);
  const pages = Math.ceil(all.length / size);
  return {
    data: {
      data: all.slice((page - 1) * size, page * size),
      pagination: { total: all.length, page, page_size: size, total_pages: pages, has_next: page < pages, has_prev: page > 1 },
    },
  };
}

function resourceOf(url: string): string {
  return url.split('/')[1];
}

const PAGES = [
  { name: 'Entities', Page: NodesPage, resource: 'nodes', make: node, row: 'Node', empty: /no entities yet|no templates available/i },
  { name: 'Relationships', Page: EdgesPage, resource: 'edges', make: edge, row: 'Edge', empty: /no relationships yet|no relationship templates|at least 2 entities/i },
  { name: 'Templates', Page: TemplatesPage, resource: 'templates', make: template, row: 'Template', empty: /no templates available/i },
];

beforeEach(() => {
  vi.clearAllMocks();
  failing.clear();
  store.nodes = rows(3, node);
  store.edges = rows(3, edge);
  store.templates = [
    { ...template(0), id: 'person', name: 'Person' },
    { ...template(0), id: 'knows', name: 'Knows', template_type: 'edge' },
  ];
  vi.mocked(apiClient.get).mockImplementation((async (url: string, config?: { params?: Record<string, unknown> }) =>
    resourceOf(url) in store ? serve(resourceOf(url), config?.params) : { data: {} }) as typeof apiClient.get);
  vi.mocked(apiClient.delete).mockImplementation((async (url: string) => {
    const [, resource, id] = url.split('/');
    store[resource] = store[resource].filter((row) => row.id !== id);
    return { data: {} };
  }) as typeof apiClient.delete);
  vi.mocked(apiClient.post).mockImplementation((async (url: string, body: { operations: { data: { id: string } }[] }) => {
    const ids = body.operations.map((op) => op.data.id);
    const resource = resourceOf(url);
    store[resource] = store[resource].filter((row) => !ids.includes(row.id));
    return { data: { success: ids.length, failed: 0, results: [], errors: [] } };
  }) as typeof apiClient.post);
});

// By text and label where a table of 50 rows is on screen: a role query works out
// the name and visibility of every cell, which takes seconds on a busy machine.
function tick(label: string) {
  const row = screen.getByText(label).closest('tr') as HTMLElement;
  fireEvent.click(within(row).getByRole('checkbox'));
}

function goToNextPage() {
  fireEvent.click(screen.getByLabelText('Next page'));
}

/** The ids the page asked the server to delete in bulk. */
function bulkDeleted(): string[] {
  return vi.mocked(apiClient.post).mock.calls.flatMap(([, body]) =>
    (body as { operations: { data: { id: string } }[] }).operations.map((op) => op.data.id),
  );
}

describe.each(PAGES)('$name page', ({ Page, resource, make, row, empty }) => {
  const show = () => render(<Page />, { wrapper: makeWrapper() });
  const firstOf = (n: number) => `${row} ${padded(n)}`;

  it('deletes in bulk only rows that are on screen, never rows ticked on another page', async () => {
    store[resource] = [...(resource === 'templates' ? store.templates : []), ...rows(60, make)];
    show();
    await screen.findByText(firstOf(1));
    tick(firstOf(1));
    expect(screen.getByText('Delete 1 Selected')).toBeInTheDocument();

    goToNextPage();
    await screen.findByText(firstOf(60));
    expect(screen.queryByText(/Delete \d+ Selected/)).not.toBeInTheDocument();

    tick(firstOf(60));
    fireEvent.click(screen.getByText('Delete 1 Selected'));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /delete|confirm/i }));
    await waitFor(() => expect(bulkDeleted()).toEqual([make(60).id]));
  });

  it('select all ticks the page on screen, not the pages behind it', async () => {
    store[resource] = [...(resource === 'templates' ? store.templates : []), ...rows(60, make)];
    show();
    await screen.findByText(firstOf(1));
    fireEvent.click(screen.getAllByRole('checkbox', { hidden: true })[0]);
    expect(await screen.findByText('Delete 50 Selected')).toBeInTheDocument();
  });

  it('says a load failed, offers another try, and does not look empty', async () => {
    failing.add(resource);
    show();

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/could not load/i);
    expect(alert).toHaveTextContent('the server is down');
    expect(screen.queryByText(empty)).not.toBeInTheDocument();

    failing.clear();
    store[resource] = [...(resource === 'templates' ? store.templates : []), ...rows(3, make)];
    fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText(firstOf(3))).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('steps back when the last page is emptied', async () => {
    const kept = resource === 'templates' ? store.templates : [];
    store[resource] = [...kept, ...rows(51 - kept.length, make)];
    show();
    await screen.findByText(firstOf(1));
    goToNextPage();
    const last = firstOf(51 - kept.length);
    await screen.findByText(last);
    tick(last);
    fireEvent.click(screen.getByText('Delete 1 Selected'));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /delete|confirm/i }));

    expect(await screen.findByText(firstOf(1))).toBeInTheDocument();
    expect(screen.queryByText(empty)).not.toBeInTheDocument();
  });
});

describe.each([
  { ...PAGES[0], column: 'Label', other: 'Template', sortBy: 'template' },
  { ...PAGES[1], column: 'Relationship', other: 'Target', sortBy: 'target' },
])('$name page: sorting', ({ Page, resource, make, row, column, other, sortBy }) => {
  it('orders the whole list, not the page on screen, and starts over at its first page', async () => {
    store[resource] = rows(60, make);
    render(<Page />, { wrapper: makeWrapper() });
    await screen.findByText(`${row} 001`);
    goToNextPage();
    await screen.findByText(`${row} 060`);
    expect(screen.queryByText(`${row} 030`)).not.toBeInTheDocument();

    fireEvent.click(screen.getByText(column));
    // The first page of the turned list: 060 down to 011.
    expect(await screen.findByText(`${row} 030`)).toBeInTheDocument();
    const labels = screen.getAllByText(new RegExp(`^${row} \\d+$`)).map((el) => el.textContent);
    expect([labels[0], labels[labels.length - 1]]).toEqual([`${row} 060`, `${row} 011`]);

    fireEvent.click(screen.getByText(other));
    await waitFor(() =>
      expect(apiClient.get).toHaveBeenCalledWith(`/${resource}`, {
        params: expect.objectContaining({ page: 1, sort_by: sortBy, sort_order: 'asc' }),
      }),
    );
    // The rows stay on screen while the next order loads.
    expect(screen.getByText(`${row} 030`)).toBeInTheDocument();
  });
});

describe('Entities page', () => {
  it('counts and pages only the entities it shows', async () => {
    store.nodes = [...rows(2, (n) => ({ ...node(n + 100), template_id: 'system_lens' })), ...rows(50, node)];
    render(<NodesPage />, { wrapper: makeWrapper() });
    await screen.findByText('Node 050');
    expect(screen.getByText('Showing 50 of 50 entities')).toBeInTheDocument();
  });

  it('a failed template load is a failure too, not "no templates"', async () => {
    failing.add('templates');
    render(<NodesPage />, { wrapper: makeWrapper() });
    expect(await screen.findByRole('alert')).toHaveTextContent('the server is down');
    expect(screen.queryByText('No templates available')).not.toBeInTheDocument();
  });

  it('counts entities in words that read right', async () => {
    render(<NodesPage />, { wrapper: makeWrapper() });
    await screen.findByText('Node 001');
    tick('Node 001');
    tick('Node 002');
    fireEvent.click(screen.getByText('Delete 2 Selected'));
    expect(await screen.findByText('Are you sure you want to delete 2 entities?')).toBeInTheDocument();
  });
});

describe('Templates page: editing', () => {
  const stored = { name: 'born', display_name: 'Born', property_type: 'date', required: false };
  const added = { name: 'died', display_name: 'Died', property_type: 'date', required: false };

  beforeEach(() => {
    store.templates = [{ ...template(1), description: 'A person', properties: [stored] }];
    vi.mocked(apiClient.patch).mockResolvedValue({ data: store.templates[0] } as never);
  });

  async function openEditor() {
    render(<TemplatesPage />, { wrapper: makeWrapper() });
    const row = (await screen.findByText('Template 001')).closest('tr') as HTMLElement;
    fireEvent.click(within(row).getByRole('button', { name: /edit/i }));
    return screen.findByRole('dialog');
  }

  it('sends only the field the person changed', async () => {
    const dialog = await openEditor();
    fireEvent.change(within(dialog).getByRole('textbox', { name: /description/i }), { target: { value: 'Someone' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(apiClient.patch).toHaveBeenCalledWith('/templates/t1', { description: 'Someone' }));
  });

  it('a property edit keeps a property someone else added meanwhile', async () => {
    const dialog = await openEditor();
    vi.mocked(apiClient.get).mockImplementation((async () => ({
      data: { ...store.templates[0], properties: [stored, added] },
    })) as unknown as typeof apiClient.get);
    fireEvent.click(within(dialog).getByRole('tab', { name: 'Raw JSON' }));
    const field = within(dialog).getByPlaceholderText('[]');
    // Typed by hand: every stop on the way is not JSON yet, and must stay in the box.
    fireEvent.change(field, { target: { value: '[{"name": "born"' } });
    expect(field).toHaveValue('[{"name": "born"');
    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled();
    const edited = { ...stored, required: true };
    fireEvent.change(field, { target: { value: JSON.stringify([edited]) } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(apiClient.patch).toHaveBeenCalledWith('/templates/t1', { properties: [edited, added] }),
    );
  });
});
