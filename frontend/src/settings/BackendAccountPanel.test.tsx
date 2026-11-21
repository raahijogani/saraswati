import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { AuthApi, AuthSession } from '../api/auth';
import type { probeBackendConnection } from '../api/connection';
import { createSignedInBackend, type SignedInBackend } from '../api/signedInBackend';
import type { SignOutResult } from '../api/signOutBackend';
import { BackendAccountPanel } from './BackendAccountPanel';

const A = 'http://127.0.0.1:8000';
const B = 'https://learning.example.test';
const username = 'test-learner';
const password = 'fake-test-password';
const session: AuthSession = {
  access_token: 'fake-access-token-for-the-account-panel-test-only',
  expires_at: '2030-01-01T00:00:00Z',
  token_type: 'bearer',
  user: { user_id: '11111111-2222-3333-4444-555555555555', username },
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((yes) => { resolve = yes; });
  return { promise, resolve };
}

const usernameInput = () => screen.getByLabelText('Username');
const passwordInput = () => screen.getByLabelText('Password');
const signIn = () => screen.getByRole('button', { name: 'Sign in' });
const signOut = () => screen.getByRole('button', { name: 'Sign out' });
const statusLiveRegion = () => screen.getByRole('status', { name: 'Backend & Account' });
const checkConnection = () => screen.getByRole('button', { name: 'Check connection' });
const useBackend = () => screen.getByRole('button', { name: 'Use this backend' });
const active = (origin: string) => screen.getByText(origin, { selector: 'dd' });

function fillCredentials() {
  fireEvent.change(usernameInput(), { target: { value: username } });
  fireEvent.change(passwordInput(), { target: { value: password } });
}

function settings(resultOrigin = A) {
  return {
    initialOrigin: A,
    probe: vi.fn<typeof probeBackendConnection>().mockResolvedValue({ state: 'live', origin: resultOrigin }),
    onUseOrigin: vi.fn<(origin: string) => void>(),
    acceptSession: vi.fn<(origin: string, session: AuthSession) => void>(),
    signedInBackend: null,
    onSignedOut: vi.fn<(backend: SignedInBackend, result: SignOutResult) => void>(),
  };
}

