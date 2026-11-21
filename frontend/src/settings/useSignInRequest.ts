import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { AuthApi, AuthLoginInput, AuthSession } from '../api/auth';

export type SignInRequestStatus = 'unavailable' | 'idle' | 'pending' | 'failed';

export interface UseSignInRequestResult {
  readonly status: SignInRequestStatus;
  readonly submit: (input: AuthLoginInput) => void;
}

interface ScopeRecord {
  readonly token: symbol;
  readonly api: Pick<AuthApi, 'login'> | null;
  readonly acceptSession: (session: AuthSession) => void;
  controller: AbortController | null;
}

interface RequestSnapshot {
  readonly token: symbol;
  readonly status: 'idle' | 'pending' | 'failed';
}

/**
 * Scoped sign-in request hook with lifecycle-isolated abort and in-flight guards.
 */
export function useSignInRequest(
  api: Pick<AuthApi, 'login'> | null,
  acceptSession: (session: AuthSession) => void,
): UseSignInRequestResult {
  const token = useMemo(() => Symbol(), [api, acceptSession]);
  const [snapshot, setSnapshot] = useState<RequestSnapshot | null>(null);
  const activeScopeRef = useRef<ScopeRecord | null>(null);

  useLayoutEffect(() => {
    const scope: ScopeRecord = {
      token,
      api,
      acceptSession,
      controller: null,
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
  }, [token, api, acceptSession]);

  const submit = useCallback(
    (input: AuthLoginInput) => {
      const scope = activeScopeRef.current;
      if (!scope?.api || scope.token !== token || scope.controller !== null) {
        return;
      }

      const controller = new AbortController();
      scope.controller = controller;
      setSnapshot({ token, status: 'pending' });

      const isCurrent = () => activeScopeRef.current === scope && scope.controller === controller;
      const settle = (status: 'idle' | 'failed') => {
        if (!isCurrent()) return;
        scope.controller = null;
        setSnapshot({ token, status });
      };

      let result: Promise<AuthSession>;
      try {
        result = scope.api.login(input, controller.signal);
      } catch (error) {
        result = Promise.reject(error);
      }

      void Promise.resolve(result).then(
        (session) => {
          if (!isCurrent()) return;
          // Hold this scope's guard throughout the synchronous handoff.
          try {
            scope.acceptSession(session);
          } catch {
            settle('failed');
            return;
          }
          settle('idle');
        },
        () => settle('failed'),
      );
    },
    [token],
  );

  const status: SignInRequestStatus =
    api === null
      ? 'unavailable'
      : snapshot !== null && snapshot.token === token
        ? snapshot.status
        : 'idle';

  return {
    status,
    submit,
  };
}
