import { useCallback, useEffect, useRef, useState } from 'react';
import { apiGet, errorMessage } from '../api';

export interface ApiState<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  reload: () => void;
}

interface Result<T> {
  path: string | null;
  data: T | null;
  error: string | null;
}

/**
 * GET a JSON resource, aborting stale requests when the path changes.
 *
 * State is only written from async callbacks; whether a request is still in flight is derived
 * from the last settled path, so a new path never shows the previous path's payload.
 */
export function useApi<T>(path: string | null): ApiState<T> {
  const [result, setResult] = useState<Result<T>>({ path: null, data: null, error: null });
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    if (path === null) return;
    const controller = new AbortController();
    apiGet<T>(path, controller.signal)
      .then((payload) => {
        if (!controller.signal.aborted) {
          setResult({ path, data: payload, error: null });
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setResult((prev) => ({
          path,
          data: prev.path === path ? prev.data : null,
          error: errorMessage(err),
        }));
      });
    return () => controller.abort();
  }, [path, nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);

  const isCurrent = path !== null && result.path === path;
  return {
    data: isCurrent ? result.data : null,
    loading: path !== null && !isCurrent,
    error: isCurrent ? result.error : null,
    reload,
  };
}

/** Re-run a callback on an interval while the tab is visible. */
export function usePolling(callback: () => void, intervalMs: number): void {
  const saved = useRef(callback);
  useEffect(() => {
    saved.current = callback;
  }, [callback]);
  useEffect(() => {
    const id = window.setInterval(() => {
      if (!document.hidden) saved.current();
    }, intervalMs);
    return () => window.clearInterval(id);
  }, [intervalMs]);
}
