// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * useWorkflowSerialization: Hook for workflow save/load operations
 *
 * Handles converting between canvas state and API format,
 * saving workflows, and loading existing workflows.
 */

import { useState, useCallback, useRef } from 'react';
import type { Node, Edge } from '@xyflow/react';
import { workflowsApi } from '../../../services/api/workflows';
import { triggersApi } from '../../../services/api/triggers';
import {
  serializeWorkflowSteps,
  deserializeWorkflow,
  validateWorkflow,
  withServerIds,
} from '../utils/serialization';
import type {
  ValidationError,
  WorkflowMetadata,
  WorkflowStepNodeData,
  EventTriggerNodeData,
} from '../types';

interface UseWorkflowSerializationOptions {
  onSuccess?: (message: string) => void;
  onError?: (error: string) => void;
}

interface UseWorkflowSerializationResult {
  // State
  workflow: WorkflowMetadata | null;
  isLoading: boolean;
  isSaving: boolean;
  error: string | null;
  validationErrors: ValidationError[];

  // Actions
  loadWorkflow: (workflowId: string) => Promise<{ nodes: Node[]; edges: Edge[] } | null>;
  /** Write the canvas to a workflow that exists on the server. */
  saveWorkflow: (
    workflowId: string,
    nodes: Node[],
    edges: Edge[],
    metadata: Partial<WorkflowMetadata>
  ) => Promise<string | null>;
  validate: (nodes: Node[], edges: Edge[]) => ValidationError[];
}

