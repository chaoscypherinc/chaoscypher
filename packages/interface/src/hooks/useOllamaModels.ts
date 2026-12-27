// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * useOllamaModels: Hook for fetching and managing Ollama models.
 *
 * Provides model listing, pull progress tracking, and removal
 * across configured Ollama instances.
 */

import { useState, useEffect, useCallback, useRef, useMemo } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { settingsApi } from '../services/api/settings';
import type { OllamaModelsListResponse, OllamaModelShowResponse } from '../types/settings';
import { getApiErrorMessage, isAbortError } from '../utils/errors';
import { logger } from '../utils/logger';

interface PullProgress {
  model: string;
  instanceId: string;
  status: string;
  completed: number;
  total: number;
}

interface UseOllamaModelsResult {
  /** Models grouped by instance */
  modelsData: OllamaModelsListResponse | null;
  /** Whether models are being loaded */
  loading: boolean;
  /** Set of all installed model names (across all instances) */
  installedModels: Set<string>;
  /** Why the installed models are not (all) known, or null */
  error: string | null;
  /** Whether a model is certainly not installed: false while that is not known */
  isMissing: (model: string) => boolean;
  /** Active pull progress by model name */
  pullProgress: Record<string, PullProgress>;
  /** Refresh the models list */
  refresh: () => Promise<void>;
  /** Pull a model */
  pullModel: (model: string, instanceId?: string) => Promise<void>;
  /** Remove a model */
  removeModel: (model: string, instanceId?: string) => Promise<boolean>;
  /** Get model details */
  showModel: (model: string, instanceId?: string) => Promise<OllamaModelShowResponse>;
}

/** Under `['settings']`, so saving the settings reads the list again, from the saved hosts. */
const OLLAMA_MODELS_QUERY_KEY = ['settings', 'ollama-models'] as const;

/** Why the list is missing or short: the read failed, or an instance did not answer. */
function listError(data: OllamaModelsListResponse | null, error: unknown): string | null {
  if (error) return `Could not load the installed Ollama models: ${getApiErrorMessage(error)}`;
  const silent = (data?.instances ?? []).filter((i) => !i.healthy).map((i) => i.base_url);
  return silent.length > 0
    ? `Could not read the installed models from Ollama at ${silent.join(', ')}.`
    : null;
}

export function useOllamaModels(enabled: boolean = true): UseOllamaModelsResult {
  const queryClient = useQueryClient();
  const list = useQuery({
    queryKey: OLLAMA_MODELS_QUERY_KEY,
    queryFn: () => settingsApi.listOllamaModels(),
    enabled,
    // Models are also pulled and removed outside the app.
    staleTime: 0,
  });
  const modelsData = list.data ?? null;
  const error = listError(modelsData, list.error);
  const [pullProgress, setPullProgress] = useState<Record<string, PullProgress>>({});
  const pullAbortController = useRef<AbortController | null>(null);
  const progressClearTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (progressClearTimer.current) clearTimeout(progressClearTimer.current);
    };
  }, []);

  const refresh = useCallback(async () => {
    if (enabled) await queryClient.invalidateQueries({ queryKey: OLLAMA_MODELS_QUERY_KEY });
  }, [enabled, queryClient]);

  // Build installed models set
  const installedModels = useMemo(() => {
    const set = new Set<string>();
    if (modelsData) {
      for (const instance of modelsData.instances) {
        for (const model of instance.models) {
          set.add(model.name);
        }
      }
    }
    return set;
  }, [modelsData]);

  // Known only once every configured Ollama has answered.
  const known = !!modelsData?.instances.length && !error;
  const isMissing = (model: string) => known && !!model.trim() && !installedModels.has(model);

  const pullModel = useCallback(async (model: string, instanceId?: string) => {
    // Abort any in-flight pull before starting a new one
    pullAbortController.current?.abort();
    const controller = new AbortController();
    pullAbortController.current = controller;

    try {
      const response = await settingsApi.pullOllamaModel(model, instanceId, controller.signal);

      if (!response.ok || !response.body) {
        throw new Error(`Pull failed: ${response.statusText}`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();

      try {
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;

          const text = decoder.decode(value, { stream: true });
          for (const line of text.split('\n')) {
            if (line.startsWith('data: ')) {
              try {
                const data = JSON.parse(line.slice(6));
                const instId = data.instance_id || instanceId || 'default';

                if (data.status === 'error') {
                  logger.error('Pull error:', data.error);
                  setPullProgress(prev => {
                    const next = { ...prev };
                    delete next[model];
                    return next;
                  });
                } else {
                  setPullProgress(prev => ({
                    ...prev,
                    [model]: {
                      model,
                      instanceId: instId,
                      status: data.status || '',
                      completed: data.completed || 0,
                      total: data.total || 0,
                    },
                  }));

                  if (data.status === 'success') {
                    // Clear progress after brief delay, then refresh
                    if (progressClearTimer.current) clearTimeout(progressClearTimer.current);
                    progressClearTimer.current = setTimeout(() => {
                      setPullProgress(prev => {
                        const next = { ...prev };
                        delete next[model];
                        return next;
                      });
                    }, 1000);
                    await refresh();
                  }
                }
              } catch {
                // Skip malformed SSE lines
              }
            }
          }
        }
      } finally {
        reader.releaseLock();
      }
    } catch (error) {
      if (isAbortError(error)) return;
      logger.error('Pull failed:', error);
      setPullProgress(prev => {
        const next = { ...prev };
        delete next[model];
        return next;
      });
    }
  }, [refresh]);

  const removeModel = useCallback(async (model: string, instanceId?: string): Promise<boolean> => {
    try {
      const result = await settingsApi.removeOllamaModel(model, instanceId);
      if (result.success) {
        await refresh();
      }
      return result.success;
    } catch (error) {
      logger.error('Remove failed:', error);
      return false;
    }
  }, [refresh]);

  const showModel = useCallback(async (
    model: string, instanceId?: string
  ): Promise<OllamaModelShowResponse> => {
    return settingsApi.showOllamaModel(model, instanceId);
  }, []);

  // Abort in-flight pull on unmount
  useEffect(() => {
    return () => {
      pullAbortController.current?.abort();
    };
  }, []);

  return {
    modelsData,
    loading: list.isFetching,
    error,
    installedModels,
    isMissing,
    pullProgress,
    refresh,
    pullModel,
    removeModel,
    showModel,
  };
}
