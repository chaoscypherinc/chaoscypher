// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * useToolSchemas: Hook for fetching and caching tool schemas
 *
 * Provides parsed input/output schemas for system tools, with caching
 * to avoid repeated API calls.
 */

import { useState, useCallback } from 'react';
import type { FieldSchema, DataPort, WorkflowStepNodeData } from '../types';
import { parseToolInputSchema, parseToolOutputSchema, fieldsToDataPorts } from '../utils/schemaParser';
import { toolsApi } from '../../../services/api/tools';
import { logger } from '../../../utils/logger';

interface ToolSchemaCache {
  [toolId: string]: {
    inputSchema: FieldSchema[];
    outputSchema: FieldSchema[];
    rawInputSchema: Record<string, unknown>;
    rawOutputSchema: Record<string, unknown>;
  };
}

interface UseToolSchemasResult {
  /** Get parsed input schema for a tool */
  getInputSchema: (toolId: string) => FieldSchema[];
  /** Get parsed output schema for a tool */
  getOutputSchema: (toolId: string) => FieldSchema[];
  /** Get input ports for a tool node */
  getInputPorts: (nodeId: string, toolId: string) => DataPort[];
  /** Get output ports for a tool node */
  getOutputPorts: (nodeId: string, toolId: string) => DataPort[];
  /** Get raw JSON schema for a tool */
  getRawSchema: (toolId: string) => { input: Record<string, unknown>; output: Record<string, unknown> } | null;
  /** Loading state */
  isLoading: boolean;
  /** Error state */
  error: string | null;
  /** Refresh schemas for a specific tool */
  refreshTool: (toolId: string) => Promise<void>;
  /** Pre-load schemas for multiple tools */
  preloadTools: (toolIds: string[]) => Promise<void>;
}

/**
 * The system tool a step runs, or null when it has no system tool schema to
 * look up: a `workflow` step's toolId is a workflow id and a `user_tool` step's
 * is a user tool id, and the system tool endpoint answers 404 for both.
 */
export function systemToolIdOf(data: WorkflowStepNodeData): string | null {
  return data.toolType === 'system_tool' && data.toolId ? data.toolId : null;
}

/**
 * Hook for managing tool schema loading and caching
 */
