import { useCallback, useId } from 'react';
import type { AuthApi, AuthSession } from '../api/auth';
import type { probeBackendConnection } from '../api/connection';
import type { SignedInBackend } from '../api/signedInBackend';
import type { SignOutResult } from '../api/signOutBackend';
import { BackendConnectionForm } from './BackendConnectionForm';
import { SignInPanel } from './SignInPanel';
import { useSignOutRequest, type SignOutRequestStatus } from './useSignOutRequest';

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
  readonly signedInBackend: SignedInBackend | null;
  readonly onUseOrigin: (origin: string) => void;
  readonly acceptSession: (origin: string, session: AuthSession) => void;
  readonly onSignedOut: (backend: SignedInBackend, result: SignOutResult) => void;
}

const SIGN_OUT_STATUS_MESSAGES: Record<SignOutRequestStatus, string> = {
  idle: '',
  unavailable: '',
  pending: 'Signing out…',
  confirmed: 'Signed out.',
  unconfirmed: 'Signed out locally. Server sign-out could not be confirmed.',
  failed: 'Sign-out could not be completed.',
};

/**
 * Composes backend selection, scoped sign-in, and signed-in handle operations
 * without owning clients or session lifecycle.
 */
export function BackendAccountPanel({
  initialOrigin,
  probe,
  backend,
  signedInBackend,
  onUseOrigin,
  acceptSession,
  onSignedOut,
}: BackendAccountPanelProps): JSX.Element {
  const sectionHeadingId = useId();
  const signedInAsLabelId = useId();
  const boundOrigin = backend?.origin ?? null;

  const matchingSignedInBackend =
    backend !== null && signedInBackend?.origin === backend.origin
      ? signedInBackend
      : null;

  const { status, submit } = useSignOutRequest(matchingSignedInBackend, onSignedOut);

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
        <dl className="flex flex-col gap-3">
          <div>
            <dt className="text-xs uppercase tracking-wider text-accent font-bold mb-1">
              Active backend
            </dt>
            <dd className="text-xs text-foreground/80 break-all">{boundOrigin}</dd>
          </div>
          {matchingSignedInBackend !== null && (
            <div>
              <dt
                id={signedInAsLabelId}
                className="text-xs uppercase tracking-wider text-accent font-bold mb-1"
              >
                Signed in as
              </dt>
              <dd
                aria-labelledby={signedInAsLabelId}
                className="text-xs text-foreground/80 break-all"
              >
                {matchingSignedInBackend.principal.username}
              </dd>
            </div>
          )}
        </dl>
      )}

      {matchingSignedInBackend !== null ? (
        <>
          <div
            role="status"
            aria-live="polite"
            aria-labelledby={sectionHeadingId}
            className="text-xs text-foreground/70"
          >
            {SIGN_OUT_STATUS_MESSAGES[status]}
          </div>

          <button
            type="button"
            onClick={() => { if (status === 'idle') submit(); }}
            aria-disabled={status !== 'idle'}
            className="self-start rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent aria-disabled:opacity-40 aria-disabled:cursor-not-allowed font-serif"
          >
            Sign out
          </button>
        </>
      ) : (
        <>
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
        </>
      )}
    </section>
  );
}
