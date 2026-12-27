// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * What a person draws and types in the workflow builder is what Save writes.
 *
 * The real hooks run against a small stand-in for the server behind the API
 * client, with the two real builder routes, so that the change of address after
 * the first save is the one the app makes.
 */

import type { DragEvent, MouseEvent } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, waitFor } from '@testing-library/react';
import { Route, Routes } from 'react-router';
import { ReactFlowProvider } from '@xyflow/react';
import { installApiClientMock } from '../../../../test/mocks/apiClient';
import { makeWrapper } from '../../../../test/renderWithProviders';
import { apiClient } from '../../../../services/api/client';
import { useSwitchedOffTriggers, useTriggers } from '../../../../services/api/useTriggers';
import { useWorkflowBuilder } from '../useWorkflowBuilder';

vi.mock('../../../../services/api/client', () => installApiClientMock());

const api = apiClient as unknown as ReturnType<typeof installApiClientMock>['apiClient'];

type Row = Record<string, unknown> & { id: string };

let server: { workflow: Row | null; steps: Row[]; triggers: Row[] };

/** Answers what the builder asks for. Only one workflow, `wf-1`, ever exists. */
function serve() {
  let created = 0;
  const change = (rows: Row[], url: string, patch: object) => {
    const row = rows.find((r) => url.endsWith(`/${r.id}`));
    if (!row) throw new Error(`404 ${url}`);
    return { data: Object.assign(row, patch) };
  };

  api.get.mockImplementation(async (url: string, config?: { params?: object }) => {
    if (url === '/workflows/wf-1' && server.workflow) return { data: { ...server.workflow } };
    if (url === '/workflows/wf-1/steps') return { data: server.steps.map((s) => ({ ...s })) };
    if (url === '/workflows/wf-1/triggers') return { data: server.triggers.map((t) => ({ ...t })) };
    if (url === '/triggers') {
      const switchedOff = config?.params && 'switched_off_by_update' in config.params;
      const rows = server.triggers.filter((t) => !switchedOff || t.switched_off_by_update);
      return { data: { data: rows.map((t) => ({ ...t })), pagination: { total: rows.length } } };
    }
    if (url.startsWith('/tools/system/')) throw new Error('404');
    return { data: {} };
  });
  api.post.mockImplementation(async (url: string, body: object) => {
    if (url === '/workflows') {
      server.workflow = { id: 'wf-1', ...body };
      return { data: { ...server.workflow } };
    }
    const row = { id: `server-${++created}`, ...body };
    (url === '/triggers' ? server.triggers : server.steps).push(row);
    return { data: { ...row } };
  });
  api.patch.mockImplementation(async (url: string, body: object) => {
    if (url === '/workflows/wf-1') return { data: Object.assign(server.workflow as Row, body) };
    if (url.includes('/steps/')) return change(server.steps, url, body);
    // As the server does: switching a trigger on takes the mark off it.
    const on = 'enabled' in body && body.enabled === true;
    return change(server.triggers, url, { ...body, ...(on && { switched_off_by_update: false }) });
  });
  api.delete.mockImplementation(async (url: string) => {
    server.steps = server.steps.filter((s) => !url.endsWith(`/${s.id}`));
    server.triggers = server.triggers.filter((t) => !url.endsWith(`/${t.id}`));
    return { data: {} };
  });
}

function storedStep(id: string, dependsOn: string[] = []): Row {
  return {
    id,
    workflow_id: 'wf-1',
    step_number: 1,
    name: id,
    tool_type: 'system_tool',
    tool_id: 'ai.prompt',
    configuration: {},
    depends_on: dependsOn,
    continue_on_error: false,
  };
}

/** The builder at `path`, with the two trigger queries of the pages around it. */
function open(path: string) {
  let builder: ReturnType<typeof useWorkflowBuilder> | undefined;
  let triggers: ReturnType<typeof useTriggers> | undefined;
  let switchedOff: ReturnType<typeof useSwitchedOffTriggers> | undefined;
  function Host() {
    builder = useWorkflowBuilder();
    triggers = useTriggers();
    switchedOff = useSwitchedOffTriggers();
    return null;
  }
  const Providers = makeWrapper({ initialEntries: [path] });
  render(
    <Providers>
      <ReactFlowProvider>
        <Routes>
          <Route path="/automations/builder" element={<Host />} />
          <Route path="/automations/builder/:workflowId" element={<Host />} />
        </Routes>
      </ReactFlowProvider>
    </Providers>,
  );
  return {
    get builder() {
      return builder!;
    },
    get triggers() {
      return triggers!.data;
    },
    get switchedOff() {
      return switchedOff!.data?.total;
    },
  };
}

type View = ReturnType<typeof open>;

function dropTool(view: View) {
  const tool = { id: 'ai.prompt', name: 'AI Prompt', description: '', category: 'ai' };
  const event = {
    preventDefault: () => {},
    clientX: 0,
    clientY: 0,
    dataTransfer: {
      getData: (type: string) => (type === 'application/workflow-tool' ? JSON.stringify(tool) : ''),
    },
  } as unknown as DragEvent<HTMLDivElement>;
  act(() => view.builder.onDrop(event));
}

function type(view: View, field: string, value: unknown) {
  act(() => view.builder.propertyPanel.handleChange(field, value));
}

/** As the canvas does it: the clicked node comes as a new object, marked selected. */
function click(view: View, nodeId: string) {
  const node = view.builder.nodes.find((n) => n.id === nodeId)!;
  act(() => view.builder.handleNodeClick({} as MouseEvent, { ...node, selected: true }));
}

async function save(view: View) {
  await act(async () => view.builder.handleSave());
  await waitFor(() => expect(view.builder.isSaving).toBe(false));
}

