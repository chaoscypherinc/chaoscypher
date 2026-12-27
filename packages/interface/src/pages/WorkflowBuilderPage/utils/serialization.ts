// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Workflow Serialization Utilities
 *
 * Converts between ReactFlow canvas state and API workflow format.
 * Handles node/edge to step conversion and vice versa.
 */

import type { Node, Edge } from '@xyflow/react';
import type {
  WorkflowStepNodeData,
  TriggerNodeData,
  EventTriggerNodeData,
  WorkflowMetadata,
  ValidationError,
} from '../types';
import type { WorkflowStep, WorkflowStepCreate, WorkflowTrigger } from '../../../services/api/workflows';

// ============================================================================
// Canvas to API Conversion (Serialize)
// ============================================================================

/** A workflow step in API format, together with the canvas node it came from. */
export interface SerializedStep {
  /** Canvas node id the step was serialized from. */
  nodeId: string;
  /**
   * Step payload. Until {@link withServerIds} has run, `depends_on` and the
   * references in `configuration` name canvas nodes.
   */
  step: WorkflowStepCreate;
}

/**
 * Convert canvas nodes and edges to API workflow steps, in dependency order:
 * a step always comes after the steps it depends on.
 */
export function serializeWorkflowSteps(
  nodes: Node[],
  edges: Edge[]
): SerializedStep[] {
  const stepNodes = nodes.filter((n) => n.type === 'stepNode') as Node<WorkflowStepNodeData>[];

  // Only steps can be depended on. An edge from the start box or a trigger
  // says "this step is first", which the API writes as no dependency at all.
  const stepNodeIds = new Set(stepNodes.map((n) => n.id));
  const dependencyMap = buildDependencyMap(edges.filter((e) => stepNodeIds.has(e.source)));

  return topologicalSort(stepNodes, dependencyMap).map((node, index) => ({
    nodeId: node.id,
    step: {
      step_number: index + 1,
      name: node.data.name,
      description: node.data.description,
      tool_type: node.data.toolType,
      tool_id: node.data.toolId,
      configuration: node.data.configuration || {},
      depends_on: dependencyMap[node.id] || [],
      continue_on_error: node.data.continueOnError || false,
      thinking_mode: node.data.thinkingMode,
    },
  }));
}

