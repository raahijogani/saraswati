import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { SignedInBackend } from '../api/signedInBackend';
import { signOutBackend, type SignOutResult } from '../api/signOutBackend';

export type SignOutRequestStatus =
  | 'unavailable'
  | 'idle'
  | 'pending'
  | 'confirmed'
  | 'unconfirmed'
  | 'failed';

export interface UseSignOutRequestResult {
  readonly status: SignOutRequestStatus;
  readonly submit: () => void;
}

interface ScopeRecord {
  readonly token: symbol;
  readonly backend: SignedInBackend;
  controller: AbortController | null;
  isTerminal: boolean;
}

interface RequestSnapshot {
  readonly token: symbol;
  readonly status: 'pending' | 'confirmed' | 'unconfirmed' | 'failed';
}

/**
 * Attempt sign-out once per active handle generation; ignore obsolete outcomes.
 */
export function useSignOutRequest(
  backend: SignedInBackend | null,
  onSignedOut: (backend: SignedInBackend, result: SignOutResult) => void,
): UseSignOutRequestResult {
  const token = useMemo(() => Symbol(), [backend]);
  const [snapshot, setSnapshot] = useState<RequestSnapshot | null>(null);
  const activeScopeRef = useRef<ScopeRecord | null>(null);
  const onSignedOutRef = useRef(onSignedOut);

  useLayoutEffect(() => {
    onSignedOutRef.current = onSignedOut;
  }, [onSignedOut]);

  useLayoutEffect(() => {
    if (backend === null) {
      activeScopeRef.current = null;
      return;
    }

    const scope: ScopeRecord = {
      token,
      backend,
      controller: null,
      isTerminal: false,
    };
    activeScopeRef.current = scope;

    return () => {
      if (activeScopeRef.current === scope) {
        activeScopeRef.current = null;
      }
      const pending = scope.controller;
      scope.controller = null;
      pending?.abort();
    };
  }, [token, backend]);

  const submit = useCallback(() => {
    const scope = activeScopeRef.current;
    if (
      !scope ||
      scope.token !== token ||
      scope.isTerminal ||
      scope.controller !== null
    ) {
      return;
    }

    const controller = new AbortController();
    scope.controller = controller;
    setSnapshot({ token, status: 'pending' });

    const settle = (status: RequestSnapshot['status']): boolean => {
      if (activeScopeRef.current !== scope || scope.controller !== controller) return false;
      scope.controller = null;
      scope.isTerminal = true;
      setSnapshot({ token, status });
      return true;
    };

    let resultPromise: Promise<SignOutResult>;
    try {
      resultPromise = signOutBackend(scope.backend, controller.signal);
    } catch (error) {
      resultPromise = Promise.reject(error);
    }

    void Promise.resolve(resultPromise).then(
      (result) => {
        if (!settle(result)) return;
        try {
          onSignedOutRef.current(scope.backend, result);
        } catch {
          if (activeScopeRef.current === scope) setSnapshot({ token, status: 'failed' });
        }
      },
      () => { settle('failed'); },
    );
  }, [token]);

  const status: SignOutRequestStatus =
    backend === null
      ? 'unavailable'
      : snapshot !== null && snapshot.token === token
        ? snapshot.status
        : 'idle';

  return {
    status,
    submit,
  };
}
