import { useState, useRef, useId, useMemo, useLayoutEffect } from 'react';
import {
  probeBackendConnection,
  type BackendProbeResult,
} from '../api/connection';
import { normalizeBackendOrigin } from '../api/transport';

export interface BackendConnectionFormProps {
  readonly initialOrigin: string;
  readonly probe?: typeof probeBackendConnection;
  /** Synchronous handoff of a checked canonical origin; does not save a profile. */
  readonly onUseOrigin?: (origin: string) => void;
}

const IDLE_MESSAGE = 'Check whether the backend responds.';
const PENDING_MESSAGE = 'Checking backend connection…';
const LIVE_MESSAGE = 'Backend responded.';
const CONFIGURATION_MESSAGE = 'Enter a valid backend origin.';
const UNREACHABLE_MESSAGE = 'Backend did not respond.';
const UNEXPECTED_MESSAGE = 'Unexpected backend response.';
const CANCELED_MESSAGE = 'Connection check canceled.';
const USE_FAILED_MESSAGE = 'Could not use this backend.';

function failureMessage(code: Extract<BackendProbeResult, { state: 'failed' }>['code']): string {
  switch (code) {
    case 'configuration':
      return CONFIGURATION_MESSAGE;
    case 'unreachable':
      return UNREACHABLE_MESSAGE;
    case 'aborted':
      return CANCELED_MESSAGE;
    case 'unexpected_response':
    default:
      return UNEXPECTED_MESSAGE;
  }
}

interface FormSnapshot {
  readonly token: symbol;
  readonly isPending: boolean;
  readonly statusMessage: string;
  readonly candidateOrigin: string | null;
}

interface ActiveScope {
  readonly token: symbol;
  controller: AbortController | null;
  latestSnapshot: FormSnapshot;
}

