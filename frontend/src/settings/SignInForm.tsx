import { useState, useRef, useId } from 'react';
import type { AuthLoginInput } from '../api/auth';

/**
 * Props for {@link SignInForm}.
 */
export interface SignInFormProps {
  /**
   * Callback invoked upon valid submission with verbatim credentials.
   *
   * The callback must handle its own asynchronous errors and must not log or insecurely
   * store plaintext credentials.
   */
  readonly onSubmit: (input: AuthLoginInput) => void;

  /**
   * Whether a sign-in operation is currently pending.
   * When true, disables form controls and prevents submission.
   */
  readonly pending?: boolean;
}

const STATUS_REQUEST_FAILED = 'Sign-in request could not be started.';

/**
 * Standalone keyboard-accessible sign-in input form.
 *
 * Provides native labelled username and password fields with native submit handling.
 * Controlled username is retained across submissions. Password input is kept strictly
 * uncontrolled via ref and never retained in React state.
 *
 * Callers providing `onSubmit` are responsible for handling their own asynchronous errors,
 * security policy, and ensuring credentials are not logged or insecurely stored.
 *
 * Encoding, TLS, browser autofill, and password manager policies are not implemented or claimed.
 * Use test placeholders ONLY.
 */
export function SignInForm({
  onSubmit,
  pending = false,
}: SignInFormProps): JSX.Element {
  const usernameId = useId();
  const passwordId = useId();

  const [username, setUsername] = useState('');
  const [status, setStatus] = useState('');
  const passwordInputRef = useRef<HTMLInputElement>(null);

  const handleUsernameChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setUsername(e.target.value);
    if (status) {
      setStatus('');
    }
  };

  const handlePasswordInput = () => {
    if (status) {
      setStatus('');
    }
  };

  const handleSubmit = (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();

    if (pending) {
      return;
    }

    const rawUsername = username;
    const rawPassword = passwordInputRef.current ? passwordInputRef.current.value : '';

    if (rawUsername.length === 0 || rawPassword.length === 0) {
      return;
    }

    // Clear password input synchronously BEFORE callback
    if (passwordInputRef.current) {
      passwordInputRef.current.value = '';
    }

    // Clear status upon valid submit
    if (status) {
      setStatus('');
    }

    // Copy exact two nonempty values (no trim/case/auth validation)
    // Pass an object with only username/password, once per submit
    const input: AuthLoginInput = {
      username: rawUsername,
      password: rawPassword,
    };

    try {
      onSubmit(input);
    } catch {
      if (passwordInputRef.current) {
        passwordInputRef.current.value = '';
      }
      setStatus(STATUS_REQUEST_FAILED);
    }
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-3 font-serif text-foreground">
      <div>
        <label
          htmlFor={usernameId}
          className="block text-xs uppercase tracking-wider text-accent font-bold mb-1"
        >
          Username
        </label>
        <input
          id={usernameId}
          name="username"
          type="text"
          value={username}
          onChange={handleUsernameChange}
          autoComplete="username"
          autoCapitalize="none"
          spellCheck={false}
          required
          disabled={pending}
          className="w-full bg-background border border-foreground/30 rounded px-3 py-2 text-xs text-foreground placeholder-foreground/40 focus:outline-none focus:border-accent focus:ring-1 focus:ring-accent font-serif disabled:opacity-40 disabled:cursor-not-allowed"
        />
      </div>

      <div>
        <label
          htmlFor={passwordId}
          className="block text-xs uppercase tracking-wider text-accent font-bold mb-1"
        >
          Password
        </label>
        <input
          id={passwordId}
          name="password"
          ref={passwordInputRef}
          type="password"
          onChange={handlePasswordInput}
          onInput={handlePasswordInput}
          autoComplete="current-password"
          spellCheck={false}
          required
          disabled={pending}
          className="w-full bg-background border border-foreground/30 rounded px-3 py-2 text-xs text-foreground placeholder-foreground/40 focus:outline-none focus:border-accent focus:ring-1 focus:ring-accent font-serif disabled:opacity-40 disabled:cursor-not-allowed"
        />
      </div>

      <div className="flex items-center gap-2">
        <button
          type="submit"
          disabled={pending}
          className="flex items-center gap-1.5 rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent disabled:opacity-40 disabled:cursor-not-allowed font-serif"
        >
          Sign in
        </button>
      </div>

      <div
        role="status"
        aria-live="polite"
        className="text-xs text-foreground/70 font-serif"
      >
        {status}
      </div>
    </form>
  );
}
