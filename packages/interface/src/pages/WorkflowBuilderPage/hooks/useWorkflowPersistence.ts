// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Workflow Persistence Hook
 *
 * Manages loading, saving, and settings updates for workflows. Handles
 * both new workflow creation and existing workflow editing, including
 * navigation, dirty tracking, success/error feedback, and the unsaved-
 * changes confirmation flow.
 *
 * Server state is owned by TanStack Query: the workflow metadata load is a
 * `useWorkflow(workflowId)` query (gated by `enabled` so a brand-new, unsaved
 * workflow with no id never fetches), and the settings create/update is a
 * mutation that invalidates the workflow detail + list on success. The
 * ReactFlow canvas hydration (deserializing the loaded workflow's
 * nodes/edges) and the canvas->API save still flow through
 * `useWorkflowSerialization`, which remains local/unchanged.
 */

import { useState, useCallback, useEffect, useRef } from 'react';
import { useParams, useNavigate } from 'react-router';
import { useReactFlow, type Node, type Edge } from '@xyflow/react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { workflowsApi } from '../../../services/api/workflows';
import { TRIGGERS_QUERY_KEY } from '../../../services/api/useTriggers';
import { useWorkflow } from '../../../services/api/useWorkflows';
import { useWorkflowSerialization } from './useWorkflowSerialization';
import { useStepTemplates } from './useStepTemplates';
import { logger } from '../../../utils/logger';
import type {
  WorkflowStepNodeData,
  UnifiedEntryNodeData,
  WorkflowMetadata,
  StepTemplate,
} from '../types';

// Module-local query keys mirroring `useWorkflows.ts` so mutation
// invalidations land on the same caches the load query reads from.
const WORKFLOWS_QUERY_KEY = ['workflows'] as const;

function workflowQueryKey(workflowId: string) {
  return ['workflows', workflowId] as const;
}

// ---------------------------------------------------------------------------
// Return type
// ---------------------------------------------------------------------------

interface UseWorkflowPersistenceReturn {
  /** Loaded/created workflow metadata, or null for new unsaved workflows. */
  workflow: WorkflowMetadata | null;
  /** Whether the canvas has unsaved changes. */
  isDirty: boolean;
  /** Mark the canvas as having unsaved changes. */
  markDirty: () => void;

  // Loading / saving / feedback
  isLoading: boolean;
  /** Why the workflow to edit could not be loaded, or null. */
  loadError: unknown;
  retryLoad: () => void;
  isSaving: boolean;
  error: string | null;
  setError: (error: string | null) => void;
  successMessage: string | null;
  setSuccessMessage: (message: string | null) => void;

  // Modal toggles
  isTestModalOpen: boolean;
  setIsTestModalOpen: (open: boolean) => void;
  isSettingsModalOpen: boolean;
  setIsSettingsModalOpen: (open: boolean) => void;
  isTemplatesPanelOpen: boolean;
  setIsTemplatesPanelOpen: (open: boolean) => void;

  // Unsaved-changes confirmation
  confirmLeaveOpen: boolean;
  setConfirmLeaveOpen: (open: boolean) => void;
  handleConfirmLeave: () => void;

  // Actions
  handleBack: () => void;
  /** Save the canvas; `canvasNodes` when it has edits this render does not show yet. */
  handleSave: (canvasNodes?: Node[]) => Promise<void>;
  handleTestExecution: () => void;
  handleAutoLayout: () => void;
  handleSettingsSave: (
    settings: Partial<WorkflowMetadata>,
    canvasNodes?: Node[],
  ) => Promise<void>;
  handleApplyTemplate: (template: StepTemplate, pushUndo: () => void) => void;
  handleSaveAsTemplate: (name: string, nodeData: WorkflowStepNodeData) => void;

  /** Call in an effect to initialise a new workflow entry node. */
  initEntryNode: () => void;
}

// ---------------------------------------------------------------------------
// Hook
// ---------------------------------------------------------------------------