export function useWorkflowSerialization(
  options: UseWorkflowSerializationOptions = {}
): UseWorkflowSerializationResult {
  const { onSuccess, onError } = options;

  const [workflow, setWorkflow] = useState<WorkflowMetadata | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [validationErrors, setValidationErrors] = useState<ValidationError[]>([]);

  // The step or trigger each canvas node was created as, for the life of the
  // page. It is not kept on the nodes: undo puts back nodes from before a save,
  // and the next save then deleted and recreated their steps.
  const createdIds = useRef(new Map<string, string>());

  /**
   * Load an existing workflow from the API
   */
  const loadWorkflow = useCallback(
    async (workflowId: string): Promise<{ nodes: Node[]; edges: Edge[] } | null> => {
      setIsLoading(true);
      setError(null);

      try {
        // Fetch workflow metadata, steps, and triggers in parallel
        const [workflowData, steps, triggers] = await Promise.all([
          workflowsApi.get(workflowId),
          workflowsApi.listSteps(workflowId),
          // A failed trigger fetch fails the load. Read as "no triggers", it put
          // no trigger nodes on the canvas, and the next save deleted every
          // trigger the server had for this workflow.
          workflowsApi.listTriggers(workflowId),
        ]);

        setWorkflow(workflowData as WorkflowMetadata);

        // Convert to canvas format (now with triggers)
        const { nodes, edges } = deserializeWorkflow(
          workflowData as WorkflowMetadata,
          steps,
          triggers
        );

        return { nodes, edges };
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Failed to load workflow';
        setError(message);
        onError?.(message);
        return null;
      } finally {
        setIsLoading(false);
      }
    },
    [onError]
  );

  /**
   * Save the canvas to an existing workflow
   */
  const saveWorkflow = useCallback(
    async (
      workflowId: string,
      nodes: Node[],
      edges: Edge[],
      metadata: Partial<WorkflowMetadata>
    ): Promise<string | null> => {
      // Validate first
      const errors = validateWorkflow(nodes, edges);
      setValidationErrors(errors);
      if (errors.length > 0) {
        const message = `Validation failed: ${errors[0].message}`;
        setError(message);
        onError?.(message);
        return null;
      }

      setIsSaving(true);
      setError(null);

      try {
        // Read what the server holds before writing anything. A failed trigger
        // fetch fails the save: read as "no triggers", it created every trigger
        // on the canvas a second time.
        const [existingSteps, existingTriggers] = await Promise.all([
          workflowsApi.listSteps(workflowId),
          workflowsApi.listTriggers(workflowId),
        ]);

        // Update workflow metadata
        await workflowsApi.update(workflowId, {
          name: metadata.name,
          description: metadata.description,
          category: metadata.category,
          tags: metadata.tags,
        });

        // Every canvas node with the server id it already has, if any.
        const serverIds = new Map<string, string>();
        for (const node of nodes) {
          const { stepId, triggerId } = node.data as Partial<
            WorkflowStepNodeData & EventTriggerNodeData
          >;
          const id = createdIds.current.get(node.id) ?? stepId ?? triggerId;
          if (id) serverIds.set(node.id, id);
        }
        const assignId = (nodeId: string, id: string) => {
          createdIds.current.set(nodeId, id);
          serverIds.set(nodeId, id);
        };
        const existingStepIds = new Set(existingSteps.map((s) => s.id));

        // Create or update steps. They come in dependency order, so the steps a
        // step names have their server ids by the time it is written. Each new
        // id is kept at once: a save that fails half-way does not create the
        // same steps again next time.
        for (const { nodeId, step } of serializeWorkflowSteps(nodes, edges)) {
          const payload = withServerIds(step, (id) => serverIds.get(id) ?? id);
          const stepId = serverIds.get(nodeId);
          if (stepId && existingStepIds.has(stepId)) {
            await workflowsApi.updateStep(workflowId, stepId, payload);
          } else {
            const created = await workflowsApi.createStep(workflowId, payload);
            assignId(nodeId, created.id);
          }
        }

        // Remove steps that left the canvas, last: nothing is lost if a write above fails
        const keptIds = new Set(serverIds.values());
        for (const existingStep of existingSteps) {
          if (!keptIds.has(existingStep.id)) {
            await workflowsApi.deleteStep(workflowId, existingStep.id);
          }
        }

        // Reorder steps
        const updatedSteps = await workflowsApi.listSteps(workflowId);
        const stepOrder = updatedSteps
          .sort((a, b) => a.step_number - b.step_number)
          .map((s) => s.id);
        await workflowsApi.reorderSteps(workflowId, stepOrder);

        // Handle triggers - sync EventTriggerNodes with backend
        const existingTriggerIds = new Set(existingTriggers.map((t) => t.id));

        // Get all trigger nodes from canvas
        const triggerNodes = nodes.filter((n) => n.type === 'eventTriggerNode');

        // Create or update triggers
        for (const triggerNode of triggerNodes) {
          const data = triggerNode.data as EventTriggerNodeData;
          const payload = {
            name: data.name,
            event_source: data.eventSource,
            filters: data.filters,
            workflow_inputs: data.workflowInputs || undefined,
            enabled: data.enabled,
            priority: data.priority,
          };
          const triggerId = serverIds.get(triggerNode.id);

          if (triggerId && existingTriggerIds.has(triggerId)) {
            await triggersApi.update(triggerId, payload);
          } else {
            const created = await triggersApi.create({ ...payload, workflow_id: workflowId });
            assignId(triggerNode.id, created.id);
          }
        }

        // Delete removed triggers
        const keptTriggerIds = new Set(triggerNodes.map((n) => serverIds.get(n.id)));
        for (const existingTrigger of existingTriggers) {
          if (!keptTriggerIds.has(existingTrigger.id)) {
            await triggersApi.delete(existingTrigger.id);
          }
        }

        onSuccess?.('Workflow saved successfully');
        return workflowId;
      } catch (err) {
        const message = err instanceof Error ? err.message : 'Failed to save workflow';
        setError(message);
        onError?.(message);
        return null;
      } finally {
        setIsSaving(false);
      }
    },
    [onSuccess, onError]
  );

  /**
   * Validate workflow without saving
   */
  const validate = useCallback((nodes: Node[], edges: Edge[]): ValidationError[] => {
    const errors = validateWorkflow(nodes, edges);
    setValidationErrors(errors);
    return errors;
  }, []);

  return {
    workflow,
    isLoading,
    isSaving,
    error,
    validationErrors,
    loadWorkflow,
    saveWorkflow,
    validate,
  };
}