/** The canvas's name for a step. */
function nameOf(view: View, nodeId: string) {
  return view.builder.nodes.find((n) => n.id === nodeId)?.data.name;
}

const storedNames = () => server.steps.map((s) => s.name);

beforeEach(() => {
  vi.clearAllMocks();
  server = { workflow: null, steps: [], triggers: [] };
  serve();
});

/** A new workflow with two steps drawn one after the other; the second is selected. */
async function drawWorkflow() {
  const view = open('/automations/builder');
  await waitFor(() => expect(view.builder.nodes).toHaveLength(1));
  let source = view.builder.nodes[0].id;
  for (let step = 0; step < 2; step++) {
    // A new step's id is the time it was dropped.
    await new Promise((resolve) => setTimeout(resolve, 2));
    dropTool(view);
    const target = view.builder.selectedNode!.id;
    const connection = { source, target, sourceHandle: null, targetHandle: null };
    act(() => view.builder.onConnect(connection));
    source = target;
  }
  return view;
}

async function createWorkflow() {
  const view = await drawWorkflow();
  await act(() => view.builder.handleSettingsSave({ name: 'New', input_schema: {} }));
  await waitFor(() => expect(view.builder.isSaving).toBe(false));
  expect(storedNames()).toEqual(['AI Prompt', 'AI Prompt']);
  expect(view.builder.isDirty).toBe(false);
  return view;
}

describe('after the first save of a new workflow', () => {
  it('an edit in the panel that is still open is saved', async () => {
    const view = await createWorkflow();

    type(view, 'name', 'Renamed');
    act(() => void view.builder.propertyPanel.handleApply());
    await save(view);

    expect(storedNames()).toEqual(['AI Prompt', 'Renamed']);
  });

  it('a step deleted from that panel is deleted', async () => {
    const view = await createWorkflow();

    act(() => view.builder.deleteSelectedNode());
    await save(view);

    expect(server.steps).toHaveLength(1);
  });

  it('an edit made while that save ran is kept, and counts as unsaved', async () => {
    const view = await drawWorkflow();

    let saving: Promise<void> | undefined;
    act(() => {
      saving = view.builder.handleSettingsSave({ name: 'New', input_schema: {} });
    });
    type(view, 'name', 'Typed meanwhile');
    await act(async () => saving);

    expect(storedNames()).toEqual(['AI Prompt', 'AI Prompt']);
    expect(view.builder.isDirty).toBe(true);
    await save(view);
    expect(storedNames()).toEqual(['AI Prompt', 'Typed meanwhile']);
    expect(view.builder.isDirty).toBe(false);
  });
});

describe('edits typed in the panel and not applied', () => {
  async function openStored() {
    server.workflow = { id: 'wf-1', name: 'Stored' };
    server.steps = [storedStep('one'), storedStep('two', ['one'])];
    const view = open('/automations/builder/wf-1');
    await waitFor(() => expect(view.builder.nodes).toHaveLength(3));
    return view;
  }

  it('are saved, and count as unsaved until then', async () => {
    const view = await openStored();
    click(view, 'one');
    expect(view.builder.isDirty).toBe(false);

    type(view, 'name', 'Typed');
    expect(view.builder.isDirty).toBe(true);
    await save(view);

    expect(storedNames()).toEqual(['Typed', 'two']);
    expect(view.builder.isDirty).toBe(false);
    expect(view.builder.propertyPanel.isDirty).toBe(false);
  });

  it('stay with their step when another step, the canvas or a new step is selected', async () => {
    const view = await openStored();

    click(view, 'one');
    type(view, 'name', 'First');
    click(view, 'two');
    expect(nameOf(view, 'one')).toBe('First');
    expect(view.builder.propertyPanel.localData.name).toBe('two');

    type(view, 'name', 'Second');
    act(() => view.builder.handlePaneClick());
    expect(nameOf(view, 'two')).toBe('Second');

    click(view, 'one');
    type(view, 'name', 'Third');
    dropTool(view);
    expect(nameOf(view, 'one')).toBe('Third');
  });

  it('survive a second click on the same step', async () => {
    const view = await openStored();
    click(view, 'one');
    type(view, 'name', 'Typed');
    click(view, 'one');
    expect(view.builder.propertyPanel.localData.name).toBe('Typed');
  });
});

it('closes the panel of a step that an undo took away', async () => {
  const view = open('/automations/builder');
  await waitFor(() => expect(view.builder.nodes).toHaveLength(1));
  dropTool(view);
  expect(view.builder.isPropertiesPanelOpen).toBe(true);

  act(() => view.builder.handleUndo());

  expect(view.builder.nodes).toHaveLength(1);
  expect(view.builder.selectedNode).toBeNull();
  expect(view.builder.isPropertiesPanelOpen).toBe(false);
});

it('a save refreshes the trigger list and the notice about switched-off triggers', async () => {
  server.workflow = { id: 'wf-1', name: 'Stored' };
  server.steps = [storedStep('one')];
  server.triggers = [
    {
      id: 't1',
      name: 'Mail',
      event_source: 'node.create',
      workflow_id: 'wf-1',
      filters: {},
      workflow_inputs: null,
      enabled: false,
      priority: 0,
      switched_off_by_update: true,
    },
  ];
  const view = open('/automations/builder/wf-1');
  await waitFor(() => expect(view.builder.nodes).toHaveLength(2));
  await waitFor(() => expect(view.switchedOff).toBe(1));

  click(view, 'trigger-t1');
  type(view, 'enabled', true);
  await save(view);

  await waitFor(() => expect(view.switchedOff).toBe(0));
  await waitFor(() => expect(view.triggers?.[0].enabled).toBe(true));
});