export function BackendConnectionForm({
  initialOrigin,
  probe = probeBackendConnection,
  onUseOrigin,
}: BackendConnectionFormProps): JSX.Element {
  const originInputId = useId();
  const [draft, setDraft] = useState(initialOrigin);

  const scopeToken = useMemo(() => Symbol(), [probe]);

  const [snapshot, setSnapshot] = useState<FormSnapshot>(() => ({
    token: scopeToken,
    isPending: false,
    statusMessage: IDLE_MESSAGE,
    candidateOrigin: null,
  }));

  const activeScopeRef = useRef<ActiveScope | null>(null);
  const hasCallbackRef = useRef(Boolean(onUseOrigin));

  useLayoutEffect(() => {
    hasCallbackRef.current = Boolean(onUseOrigin);
  }, [onUseOrigin]);

  // Render-time scope masking
  const isCurrentScope = snapshot.token === scopeToken;
  const displayedSnapshot: FormSnapshot = isCurrentScope
    ? snapshot
    : {
        token: scopeToken,
        isPending: false,
        statusMessage: IDLE_MESSAGE,
        candidateOrigin: null,
      };

  useLayoutEffect(() => {
    const scope: ActiveScope = {
      token: scopeToken,
      controller: null,
      latestSnapshot: {
        token: scopeToken,
        isPending: false,
        statusMessage: IDLE_MESSAGE,
        candidateOrigin: null,
      },
    };
    activeScopeRef.current = scope;

    return () => {
      if (activeScopeRef.current === scope) {
        activeScopeRef.current = null;
      }
      const controller = scope.controller;
      scope.controller = null;
      controller?.abort();
    };
  }, [scopeToken]);

  const publishSnapshot = (
    scope: ActiveScope,
    statusMessage: string,
    isPending = false,
    candidateOrigin: string | null = null,
  ): FormSnapshot => {
    const next: FormSnapshot = { token: scope.token, isPending, statusMessage, candidateOrigin };
    scope.latestSnapshot = next;
    setSnapshot(next);
    return next;
  };

  const handleDraftChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const scope = activeScopeRef.current;
    if (!scope || scope.token !== scopeToken) return;
    setDraft(e.target.value);
    const controller = scope.controller;
    scope.controller = null;
    publishSnapshot(scope, IDLE_MESSAGE);
    controller?.abort();
  };

  const handleCancel = () => {
    const scope = activeScopeRef.current;
    if (scope && scope.token === scopeToken && scope.controller) {
      const controller = scope.controller;
      scope.controller = null;
      publishSnapshot(scope, CANCELED_MESSAGE);
      controller.abort();
    }
  };

  const handleSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();

    const scope = activeScopeRef.current;
    if (!scope || scope.token !== scopeToken || scope.controller !== null) {
      return;
    }

    const controller = new AbortController();
    scope.controller = controller;

    publishSnapshot(scope, PENDING_MESSAGE, true);

    const probedDraft = draft;
    const isCurrent = () => activeScopeRef.current === scope && scope.controller === controller;
    let message = UNEXPECTED_MESSAGE;
    let candidate: string | null = null;

    try {
      const result = await probe(probedDraft, { signal: controller.signal });
      if (!isCurrent()) {
        return;
      }

      const state = result?.state;
      if (state === 'live') {
        if (!hasCallbackRef.current) {
          message = LIVE_MESSAGE;
        } else {
          const normalized = normalizeBackendOrigin(probedDraft);
          if (normalized === result.origin) {
            candidate = normalized;
            message = LIVE_MESSAGE;
          }
        }
      } else if (state === 'failed') {
        message = failureMessage(result.code);
      }
    } catch {
      // A malformed result or throwing probe uses the same neutral failure.
    }

    if (!isCurrent()) return;
    scope.controller = null;
    publishSnapshot(scope, message, false, candidate);
  };

  const handleUseOrigin = () => {
    const { candidateOrigin, statusMessage } = displayedSnapshot;
    const scope = activeScopeRef.current;
    if (!scope || scope.latestSnapshot !== displayedSnapshot || candidateOrigin === null || !onUseOrigin) {
      return;
    }

    const consumed = publishSnapshot(scope, statusMessage);
    try {
      onUseOrigin(candidateOrigin);
    } catch {
      if (activeScopeRef.current === scope && scope.latestSnapshot === consumed) {
        publishSnapshot(scope, USE_FAILED_MESSAGE);
      }
    }
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-3 font-serif text-foreground">
      <div>
        <label
          htmlFor={originInputId}
          className="block text-xs uppercase tracking-wider text-accent font-bold mb-1"
        >
          Backend origin
        </label>
        <input
          id={originInputId}
          type="text"
          autoComplete="off"
          spellCheck={false}
          value={draft}
          onChange={handleDraftChange}
          className="w-full bg-background border border-foreground/30 rounded px-3 py-2 text-xs text-foreground placeholder-foreground/40 focus:outline-none focus:border-accent focus:ring-1 focus:ring-accent font-serif"
        />
      </div>

      <div className="flex items-center gap-2">
        <button
          type="submit"
          disabled={displayedSnapshot.isPending}
          className="flex items-center gap-1.5 rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent disabled:opacity-40 disabled:cursor-not-allowed font-serif"
        >
          Check connection
        </button>
        {displayedSnapshot.isPending && (
          <button
            type="button"
            onClick={handleCancel}
            className="flex items-center gap-1.5 rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent font-serif"
          >
            Cancel
          </button>
        )}
        {displayedSnapshot.candidateOrigin !== null && onUseOrigin !== undefined && !displayedSnapshot.isPending && (
          <button
            type="button"
            onClick={handleUseOrigin}
            className="flex items-center gap-1.5 rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent font-serif"
          >
            Use this backend
          </button>
        )}
      </div>

      <div
        role="status"
        aria-live="polite"
        className="text-xs text-foreground/70 font-serif"
      >
        {displayedSnapshot.statusMessage}
      </div>
    </form>
  );
}
