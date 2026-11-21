import { useId, useState } from 'react';
import type { AuthApi, AuthSession } from '../api/auth';
import { SignInForm } from './SignInForm';
import { useSignInRequest, type SignInRequestStatus } from './useSignInRequest';

export interface SignInPanelProps {
  readonly api: Pick<AuthApi, 'login'> | null;
  readonly acceptSession: (session: AuthSession) => void;
}

const STATUS_MESSAGES: Record<SignInRequestStatus, string> = {
  unavailable: 'Connect to a backend to sign in.',
  pending: 'Signing in…',
  failed: 'Could not sign in. Try again.',
  idle: '',
};

/**
 * Independently usable, accessible settings panel for user authentication.
 *
 * Uses `useSignInRequest` as the single source for request status and submission.
 * Resets native field content immediately whenever the API or acceptance callback
 * scope changes (including A→B→A transitions).
 */
export function SignInPanel({ api, acceptSession }: SignInPanelProps): JSX.Element {
  const headingId = useId();
  const { status, submit } = useSignInRequest(api, acceptSession);

  const [scope, setScope] = useState({ api, acceptSession, generation: 0 });
  if (scope.api !== api || scope.acceptSession !== acceptSession) {
    // React rerenders before committing, so the new scope never sees the old form.
    setScope({ api, acceptSession, generation: scope.generation + 1 });
  }

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-3 p-4 bg-background text-foreground font-serif"
    >
      <h2
        id={headingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        Sign in
      </h2>

      <div
        role="status"
        aria-labelledby={headingId}
        className="text-xs text-foreground/70"
      >
        {STATUS_MESSAGES[status]}
      </div>

      {api !== null && (
        <SignInForm
          key={scope.generation}
          onSubmit={submit}
          pending={status === 'pending'}
        />
      )}
    </section>
  );
}