/**
 * Hook encapsulating workflow lifecycle operations.
 *
 * @param nodes - Current node array from `useNodesState`
 * @param edges - Current edge array from `useEdgesState`
 * @param setNodes - Setter from `useNodesState`
 * @param setEdges - Setter from `useEdgesState`
 */
export function useWorkflowPersistence(
  nodes: Node[],
  edges: Edge[],
  setNodes: React.Dispatch<React.SetStateAction<Node[]>>,
  setEdges: React.Dispatch<React.SetStateAction<Edge[]>>,
): UseWorkflowPersistenceReturn {
  const navigate = useNavigate();
  const { workflowId } = useParams<{ workflowId?: string }>();
  const { fitView } = useReactFlow();
  const queryClient = useQueryClient();

  // -- Workflow metadata ----------------------------------------------------
  // The committed metadata for the workflow being edited. Hydrated from the
  // load query for existing workflows; set directly by the create/update
  // mutation for new or freshly-saved ones.
  const [workflow, setWorkflow] = useState<WorkflowMetadata | null>(null);
  const [isDirty, setIsDirty] = useState(false);
  // Counts the edits, so that a save can tell whether one was made while it ran.
  const editCount = useRef(0);

  // The workflow whose steps are on the canvas. One created on this page is
  // there already: reading it back would replace every node by one with another
  // id, under the open properties panel and the edits made during the save.
  const [canvasWorkflowId, setCanvasWorkflowId] = useState<string | null>(null);
  const [failedWorkflowId, setFailedWorkflowId] = useState<string | null>(null);

  // -- Modal state ----------------------------------------------------------
  const [isTestModalOpen, setIsTestModalOpen] = useState(false);
  const [isSettingsModalOpen, setIsSettingsModalOpen] = useState(false);
  const [isTemplatesPanelOpen, setIsTemplatesPanelOpen] = useState(false);

  // -- Feedback -------------------------------------------------------------
  const [error, setError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  // -- Unsaved-changes confirmation -----------------------------------------
  const [confirmLeaveOpen, setConfirmLeaveOpen] = useState(false);

  // -- Serialization (kept local: ReactFlow <-> API mapping) ---------------
  const { saveWorkflow: serializeSaveWorkflow, loadWorkflow } = useWorkflowSerialization({
    // Surface validation/API failures from the serialization save — without
    // this, saveWorkflow returns null silently and the user sees nothing.
    onError: setError,
  });

  const { saveTemplate } = useStepTemplates();

  // -- Dirty helpers --------------------------------------------------------
  const markDirty = useCallback(() => {
    editCount.current += 1;
    setIsDirty(true);
  }, []);
  /** The canvas as it was at `savedCount` is saved. Edits made since are not. */
  const markSaved = useCallback((savedCount: number) => {
    if (editCount.current === savedCount) setIsDirty(false);
  }, []);

  // =========================================================================
  // Load query (server state) — metadata for the workflow being edited.
  // Gated on `workflowId` so a new/unsaved workflow never fetches.
  // =========================================================================
  const {
    data: loadedWorkflow,
    isError: isWorkflowError,
    error: workflowError,
    refetch: refetchWorkflow,
  } = useWorkflow(workflowId ?? null);

  // The canvas hydration is still owned by the serialization hook (it fetches
  // steps + triggers and deserializes them into nodes/edges). A failure is
  // reported through its `onError`, and it answers null.
  useEffect(() => {
    if (!workflowId || workflowId === canvasWorkflowId || workflowId === failedWorkflowId) return;

    let cancelled = false;
    void loadWorkflow(workflowId).then((result) => {
      if (cancelled) return;
      if (!result) {
        setFailedWorkflowId(workflowId);
        return;
      }
      setNodes(result.nodes);
      setEdges(result.edges);
      setCanvasWorkflowId(workflowId);
    });

    return () => {
      cancelled = true;
    };
  }, [workflowId, canvasWorkflowId, failedWorkflowId, loadWorkflow, setNodes, setEdges]);

  // Sync the loaded metadata from the query into local workflow state.
  useEffect(() => {
    if (loadedWorkflow) {
      setWorkflow(loadedWorkflow as WorkflowMetadata);
    }
  }, [loadedWorkflow]);

  // An existing workflow can be edited once both its metadata and its canvas are
  // here: before that, a save would write an empty canvas over it.
  const isLoaded =
    !workflowId || (workflow?.id === workflowId && canvasWorkflowId === workflowId);
  const hasLoadFailed =
    !isLoaded && (failedWorkflowId === workflowId || (isWorkflowError && !loadedWorkflow));
  const isLoading = !isLoaded && !hasLoadFailed;
  const loadError = hasLoadFailed ? (error ?? workflowError ?? 'Failed to load workflow') : null;

  const retryLoad = useCallback(() => {
    setError(null);
    setFailedWorkflowId(null);
    if (isWorkflowError) void refetchWorkflow();
  }, [isWorkflowError, refetchWorkflow]);

  // Initialise new workflow with UnifiedEntryNode
  const initEntryNode = useCallback(() => {
    if (!workflowId && nodes.length === 0 && !isLoading) {
      const entryNode: Node<UnifiedEntryNodeData> = {
        id: 'entry',
        type: 'unifiedEntryNode',
        position: { x: 400, y: 50 },
        data: {
          label: 'Start',
          workflowInputs: [],
          outputPorts: [],
        },
      };
      setNodes([entryNode]);
    }
  }, [workflowId, nodes.length, isLoading, setNodes]);

  useEffect(() => {
    initEntryNode();
  }, [initEntryNode]);

  // =========================================================================
  // Settings create/update mutation (server state)
  // =========================================================================
  const settingsMutation = useMutation<
    WorkflowMetadata,
    Error,
    Partial<WorkflowMetadata>
  >({
    mutationFn: async (settings) => {
      if (workflow) {
        const updated = await workflowsApi.update(workflow.id, settings);
        return updated as WorkflowMetadata;
      }
      const created = await workflowsApi.create(
        settings as Parameters<typeof workflowsApi.create>[0],
      );
      return created as WorkflowMetadata;
    },
    onSuccess: (saved) => {
      void queryClient.invalidateQueries({ queryKey: workflowQueryKey(saved.id) });
      void queryClient.invalidateQueries({ queryKey: WORKFLOWS_QUERY_KEY });
    },
  });

  // Saving covers both the canvas->API serialization save and a settings
  // create/update mutation in flight.
  const [isSerializing, setIsSerializing] = useState(false);
  const isSaving = isSerializing || settingsMutation.isPending;

  /** Write a canvas to a workflow that exists; false when it was refused (`error` says why). */
  const writeCanvas = useCallback(
    async (target: WorkflowMetadata, canvasNodes: Node[]): Promise<boolean> => {
      setIsSerializing(true);
      try {
        const written = await serializeSaveWorkflow(target.id, canvasNodes, edges, {
          name: target.name,
          description: target.description,
          category: target.category,
          tags: target.tags,
        });
        return written !== null;
      } finally {
        setIsSerializing(false);
        // Also after a failure, which may have written a part. The triggers are
        // on the Triggers page and in the notice about switched-off ones.
        void queryClient.invalidateQueries({ queryKey: WORKFLOWS_QUERY_KEY });
        void queryClient.invalidateQueries({ queryKey: TRIGGERS_QUERY_KEY });
      }
    },
    [edges, serializeSaveWorkflow, queryClient],
  );

  // =========================================================================
  // Persistence actions
  // =========================================================================

  const handleBack = useCallback(() => {
    if (isDirty) {
      setConfirmLeaveOpen(true);
    } else {
      navigate('/automations');
    }
  }, [navigate, isDirty]);

  const handleConfirmLeave = useCallback(() => {
    setConfirmLeaveOpen(false);
    navigate('/automations');
  }, [navigate]);

  const handleSave = useCallback(async (canvasNodes: Node[] = nodes) => {
    // The Save button is off then; Ctrl+S would create the same steps twice.
    if (isSaving) return;
    if (!workflow) {
      setIsSettingsModalOpen(true);
      return;
    }
    const savedCount = editCount.current;
    try {
      if (await writeCanvas(workflow, canvasNodes)) {
        setSuccessMessage('Workflow saved successfully');
        markSaved(savedCount);
        // Still on the "new" page when the save right after creating it failed.
        if (!workflowId) navigate(`/automations/builder/${workflow.id}`, { replace: true });
      }
    } catch (err) {
      logger.error('Failed to save workflow:', err);
      setError('Failed to save workflow');
    }
  }, [isSaving, workflow, workflowId, navigate, nodes, writeCanvas, markSaved]);

  const handleTestExecution = useCallback(() => {
    if (!workflow) {
      setError('Please save the workflow before testing');
      return;
    }
    setIsTestModalOpen(true);
  }, [workflow]);

  const handleAutoLayout = useCallback(() => {
    fitView({ padding: 0.2, duration: 400 });
  }, [fitView]);

  const handleSettingsSave = useCallback(
    async (settings: Partial<WorkflowMetadata>, canvasNodes: Node[] = nodes) => {
      const savedCount = editCount.current;
      try {
        const saved = await settingsMutation.mutateAsync(settings);
        if (workflow) {
          setWorkflow(saved);
          setSuccessMessage('Workflow settings updated');
        } else {
          setWorkflow(saved);
          setCanvasWorkflowId(saved.id);
          // If the canvas cannot be saved, stay here with it.
          if (
            canvasNodes.some((n) => n.type === 'stepNode' || n.type === 'eventTriggerNode') &&
            !(await writeCanvas(saved, canvasNodes))
          ) {
            return;
          }
          markSaved(savedCount);
          navigate(`/automations/builder/${saved.id}`, { replace: true });
          setSuccessMessage('Workflow created');
        }
      } catch (err) {
        logger.error('Failed to save workflow settings:', err);
        setError('Failed to save workflow settings');
      }
    },
    [workflow, navigate, settingsMutation, nodes, writeCanvas, markSaved],
  );

  // =========================================================================
  // Templates
  // =========================================================================

  const handleApplyTemplate = useCallback(
    (template: StepTemplate, pushUndo: () => void) => {
      pushUndo();
      const newNode: Node<WorkflowStepNodeData> = {
        id: `step-${Date.now()}`,
        type: 'stepNode',
        position: { x: 200, y: 100 + nodes.length * 150 },
        data: {
          name: template.name,
          description: template.description || '',
          toolType: template.toolType,
          toolId: template.toolId,
          toolName: template.name,
          toolCategory: template.category,
          configuration: template.configuration,
          continueOnError: false,
        },
      };
      setNodes((nds) => [...nds, newNode]);
      markDirty();
      setIsTemplatesPanelOpen(false);
      setSuccessMessage('Template applied');
    },
    [nodes, setNodes, markDirty],
  );

  const handleSaveAsTemplate = useCallback(
    (name: string, nodeData: WorkflowStepNodeData) => {
      saveTemplate(name, nodeData);
      setSuccessMessage('Step saved as template');
    },
    [saveTemplate],
  );

  return {
    workflow,
    isDirty,
    markDirty,

    isLoading,
    loadError,
    retryLoad,
    isSaving,
    error,
    setError,
    successMessage,
    setSuccessMessage,

    isTestModalOpen,
    setIsTestModalOpen,
    isSettingsModalOpen,
    setIsSettingsModalOpen,
    isTemplatesPanelOpen,
    setIsTemplatesPanelOpen,

    confirmLeaveOpen,
    setConfirmLeaveOpen,
    handleConfirmLeave,

    handleBack,
    handleSave,
    handleTestExecution,
    handleAutoLayout,
    handleSettingsSave,
    handleApplyTemplate,
    handleSaveAsTemplate,

    initEntryNode,
  };
}
