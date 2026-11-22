import { useCallback, useLayoutEffect, useRef, useState } from 'react';
import { createAuthApi, type AuthApi, type AuthSession } from '../api/auth';
import { createSignedInBackend, type SignedInBackend } from '../api/signedInBackend';
import type { SignOutResult } from '../api/signOutBackend';
import { ApiTransportError, normalizeBackendOrigin } from '../api/transport';
import { createBackendTransport } from '../api/backendTransport';

interface BackendBinding {
  readonly origin: string;
  readonly api: Pick<AuthApi, 'login'>;
}

interface SessionSnapshot {
  readonly backend: BackendBinding | null;
  readonly signedInBackend: SignedInBackend | null;
  readonly signOutResult: SignOutResult | null;
}

export interface BackendSessionState extends SessionSnapshot {
  readonly onUseOrigin: (origin: string) => void;
  readonly acceptSession: (origin: string, session: AuthSession) => void;
  readonly onSignedOut: (backend: SignedInBackend, result: SignOutResult) => void;
}

const UNBOUND: SessionSnapshot = { backend: null, signedInBackend: null, signOutResult: null };

/** Own one checked binding and its in-memory session; never persist credentials. */
export function useBackendSession(): BackendSessionState {
  const [state, setState] = useState(UNBOUND);
  const active = useRef<SessionSnapshot | null>(null);

  useLayoutEffect(() => {
    active.current = UNBOUND;
    return () => {
      const current = active.current;
      active.current = null;
      current?.signedInBackend?.clearAccess();
    };
  }, []);

  // Publish before React commits so callbacks in the same batch see the handoff.
  const publish = useCallback((next: SessionSnapshot) => {
    active.current = next;
    setState(next);
  }, []);

  const onUseOrigin = useCallback((origin: string): void => {
    const current = active.current;
    if (current === null || current.signedInBackend !== null) return;

    const canonicalOrigin = normalizeBackendOrigin(origin);
    if (current.backend?.origin === canonicalOrigin) return;

    const { login } = createAuthApi(createBackendTransport({ baseUrl: canonicalOrigin }));
    const backend = Object.freeze({ origin: canonicalOrigin, api: Object.freeze({ login }) });
    publish({ backend, signedInBackend: null, signOutResult: null });
  }, [publish]);

  const acceptSession = useCallback((origin: string, session: AuthSession): void => {
    // Every real transition replaces the snapshot, even on the same origin.
    const { backend, signedInBackend } = state;
    if (active.current !== state || backend?.origin !== origin || signedInBackend !== null) return;

    const handle = createSignedInBackend(backend.origin, session);
    if (Date.now() >= handle.expiresAtMs) {
      handle.clearAccess();
      throw new ApiTransportError('unauthorized');
    }
    publish({ backend, signedInBackend: handle, signOutResult: null });
  }, [state, publish]);

  const onSignedOut = useCallback((backend: SignedInBackend, result: SignOutResult): void => {
    const current = active.current;
    if (!current || current.signedInBackend !== backend) return;
    // The sign-out operation already cleared the exact handle before reporting.
    publish({ backend: current.backend, signedInBackend: null, signOutResult: result });
  }, [publish]);

  return { ...state, onUseOrigin, acceptSession, onSignedOut };
}
