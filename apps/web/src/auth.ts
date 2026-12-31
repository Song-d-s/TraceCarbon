import { useSyncExternalStore } from 'react';

/**
 * Optional API bearer token for the bundled UI.
 *
 * The token is kept in memory and mirrored to sessionStorage (this tab only) so a reload keeps
 * working without writing the secret to disk. It is never placed in URLs, logs or error text.
 */
const STORAGE_KEY = 'tracecarbon.api_token';

export const AUTH_TOKEN_MIN_LENGTH = 16;

function readInitial(): string {
  try {
    if (typeof sessionStorage === 'undefined') return '';
    return sessionStorage.getItem(STORAGE_KEY) ?? '';
  } catch {
    return '';
  }
}

let token = readInitial();
const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) listener();
}

export function getAuthToken(): string {
  return token;
}

export function setAuthToken(next: string): void {
  const value = next.trim();
  if (value === token) return;
  token = value;
  try {
    if (typeof sessionStorage !== 'undefined') {
      if (value) sessionStorage.setItem(STORAGE_KEY, value);
      else sessionStorage.removeItem(STORAGE_KEY);
    }
  } catch {
    // Storage can be unavailable (private mode, disabled storage); the in-memory token still
    // works for the lifetime of this page.
  }
  emit();
}

export function subscribeAuth(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useAuthToken(): string {
  return useSyncExternalStore(subscribeAuth, getAuthToken, getAuthToken);
}