describe('BackendAccountPanel', () => {
  it('requires explicit adoption of a checked canonical origin and an actual parent binding', async () => {
    const props = settings();
    const { rerender } = render(<BackendAccountPanel {...props} initialOrigin={`${A}/`} backend={null} />);
    expect(screen.getByRole('region', { name: 'Backend & Account' })).toBeVisible();
    expect(screen.queryByText('Active backend')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
    await act(async () => { fireEvent.click(checkConnection()); });
    expect(props.probe.mock.calls).toEqual([[`${A}/`, { signal: expect.any(AbortSignal) }]]);
    expect(props.onUseOrigin).not.toHaveBeenCalled();
    fireEvent.click(useBackend());
    expect(props.onUseOrigin.mock.calls).toEqual([[A]]);
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();

    const login = vi.fn<AuthApi['login']>();
    rerender(<BackendAccountPanel {...props} backend={{ origin: A, api: { login } }} />);
    expect(active(A)).toBeVisible();
    expect(passwordInput()).toBeVisible();
    expect(login).not.toHaveBeenCalled();
  });

  it('keeps an edited and checked draft separate from the bound login and passes its session unchanged', async () => {
    const props = settings(B);
    const pending = deferred<AuthSession>();
    const login = vi.fn<AuthApi['login']>().mockReturnValue(pending.promise);
    const { container } = render(<BackendAccountPanel {...props} backend={{ origin: A, api: { login } }} />);
    fireEvent.change(screen.getByLabelText('Backend origin'), { target: { value: B } });
    await act(async () => { fireEvent.click(checkConnection()); });
    expect(useBackend()).toBeEnabled();
    expect(props.onUseOrigin).not.toHaveBeenCalled();
    expect(active(A)).toBeVisible();
    expect(screen.queryByText(B, { selector: 'dd' })).not.toBeInTheDocument();

    fillCredentials();
    fireEvent.click(signIn());
    expect(login.mock.calls).toEqual([[{ username, password }, expect.any(AbortSignal)]]);
    expect(passwordInput()).toHaveValue('');
    await act(async () => { pending.resolve(session); });
    expect(props.acceptSession.mock.calls).toEqual([[A, session]]);
    expect(props.acceptSession.mock.calls[0][1]).toBe(session);
    expect(container).not.toHaveTextContent(password);
    expect(container).not.toHaveTextContent(session.access_token);
  });

  it.each([B, null])('aborts retired login when binding changes to %s, even if exactly A returns', async (next) => {
    const props = settings();
    const stale = deferred<AuthSession>();
    const fresh = { ...session, user: { ...session.user, username: 'fresh-learner' } };
    const login = vi.fn<AuthApi['login']>().mockReturnValueOnce(stale.promise).mockResolvedValueOnce(fresh);
    const api = { login };
    const backend = { origin: A, api };
    const { rerender } = render(<BackendAccountPanel {...props} backend={backend} />);
    const originInput = screen.getByLabelText('Backend origin');
    fillCredentials();
    fireEvent.click(signIn());
    const signal = login.mock.calls[0][1];
    expect(signal?.aborted).toBe(false);
    rerender(<BackendAccountPanel {...props} backend={next === null ? null : { origin: next, api }} />);
    expect(signal?.aborted).toBe(true);
    expect(screen.getByLabelText('Backend origin')).toBe(originInput);
    if (next === null) expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
    else expect(active(next)).toBeVisible();

    rerender(<BackendAccountPanel {...props} backend={backend} />);
    expect(usernameInput()).toHaveValue('');
    await act(async () => { stale.resolve(session); });
    expect(props.acceptSession).not.toHaveBeenCalled();
    fillCredentials();
    await act(async () => { fireEvent.click(signIn()); });
    expect(props.acceptSession.mock.calls).toEqual([[A, fresh]]);
  });

  it('preserves fields and pending sign-in across binding wrappers with the same origin and adapter', async () => {
    const props = settings();
    const pending = deferred<AuthSession>();
    const login = vi.fn<AuthApi['login']>().mockReturnValue(pending.promise);
    const api = { login };
    const view = () => <BackendAccountPanel {...props} backend={{ origin: A, api }} />;
    const { rerender } = render(view());
    fillCredentials();
    rerender(view());
    expect(usernameInput()).toHaveValue(username);
    expect(passwordInput()).toHaveValue(password);
    fireEvent.click(signIn());
    rerender(view());
    expect(signIn()).toBeDisabled();
    expect(login.mock.calls[0][1]?.aborted).toBe(false);
    await act(async () => { pending.resolve(session); });
    expect(props.acceptSession.mock.calls).toEqual([[A, session]]);
  });

  it('activates native sign-out once, preserves focus, and exposes sign-in after detachment', async () => {
    const pendingFetch = deferred<Response>();
    const fakeFetch = vi.fn<typeof fetch>().mockReturnValue(pendingFetch.promise);
    const signedIn = createSignedInBackend(A, session, { fetch: fakeFetch });
    const props = settings();
    const backend = { origin: A, api: { login: vi.fn<AuthApi['login']>() } };

    const { rerender } = render(
      <BackendAccountPanel
        {...props}
        backend={backend}
        signedInBackend={signedIn}
      />,
    );

    expect(active(A)).toBeVisible();
    expect(screen.getByLabelText('Signed in as')).toHaveTextContent(username);
    expect(screen.getByText('Signed in as')).toBeVisible();
    expect(screen.queryByLabelText('Backend origin')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sign in' })).not.toBeInTheDocument();

    const btn = signOut();
    expect(btn).toHaveAttribute('aria-disabled', 'false');
    const liveRegion = statusLiveRegion();
    expect(liveRegion).toBeEmptyDOMElement();
    expect(btn).toHaveAttribute('type', 'button');
    expect(fakeFetch).not.toHaveBeenCalled();
    btn.focus();
    await act(async () => { fireEvent.click(btn); });

    // Pending state: aria-disabled, status announcement, focus stability, single in-flight request
    expect(btn).toHaveAttribute('aria-disabled', 'true');
    expect(document.activeElement).toBe(btn);
    expect(statusLiveRegion()).toBe(liveRegion);
    expect(liveRegion).toHaveTextContent('Signing out…');
    expect(fakeFetch).toHaveBeenCalledTimes(1);
    const [url, init] = fakeFetch.mock.calls[0];
    expect(url).toBe(`${A}/api/v1/auth/logout`);
    expect(init?.method).toBe('POST');
    expect(new Headers(init?.headers).get('authorization')).toBe(`Bearer ${session.access_token}`);
    expect(props.onSignedOut).not.toHaveBeenCalled();

    // Redundant activations while pending are guarded
    await act(async () => {
      fireEvent.click(btn);
    });
    expect(fakeFetch).toHaveBeenCalledTimes(1);

    // Server confirms logout
    await act(async () => {
      pendingFetch.resolve(new Response(null, { status: 204 }));
    });

    expect(statusLiveRegion()).toHaveTextContent('Signed out.');
    expect(props.onSignedOut.mock.calls).toEqual([[signedIn, 'confirmed']]);
    expect(btn).toHaveAttribute('aria-disabled', 'true');
    expect(document.activeElement).toBe(btn);

    // Parent detaches the handle
    rerender(
      <BackendAccountPanel
        {...props}
        backend={backend}
        signedInBackend={null}
      />,
    );

    expect(active(A)).toBeVisible();
    expect(screen.getByLabelText('Backend origin')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Sign out' })).not.toBeInTheDocument();
    expect(screen.queryByText('Signed in as')).not.toBeInTheDocument();
  });

  it('handles click sign-out and reports truthful unconfirmed message when server sign-out fails', async () => {
    const fakeFetch = vi.fn<typeof fetch>().mockRejectedValue(new Error('Network unreachable'));
    const signedIn = createSignedInBackend(A, session, { fetch: fakeFetch });
    const props = settings();
    const backend = { origin: A, api: { login: vi.fn<AuthApi['login']>() } };

    render(
      <BackendAccountPanel
        {...props}
        backend={backend}
        signedInBackend={signedIn}
      />,
    );

    const btn = signOut();
    btn.focus();
    await act(async () => {
      fireEvent.click(btn);
    });

    expect(statusLiveRegion()).toHaveTextContent(
      'Signed out locally. Server sign-out could not be confirmed.',
    );
    expect(props.onSignedOut.mock.calls).toEqual([[signedIn, 'unconfirmed']]);
    expect(btn).toHaveAttribute('aria-disabled', 'true');
    expect(document.activeElement).toBe(btn);
  });

  it('shows neutral error message on unexpected callback failure without exposing raw error', async () => {
    const fakeFetch = vi.fn<typeof fetch>().mockResolvedValue(new Response(null, { status: 204 }));
    const signedIn = createSignedInBackend(A, session, { fetch: fakeFetch });
    const props = settings();
    props.onSignedOut.mockImplementation(() => {
      throw new Error('UNEXPECTED_PARENT_FAILURE');
    });
    const backend = { origin: A, api: { login: vi.fn<AuthApi['login']>() } };

    render(
      <BackendAccountPanel
        {...props}
        backend={backend}
        signedInBackend={signedIn}
      />,
    );

    await act(async () => {
      fireEvent.click(signOut());
    });

    expect(statusLiveRegion()).toHaveTextContent('Sign-out could not be completed.');
    expect(screen.queryByText(/UNEXPECTED_PARENT_FAILURE/)).not.toBeInTheDocument();
    expect(signOut()).toHaveAttribute('aria-disabled', 'true');
  });

  it('never displays stale account identity or invokes logout when signed-in origin does not match backend binding', () => {
    const fakeFetch = vi.fn<typeof fetch>();
    const stalePrincipal = 'stale-user';
    const staleSession: AuthSession = {
      ...session,
      user: { ...session.user, username: stalePrincipal },
    };
    const clearAccess = vi.fn();
    const staleSignedIn: SignedInBackend = {
      ...createSignedInBackend(B, staleSession, { fetch: fakeFetch }),
      clearAccess,
    };
    const props = settings();
    const backend = { origin: A, api: { login: vi.fn<AuthApi['login']>() } };

    const { rerender } = render(
      <BackendAccountPanel
        {...props}
        backend={backend}
        signedInBackend={staleSignedIn}
      />,
    );

    // Mismatched origin (B vs A) exposes previous settings/sign-in branch
    expect(active(A)).toBeVisible();
    expect(screen.getByLabelText('Backend origin')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeVisible();
    expect(screen.queryByText('Signed in as')).not.toBeInTheDocument();
    expect(screen.queryByText(stalePrincipal)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sign out' })).not.toBeInTheDocument();

    // With backend null
    rerender(
      <BackendAccountPanel
        {...props}
        backend={null}
        signedInBackend={staleSignedIn}
      />,
    );
    expect(screen.queryByText('Signed in as')).not.toBeInTheDocument();
    expect(screen.queryByText(stalePrincipal)).not.toBeInTheDocument();

    expect(fakeFetch).not.toHaveBeenCalled();
    expect(clearAccess).not.toHaveBeenCalled();
    expect(props.onSignedOut).not.toHaveBeenCalled();
  });

  it('aborts pending sign-out on handle switch, discards late results, and keeps new handle operable', async () => {
    const pendingA = deferred<Response>();
    const fetchA = vi.fn<typeof fetch>().mockReturnValue(pendingA.promise);
    const handleA = createSignedInBackend(A, { ...session, user: { ...session.user, username: 'learner-a' } }, { fetch: fetchA });

    const pendingB = deferred<Response>();
    const fetchB = vi.fn<typeof fetch>().mockReturnValue(pendingB.promise);
    const handleB = createSignedInBackend(B, { ...session, user: { ...session.user, username: 'learner-b' } }, { fetch: fetchB });

    const props = settings();
    const backendA = { origin: A, api: { login: vi.fn<AuthApi['login']>() } };
    const backendB = { origin: B, api: { login: vi.fn<AuthApi['login']>() } };

    const { rerender } = render(
      <BackendAccountPanel
        {...props}
        backend={backendA}
        signedInBackend={handleA}
      />,
    );

    expect(screen.getByLabelText('Signed in as')).toHaveTextContent('learner-a');
    await act(async () => {
      fireEvent.click(signOut());
    });
    expect(statusLiveRegion()).toHaveTextContent('Signing out…');
    expect(fetchA).toHaveBeenCalledTimes(1);
    const signalA = fetchA.mock.calls[0][1]?.signal;
    expect(signalA?.aborted).toBe(false);

    // Switch to handle B
    rerender(
      <BackendAccountPanel
        {...props}
        backend={backendB}
        signedInBackend={handleB}
      />,
    );

    // Old in-flight request was aborted
    expect(signalA?.aborted).toBe(true);

    // UI switched to handle B in idle state
    expect(active(B)).toBeVisible();
    expect(screen.getByLabelText('Signed in as')).toHaveTextContent('learner-b');
    expect(statusLiveRegion()).toBeEmptyDOMElement();
    const btnB = signOut();
    expect(btnB).toHaveAttribute('aria-disabled', 'false');

    // Late resolution of A does not invoke callback
    await act(async () => {
      pendingA.resolve(new Response(null, { status: 204 }));
    });
    expect(props.onSignedOut).not.toHaveBeenCalled();

    // New handle B is operable
    await act(async () => {
      fireEvent.click(btnB);
    });
    expect(statusLiveRegion()).toHaveTextContent('Signing out…');
    expect(fetchB).toHaveBeenCalledTimes(1);

    await act(async () => {
      pendingB.resolve(new Response(null, { status: 204 }));
    });
    expect(props.onSignedOut.mock.calls).toEqual([[handleB, 'confirmed']]);
    expect(statusLiveRegion()).toHaveTextContent('Signed out.');
  });
});
