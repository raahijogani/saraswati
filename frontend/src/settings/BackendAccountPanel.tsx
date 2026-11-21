import { useCallback, useId } from 'react';
import type { AuthApi, AuthSession } from '../api/auth';
import type { probeBackendConnection } from '../api/connection';
import { BackendConnectionForm } from './BackendConnectionForm';
import { SignInPanel } from './SignInPanel';

/**
 * The parent supplies a canonical origin and its matching login adapter. Replace
 * the adapter on account changes; only an explicit parent binding changes where
 * sign-in goes. Checking or adopting a draft never changes the binding here.
 */
export interface BackendAccountPanelProps {
  readonly initialOrigin: string;
  readonly probe?: typeof probeBackendConnection;
  readonly backend: {
    readonly origin: string;
    readonly api: Pick<AuthApi, 'login'>;
  } | null;
  readonly onUseOrigin: (origin: string) => void;
  readonly acceptSession: (origin: string, session: AuthSession) => void;
}

/**
 * Composes backend selection and scoped sign-in without owning clients or sessions.
 */
export function BackendAccountPanel({
  initialOrigin,
  probe,
  backend,
  onUseOrigin,
  acceptSession,
}: BackendAccountPanelProps): JSX.Element {
  const sectionHeadingId = useId();
  const boundOrigin = backend?.origin ?? null;

  const handleAcceptSession = useCallback(
    (session: AuthSession) => {
      if (boundOrigin !== null) {
        acceptSession(boundOrigin, session);
      }
    },
    [boundOrigin, acceptSession],
  );

  return (
    <section
      aria-labelledby={sectionHeadingId}
      className="flex flex-col gap-4 p-4 bg-background text-foreground font-serif"
    >
      <h2
        id={sectionHeadingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        Backend &amp; Account
      </h2>

      {boundOrigin !== null && (
        <dl>
          <dt className="text-xs uppercase tracking-wider text-accent font-bold mb-1">
            Active backend
          </dt>
          <dd className="text-xs text-foreground/80 break-all">{boundOrigin}</dd>
        </dl>
      )}

      <BackendConnectionForm
        initialOrigin={initialOrigin}
        probe={probe}
        onUseOrigin={onUseOrigin}
      />

      <SignInPanel
        key={boundOrigin ?? 'unbound'}
        api={backend?.api ?? null}
        acceptSession={handleAcceptSession}
      />
    </section>
  );
}
