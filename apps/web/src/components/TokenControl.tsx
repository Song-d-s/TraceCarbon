import { useId, useState, type FormEvent } from 'react';
import { AUTH_TOKEN_MIN_LENGTH, setAuthToken, useAuthToken } from '../auth';
import { Icon } from './ui';

/**
 * Inline bearer-token control for the sidebar. The saved token is never rendered or logged;
 * saving or forgetting it causes mounted `useApi` hooks to refetch with the new identity.
 */
export function TokenControl({ authRequired }: { authRequired: boolean }) {
  const token = useAuthToken();
  const [draft, setDraft] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const inputId = useId();
  const hintId = `${inputId}-hint`;
  const errorId = `${inputId}-error`;

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = draft.trim();
    if (next.length < AUTH_TOKEN_MIN_LENGTH) {
      setError(`Enter the API token (at least ${AUTH_TOKEN_MIN_LENGTH} characters).`);
      setSaved(false);
      return;
    }
    setAuthToken(next);
    setDraft('');
    setError(null);
    setSaved(true);
  }

  return (
    <div className="token-control">
      <div className="token-head">
        <span className="token-title">
          <Icon name="lock" size={12} /> API token
        </span>
        <span className="token-state">{token ? 'stored · this tab' : 'not set'}</span>
      </div>
      <form className="token-form" onSubmit={onSubmit} noValidate>
        <label className="sr-only" htmlFor={inputId}>
          API token
        </label>
        <input
          id={inputId}
          className="input is-mono token-input"
          type="password"
          name="api-token"
          placeholder="Bearer token"
          autoComplete="off"
          spellCheck={false}
          value={draft}
          onChange={(event) => {
            setDraft(event.target.value);
            setSaved(false);
          }}
          aria-describedby={error ? `${hintId} ${errorId}` : hintId}
          aria-invalid={error ? true : undefined}
        />
        <button type="submit" className="btn is-small">
          Save
        </button>
        {token && (
          <button
            type="button"
            className="btn is-small is-ghost"
            onClick={() => {
              setAuthToken('');
              setDraft('');
              setError(null);
              setSaved(false);
            }}
          >
            Forget
          </button>
        )}
      </form>
      <p id={hintId} className="token-hint">
        {token
          ? 'Sent as Authorization: Bearer on API requests from this tab.'
          : 'Needed only when the server was started with TRACECARBON_API_TOKEN.'}
      </p>
      {authRequired && !token && (
        <p className="token-error" role="status">
          This API requires a token. Paste it above and save.
        </p>
      )}
      {error && (
        <p id={errorId} className="token-error" role="alert">
          {error}
        </p>
      )}
      {saved && (
        <p className="token-ok" role="status">
          Token saved for this tab.
        </p>
      )}
    </div>
  );
}
