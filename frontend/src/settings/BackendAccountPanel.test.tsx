import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { AuthApi, AuthSession } from '../api/auth';
import type { probeBackendConnection } from '../api/connection';
import { BackendAccountPanel } from './BackendAccountPanel';

const A = 'http://127.0.0.1:8000';
const B = 'https://learning.example.test';
const username = 'test-learner';
const password = 'fake-test-password';
const session: AuthSession = {
  access_token: 'fake-access-token-for-the-account-panel-test-only',
  expires_at: '2026-11-21T12:00:00Z',
  token_type: 'bearer',
  user: { user_id: '11111111-2222-3333-4444-555555555555', username },
};

function deferred() {
  let resolve!: (value: AuthSession) => void;
  const promise = new Promise<AuthSession>((settle) => { resolve = settle; });
  return { promise, resolve };
}

const usernameInput = () => screen.getByLabelText('Username');
const passwordInput = () => screen.getByLabelText('Password');
const signIn = () => screen.getByRole('button', { name: 'Sign in' });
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
    const pending = deferred();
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
    const stale = deferred();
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
    const pending = deferred();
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
});
