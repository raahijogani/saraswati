import { useState, useRef, useEffect, useId } from 'react';
import {
  probeBackendConnection,
  type BackendProbeResult,
} from '../api/connection';

export interface BackendConnectionFormProps {
  readonly initialOrigin: string;
  readonly probe?: typeof probeBackendConnection;
}

const IDLE_MESSAGE = 'Check whether the backend responds.';
const PENDING_MESSAGE = 'Checking backend connection…';
const LIVE_MESSAGE = 'Backend responded.';
const CONFIGURATION_MESSAGE = 'Enter a valid backend origin.';
const UNREACHABLE_MESSAGE = 'Backend did not respond.';
const UNEXPECTED_MESSAGE = 'Unexpected backend response.';
const CANCELED_MESSAGE = 'Connection check canceled.';

function resolveMessage(result: BackendProbeResult): string {
  if (result.state === 'live') {
    return LIVE_MESSAGE;
  }
  switch (result.code) {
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

export function BackendConnectionForm({
  initialOrigin,
  probe = probeBackendConnection,
}: BackendConnectionFormProps): JSX.Element {
  const originInputId = useId();
  const [draft, setDraft] = useState(initialOrigin);
  const [isPending, setIsPending] = useState(false);
  const [statusMessage, setStatusMessage] = useState(IDLE_MESSAGE);

  const activeRequestIdRef = useRef<number | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const requestIdCounterRef = useRef<number>(0);

  useEffect(() => {
    return () => {
      activeRequestIdRef.current = null;
      const controller = controllerRef.current;
      controllerRef.current = null;
      controller?.abort();
    };
  }, []);

  const handleDraftChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setDraft(e.target.value);

    if (activeRequestIdRef.current !== null) {
      activeRequestIdRef.current = null;
      const controller = controllerRef.current;
      controllerRef.current = null;
      controller?.abort();
    }

    setIsPending(false);
    setStatusMessage(IDLE_MESSAGE);
  };

  const handleCancel = () => {
    if (activeRequestIdRef.current !== null) {
      activeRequestIdRef.current = null;
      const controller = controllerRef.current;
      controllerRef.current = null;
      controller?.abort();
      setIsPending(false);
      setStatusMessage(CANCELED_MESSAGE);
    }
  };

  const handleSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();

    if (activeRequestIdRef.current !== null) {
      return;
    }

    const controller = new AbortController();
    controllerRef.current = controller;
    const requestId = ++requestIdCounterRef.current;
    activeRequestIdRef.current = requestId;

    setIsPending(true);
    setStatusMessage(PENDING_MESSAGE);

    const currentId = requestId;

    try {
      const result = await probe(draft, { signal: controller.signal });
      if (activeRequestIdRef.current !== currentId) {
        return;
      }
      const message = resolveMessage(result);
      if (activeRequestIdRef.current !== currentId) {
        return;
      }

      activeRequestIdRef.current = null;
      controllerRef.current = null;
      setIsPending(false);
      setStatusMessage(message);
    } catch {
      if (activeRequestIdRef.current !== currentId) {
        return;
      }

      activeRequestIdRef.current = null;
      controllerRef.current = null;
      setIsPending(false);
      setStatusMessage(UNEXPECTED_MESSAGE);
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
          disabled={isPending}
          className="flex items-center gap-1.5 rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent disabled:opacity-40 disabled:cursor-not-allowed font-serif"
        >
          Check connection
        </button>
        {isPending && (
          <button
            type="button"
            onClick={handleCancel}
            className="flex items-center gap-1.5 rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent font-serif"
          >
            Cancel
          </button>
        )}
      </div>

      <div
        role="status"
        aria-live="polite"
        className="text-xs text-foreground/70 font-serif"
      >
        {statusMessage}
      </div>
    </form>
  );
}