/** `{{ steps.<id>` at the start of a variable reference. */
const STEP_REFERENCE = /(\{\{\s*steps\.)([^.}\s]+)/g;

/**
 * Name steps by their server id instead of their canvas node id, in
 * `depends_on` and in every variable reference. The engine knows no other id.
 */
export function withServerIds(
  step: WorkflowStepCreate,
  serverIdOf: (nodeId: string) => string
): WorkflowStepCreate {
  const rewrite = (value: unknown): unknown => {
    if (typeof value === 'string') {
      return value.replace(STEP_REFERENCE, (_match, prefix: string, id: string) => prefix + serverIdOf(id));
    }
    if (Array.isArray(value)) return value.map(rewrite);
    if (value && typeof value === 'object') {
      return Object.fromEntries(Object.entries(value).map(([key, v]) => [key, rewrite(v)]));
    }
    return value;
  };

  return {
    ...step,
    configuration: rewrite(step.configuration) as Record<string, unknown>,
    depends_on: (step.depends_on ?? []).map(serverIdOf),
  };
}

/**
 * Build dependency map from edges (target -> sources)
 */
function buildDependencyMap(edges: Edge[]): Record<string, string[]> {
  const map: Record<string, string[]> = {};

  for (const edge of edges) {
    if (!map[edge.target]) {
      map[edge.target] = [];
    }
    map[edge.target].push(edge.source);
  }

  return map;
}

/**
 * Topological sort of nodes based on dependencies
 */
function topologicalSort<T extends Node>(
  nodes: T[],
  dependencyMap: Record<string, string[]>
): T[] {
  const visited = new Set<string>();
  const result: T[] = [];
  const nodeMap = new Map(nodes.map((n) => [n.id, n]));

  function visit(nodeId: string) {
    if (visited.has(nodeId)) return;
    visited.add(nodeId);

    const deps = dependencyMap[nodeId] || [];
    for (const depId of deps) {
      if (nodeMap.has(depId)) {
        visit(depId);
      }
    }

    const node = nodeMap.get(nodeId);
    if (node) {
      result.push(node);
    }
  }

  for (const node of nodes) {
    visit(node.id);
  }

  return result;
}

// ============================================================================
// API to Canvas Conversion (Deserialize)
// ============================================================================

/**
 * Convert API workflow steps and triggers to canvas nodes and edges
 *
 * @param workflow - Workflow metadata
 * @param steps - Workflow steps from API
 * @param triggers - Optional triggers for this workflow (if provided, creates EventTriggerNodes)
 */
export function deserializeWorkflow(
  _workflow: WorkflowMetadata,
  steps: WorkflowStep[],
  triggers?: WorkflowTrigger[]
): { nodes: Node[]; edges: Edge[] } {
  const nodes: Node[] = [];
  const edges: Edge[] = [];

  // Create trigger nodes based on whether we have triggers
  const triggerNodeIds: string[] = [];

  if (triggers && triggers.length > 0) {
    // Create an EventTriggerNode for each trigger
    const TRIGGER_SPACING = 180;
    const startX = 250 - ((triggers.length - 1) * TRIGGER_SPACING) / 2;

    triggers.forEach((trigger, index) => {
      const nodeId = `trigger-${trigger.id}`;
      const triggerNode: Node<EventTriggerNodeData> = {
        id: nodeId,
        type: 'eventTriggerNode',
        position: { x: startX + index * TRIGGER_SPACING, y: 50 },
        data: {
          triggerId: trigger.id,
          name: trigger.name,
          eventSource: trigger.event_source,
          filters: trigger.filters || {},
          workflowInputs: trigger.workflow_inputs,
          enabled: trigger.enabled,
          priority: trigger.priority,
        },
      };
      nodes.push(triggerNode);
      triggerNodeIds.push(nodeId);
    });
  } else {
    // No triggers - create a simple trigger node for manual execution
    const triggerNode: Node<TriggerNodeData> = {
      id: 'trigger',
      type: 'triggerNode',
      position: { x: 250, y: 50 },
      data: {
        eventSource: 'manual',
        filters: {},
        label: 'Manual Trigger',
      },
    };
    nodes.push(triggerNode);
    triggerNodeIds.push('trigger');
  }

  // Convert steps to nodes
  const VERTICAL_SPACING = 150;
  const HORIZONTAL_SPACING = 300;

  steps.forEach((step, index) => {
    const node: Node<WorkflowStepNodeData> = {
      id: step.id,
      type: 'stepNode',
      position: {
        x: 250 + (index % 3) * HORIZONTAL_SPACING,
        y: 200 + Math.floor(index / 3) * VERTICAL_SPACING,
      },
      data: {
        stepId: step.id,
        name: step.name,
        description: step.description,
        toolType: step.tool_type,
        toolId: step.tool_id,
        toolName: step.name,
        toolCategory: getCategoryFromToolId(step.tool_id),
        configuration: step.configuration || {},
        continueOnError: step.continue_on_error,
        thinkingMode: step.thinking_mode,
      },
    };

    nodes.push(node);
  });

  // Create edges from depends_on. Older saves wrote the canvas ids of the start
  // box, triggers and unsaved steps there; an id that is no step means nothing.
  const stepIds = new Set(steps.map((s) => s.id));
  const rootSteps: WorkflowStep[] = [];
  steps.forEach((step) => {
    const dependencies = (step.depends_on ?? []).filter((id) => stepIds.has(id));
    if (dependencies.length === 0) rootSteps.push(step);
    dependencies.forEach((depId) => {
      edges.push({
        id: `${depId}-${step.id}`,
        source: depId,
        target: step.id,
        type: 'workflowEdge',
      });
    });
  });

  // Connect all trigger nodes to root steps (steps with no dependencies)
  triggerNodeIds.forEach((triggerNodeId) => {
    rootSteps.forEach((step) => {
      edges.push({
        id: `${triggerNodeId}-${step.id}`,
        source: triggerNodeId,
        target: step.id,
        type: 'workflowEdge',
      });
    });
  });

  // Apply auto-layout if we have many nodes
  if (nodes.length > 1) {
    applyAutoLayout(nodes, edges, triggerNodeIds);
  }

  return { nodes, edges };
}

/**
 * Extract category from tool ID (e.g., "ai.prompt" -> "ai")
 */
function getCategoryFromToolId(toolId: string): string {
  const parts = toolId.split('.');
  return parts[0] || 'other';
}

/**
 * Simple auto-layout algorithm (top-to-bottom flow)
 *
 * @param nodes - All canvas nodes
 * @param edges - All canvas edges
 * @param triggerNodeIds - IDs of trigger nodes (to start layout from)
 */
function applyAutoLayout(
  nodes: Node[],
  edges: Edge[],
  triggerNodeIds: string[] = ['trigger']
): void {
  const VERTICAL_SPACING = 150;
  const HORIZONTAL_OFFSET = 250;
  const TRIGGER_SPACING = 180;

  // Position trigger nodes at the top
  const triggerNodes = nodes.filter((n) => triggerNodeIds.includes(n.id));
  const startX = HORIZONTAL_OFFSET - ((triggerNodes.length - 1) * TRIGGER_SPACING) / 2;
  triggerNodes.forEach((node, idx) => {
    node.position = { x: startX + idx * TRIGGER_SPACING, y: 50 };
  });

  // Build level map based on dependencies
  const levelMap = new Map<string, number>();
  const childrenMap = new Map<string, string[]>();

  // Initialize trigger nodes at level 0
  triggerNodeIds.forEach((id) => levelMap.set(id, 0));

  // Initialize other nodes with undefined level
  nodes.forEach((n) => {
    if (!triggerNodeIds.includes(n.id)) {
      levelMap.set(n.id, -1); // Unvisited
    }
  });

  // Build children map from edges
  edges.forEach((e) => {
    const children = childrenMap.get(e.source) || [];
    if (!children.includes(e.target)) {
      children.push(e.target);
    }
    childrenMap.set(e.source, children);
  });

  // Calculate levels (BFS from all trigger nodes)
  const queue = [...triggerNodeIds];
  while (queue.length > 0) {
    const nodeId = queue.shift()!;
    const currentLevel = levelMap.get(nodeId) || 0;
    const children = childrenMap.get(nodeId) || [];

    children.forEach((childId) => {
      const childLevel = levelMap.get(childId) || -1;
      // Update if unvisited or if we found a longer path
      if (childLevel < currentLevel + 1) {
        levelMap.set(childId, currentLevel + 1);
        queue.push(childId);
      }
    });
  }

  // Group nodes by level (excluding trigger nodes which are already positioned)
  const levelGroups = new Map<number, Node[]>();
  nodes.forEach((n) => {
    if (!triggerNodeIds.includes(n.id)) {
      const level = levelMap.get(n.id) || 1;
      const group = levelGroups.get(level) || [];
      group.push(n);
      levelGroups.set(level, group);
    }
  });

  // Position nodes by level
  levelGroups.forEach((group, level) => {
    const nodeSpacing = 200;
    const groupStartX = HORIZONTAL_OFFSET - ((group.length - 1) * nodeSpacing) / 2;
    group.forEach((node, idx) => {
      node.position = {
        x: groupStartX + idx * nodeSpacing,
        y: 50 + level * VERTICAL_SPACING,
      };
    });
  });
}

// ============================================================================
// Validation
// ============================================================================

/**
 * Validate workflow configuration
 */
export function validateWorkflow(
  nodes: Node[],
  edges: Edge[]
): ValidationError[] {
  const errors: ValidationError[] = [];

  // Check for at least one step
  const stepNodes = nodes.filter((n) => n.type === 'stepNode');
  if (stepNodes.length === 0) {
    errors.push({ message: 'Workflow must have at least one step' });
  }

  // Check for disconnected nodes
  const connectedNodes = new Set<string>();
  edges.forEach((e) => {
    connectedNodes.add(e.source);
    connectedNodes.add(e.target);
  });

  stepNodes.forEach((node) => {
    if (!connectedNodes.has(node.id)) {
      errors.push({
        nodeId: node.id,
        message: `Step "${(node.data as WorkflowStepNodeData).name}" is not connected to the workflow`,
      });
    }
  });

  // Check for required configuration in step nodes
  stepNodes.forEach((node) => {
    const data = node.data as WorkflowStepNodeData;
    if (!data.name) {
      errors.push({
        nodeId: node.id,
        field: 'name',
        message: 'Step name is required',
      });
    }
    if (!data.toolId) {
      errors.push({
        nodeId: node.id,
        field: 'toolId',
        message: 'Tool selection is required',
      });
    }
  });

  // Check for cycles (would cause infinite execution)
  const hasCycle = detectCycle(nodes, edges);
  if (hasCycle) {
    errors.push({ message: 'Workflow contains a cycle, which is not allowed' });
  }

  return errors;
}

/**
 * Detect cycles in the workflow graph
 */
function detectCycle(nodes: Node[], edges: Edge[]): boolean {
  const adjacencyList = new Map<string, string[]>();
  nodes.forEach((n) => adjacencyList.set(n.id, []));
  edges.forEach((e) => {
    const list = adjacencyList.get(e.source) || [];
    list.push(e.target);
    adjacencyList.set(e.source, list);
  });

  const visited = new Set<string>();
  const recursionStack = new Set<string>();

  function hasCycleUtil(nodeId: string): boolean {
    visited.add(nodeId);
    recursionStack.add(nodeId);

    const neighbors = adjacencyList.get(nodeId) || [];
    for (const neighbor of neighbors) {
      if (!visited.has(neighbor)) {
        if (hasCycleUtil(neighbor)) return true;
      } else if (recursionStack.has(neighbor)) {
        return true;
      }
    }

    recursionStack.delete(nodeId);
    return false;
  }

  for (const node of nodes) {
    if (!visited.has(node.id)) {
      if (hasCycleUtil(node.id)) return true;
    }
  }

  return false;
}
