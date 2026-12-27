// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { useState, useCallback, useEffect, useRef } from 'react';
import { lexiconApi } from '../services/api/lexicon';
import type {
  LexiconAuthStatus,
  LexiconDeviceCodeResponse,
} from '../types/lexicon';
import { isApiError } from '../services/api/client';
import { getApiErrorMessage } from '../utils/errors';
import { logger } from '../utils/logger';

/** A hub that fails this often in a row while we wait for the sign-in is given up on. */
const MAX_POLL_FAILURES = 3;

interface UseLexiconAuthReturn {
  authStatus: LexiconAuthStatus | null;
  loading: boolean;
  deviceCode: LexiconDeviceCodeResponse | null;
  polling: boolean;
  error: string | null;
  startDeviceAuth: () => Promise<void>;
  logout: () => Promise<void>;
  cancelAuth: () => void;
  refreshStatus: () => Promise<void>;
}

export function useLexiconAuth(): UseLexiconAuthReturn {
  const [authStatus, setAuthStatus] = useState<LexiconAuthStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [deviceCode, setDeviceCode] = useState<LexiconDeviceCodeResponse | null>(null);
  const [polling, setPolling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pollingRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pollingActiveRef = useRef(false);

  const refreshStatus = useCallback(async () => {
    try {
      setLoading(true);
      const status = await lexiconApi.getAuthStatus();
      setAuthStatus(status);
      // Why a stored sign-in is not sent to the hub, if it is not.
      setError(status.note ?? null);
    } catch (err) {
      setError('Failed to check authentication status');
      logger.error('Auth status error:', err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refreshStatus();
    return () => {
      if (pollingRef.current) {
        clearTimeout(pollingRef.current);
      }
    };
  }, [refreshStatus]);

  const startDeviceAuth = useCallback(async () => {
    // Cancel any in-flight polling before starting a new chain
    pollingActiveRef.current = false;
    if (pollingRef.current) {
      clearTimeout(pollingRef.current);
      pollingRef.current = null;
    }

    try {
      setError(null);
      const response = await lexiconApi.requestDeviceCode();
      setDeviceCode(response);
      setPolling(true);
      pollingActiveRef.current = true;

      // Start polling automatically
      const pollInterval = response.interval * 1000;
      let failures = 0;
      const stop = () => {
        pollingActiveRef.current = false;
        setPolling(false);
        setDeviceCode(null);
      };
      const pollUntilSuccess = async () => {
        try {
          const pollResponse = await lexiconApi.pollDeviceToken({
            device_code: response.device_code,
          });

          if (pollResponse.success) {
            stop();
            await refreshStatus();
            // A token from an environment variable of the server stays in use.
            if (pollResponse.note) setError(pollResponse.note);
            return;
          }
          failures = 0;

          // Continue polling (use ref to avoid stale closure)
          if (pollingActiveRef.current) {
            pollingRef.current = setTimeout(pollUntilSuccess, pollInterval);
          }
        } catch (err: unknown) {
          if (!pollingActiveRef.current) return;
          // "Not yet" is no error. A refusal (4xx) will not change, other failures may.
          const status = isApiError(err) ? err.status ?? 0 : 0;
          const refused = status >= 400 && status < 500 && status !== 429;
          failures += status === 429 ? 0 : 1;
          if (refused || failures >= MAX_POLL_FAILURES) {
            stop();
            setError(
              status === 408
                ? 'Authorization expired. Please try again.'
                : getApiErrorMessage(err),
            );
            return;
          }
          // Continue polling (use ref to avoid stale closure)
          if (pollingActiveRef.current) {
            pollingRef.current = setTimeout(pollUntilSuccess, pollInterval);
          }
        }
      };

      pollingRef.current = setTimeout(pollUntilSuccess, pollInterval);
    } catch (err) {
      setError(isApiError(err) ? getApiErrorMessage(err) : 'Failed to start authentication');
      logger.error('Device auth error:', err);
    }
  }, [refreshStatus]);

  const logout = useCallback(async () => {
    try {
      setLoading(true);
      const answer = await lexiconApi.logout();
      await refreshStatus();
      // An environment variable of the server can still set a token.
      if (!answer.success) setError(answer.message);
    } catch (err) {
      setError('Failed to logout');
      logger.error('Logout error:', err);
    } finally {
      setLoading(false);
    }
  }, [refreshStatus]);

  const cancelAuth = useCallback(() => {
    pollingActiveRef.current = false;
    if (pollingRef.current) {
      clearTimeout(pollingRef.current);
    }
    setPolling(false);
    setDeviceCode(null);
    setError(null);
  }, []);

  return {
    authStatus,
    loading,
    deviceCode,
    polling,
    error,
    startDeviceAuth,
    logout,
    cancelAuth,
    refreshStatus,
  };
}