export function useToolSchemas(): UseToolSchemasResult {
  const [cache, setCache] = useState<ToolSchemaCache>({});
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadingTools, setLoadingTools] = useState<Set<string>>(new Set());
  // Tools whose lookup failed. The getters run during render and change identity
  // when a lookup ends, so asking again after a failure would never stop.
  const [failedTools, setFailedTools] = useState<Set<string>>(new Set());

  /**
   * Fetch and cache schema for a single tool
   */
  const fetchToolSchema = useCallback(async (toolId: string): Promise<void> => {
    // Check if already loading
    if (loadingTools.has(toolId)) {
      return;
    }

    // Check if already cached
    if (cache[toolId]) {
      return;
    }

    setLoadingTools((prev) => new Set(prev).add(toolId));
    setIsLoading(true);
    setError(null);

    try {
      // Fetch the tool detail from API. The list endpoint only returns
      // summaries (no input_schema/output_schema), so the per-tool detail
      // endpoint is the only source of schemas.
      const tool = await toolsApi.getSystem(toolId);

      // Parse schemas
      const inputSchema = parseToolInputSchema(tool.input_schema);
      const outputSchema = parseToolOutputSchema(tool.output_schema);

      // Cache the result
      setCache((prev) => ({
        ...prev,
        [toolId]: {
          inputSchema,
          outputSchema,
          rawInputSchema: tool.input_schema || {},
          rawOutputSchema: tool.output_schema || {},
        },
      }));
    } catch (err) {
      logger.error(`Failed to fetch schema for tool ${toolId}:`, err);
      setFailedTools((prev) => new Set(prev).add(toolId));
      setError(err instanceof Error ? err.message : 'Failed to fetch tool schema');
    } finally {
      setLoadingTools((prev) => {
        const next = new Set(prev);
        next.delete(toolId);
        return next;
      });
      setIsLoading(false);
    }
  }, [cache, loadingTools]);

  /** Background fetch for the getters: once per tool, unless `refreshTool` asks again. */
  const requestToolSchema = useCallback(
    (toolId: string): void => {
      if (!failedTools.has(toolId)) void fetchToolSchema(toolId);
    },
    [failedTools, fetchToolSchema]
  );

  /**
   * Get input schema for a tool (triggers fetch if needed)
   */
  const getInputSchema = useCallback(
    (toolId: string): FieldSchema[] => {
      if (!cache[toolId]) {
        // Trigger fetch in background
        requestToolSchema(toolId);
        return [];
      }
      return cache[toolId].inputSchema;
    },
    [cache, requestToolSchema]
  );

  /**
   * Get output schema for a tool (triggers fetch if needed)
   */
  const getOutputSchema = useCallback(
    (toolId: string): FieldSchema[] => {
      if (!cache[toolId]) {
        // Trigger fetch in background
        requestToolSchema(toolId);
        return [];
      }
      return cache[toolId].outputSchema;
    },
    [cache, requestToolSchema]
  );

  /**
   * Get input ports for a tool node
   */
  const getInputPorts = useCallback(
    (nodeId: string, toolId: string): DataPort[] => {
      const schema = getInputSchema(toolId);
      return fieldsToDataPorts(nodeId, schema, 'input');
    },
    [getInputSchema]
  );

  /**
   * Get output ports for a tool node
   */
  const getOutputPorts = useCallback(
    (nodeId: string, toolId: string): DataPort[] => {
      const schema = getOutputSchema(toolId);
      return fieldsToDataPorts(nodeId, schema, 'output');
    },
    [getOutputSchema]
  );

  /**
   * Get raw JSON schemas
   */
  const getRawSchema = useCallback(
    (toolId: string): { input: Record<string, unknown>; output: Record<string, unknown> } | null => {
      if (!cache[toolId]) {
        requestToolSchema(toolId);
        return null;
      }
      return {
        input: cache[toolId].rawInputSchema,
        output: cache[toolId].rawOutputSchema,
      };
    },
    [cache, requestToolSchema]
  );

  /**
   * Force refresh schema for a tool
   */
  const refreshTool = useCallback(
    async (toolId: string): Promise<void> => {
      // Remove from cache first
      setCache((prev) => {
        const next = { ...prev };
        delete next[toolId];
        return next;
      });
      // Re-fetch
      await fetchToolSchema(toolId);
    },
    [fetchToolSchema]
  );

  /**
   * Pre-load schemas for multiple tools
   */
  const preloadTools = useCallback(
    async (toolIds: string[]): Promise<void> => {
      const uncached = toolIds.filter((id) => !cache[id] && !loadingTools.has(id));
      if (uncached.length === 0) return;

      setIsLoading(true);
      try {
        // Fetch each tool's detail in parallel — the list endpoint only
        // returns summaries without schemas, so per-tool detail calls are
        // required to populate the cache.
        const results = await Promise.allSettled(
          uncached.map((toolId) => toolsApi.getSystem(toolId))
        );

        // Parse and cache each successfully fetched tool
        const newCache: ToolSchemaCache = {};
        let firstFailure: unknown = null;
        results.forEach((result, index) => {
          if (result.status === 'fulfilled') {
            const tool = result.value;
            newCache[uncached[index]] = {
              inputSchema: parseToolInputSchema(tool.input_schema),
              outputSchema: parseToolOutputSchema(tool.output_schema),
              rawInputSchema: tool.input_schema || {},
              rawOutputSchema: tool.output_schema || {},
            };
          } else if (firstFailure === null) {
            firstFailure = result.reason;
          }
        });

        setCache((prev) => ({ ...prev, ...newCache }));

        if (firstFailure !== null) {
          logger.error('Failed to preload tool schemas:', firstFailure);
          setError(
            firstFailure instanceof Error
              ? firstFailure.message
              : 'Failed to preload tool schemas'
          );
        }
      } catch (err) {
        logger.error('Failed to preload tool schemas:', err);
        setError(err instanceof Error ? err.message : 'Failed to preload tool schemas');
      } finally {
        setIsLoading(false);
      }
    },
    [cache, loadingTools]
  );

  return {
    getInputSchema,
    getOutputSchema,
    getInputPorts,
    getOutputPorts,
    getRawSchema,
    isLoading,
    error,
    refreshTool,
    preloadTools,
  };
}
