import { StrictMode } from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { AuthApi, AuthSession } from '../api/auth';
import { SignInPanel } from './SignInPanel';

const session: AuthSession = {
  access_token: 'fake-token-for-sign-in-panel',
  expires_at: '2026-11-21T12:00:00Z',
  token_type: 'bearer',
  user: { user_id: '11111111-2222-3333-4444-555555555555', username: 'fake-learner' },
};

const username = () => screen.getByLabelText<HTMLInputElement>('Username');
const password = () => screen.getByLabelText<HTMLInputElement>('Password');
const button = () => screen.getByRole<HTMLButtonElement>('button', { name: 'Sign in' });
const status = () => screen.getByRole('status', { name: 'Sign in' });
const makeApi = () => ({ login: vi.fn<AuthApi['login']>().mockResolvedValue(session) });

function draft(name = 'fake-learner', secret = 'fake-password') {
  fireEvent.change(username(), { target: { value: name } });
  fireEvent.change(password(), { target: { value: secret } });
}

it('shows the connection requirement without fields and keeps one status node across changes', () => {
  const api = makeApi();
  const acceptSession = vi.fn();
  const { rerender } = render(<SignInPanel api={null} acceptSession={acceptSession} />);
  const announcement = status();
  expect(screen.getByRole('region', { name: 'Sign in' })).toContainElement(announcement);
  expect(announcement).toHaveTextContent(/^Connect to a backend to sign in\.$/);
  expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();

  rerender(<SignInPanel api={api} acceptSession={acceptSession} />);
  expect(status()).toBe(announcement);
  expect(announcement).toBeEmptyDOMElement();
  draft();
  rerender(<SignInPanel api={null} acceptSession={acceptSession} />);
  expect(screen.queryByRole('button', { name: 'Sign in' })).not.toBeInTheDocument();
  expect(api.login).not.toHaveBeenCalled();
  expect(acceptSession).not.toHaveBeenCalled();
});

it('submits explicitly, clears the password before login, and hands off once without rendering session data', async () => {
  let resolve!: (value: AuthSession) => void;
  const api = makeApi();
  api.login.mockImplementation(() => {
    expect(password()).toHaveValue('');
    return new Promise<AuthSession>((done) => { resolve = done; });
  });
  const acceptSession = vi.fn();
  render(<StrictMode><SignInPanel api={api} acceptSession={acceptSession} /></StrictMode>);
  const announcement = status();
  expect(announcement).toBeEmptyDOMElement();
  expect(api.login).not.toHaveBeenCalled();
  draft();
  fireEvent.click(button());
  expect(api.login.mock.calls).toEqual([[{ username: 'fake-learner', password: 'fake-password' }, expect.any(AbortSignal)]]);
  expect(acceptSession).not.toHaveBeenCalled();
  expect(announcement).toHaveTextContent(/^Signing in…$/);
  expect(password()).toBeDisabled();
  expect(button()).toBeDisabled();
  await act(async () => { resolve(session); });
  expect(acceptSession.mock.calls).toEqual([[session]]);
  expect(status()).toBe(announcement);
  expect(announcement).toBeEmptyDOMElement();
  expect(button()).toBeEnabled();
  expect(screen.getByRole('region', { name: 'Sign in' }).innerHTML).not.toContain(session.access_token);
});

it('announces a fixed failure and retries only on another submit', async () => {
  const api = makeApi();
  api.login.mockRejectedValueOnce(new Error('PRIVATE BACKEND ERROR'));
  const acceptSession = vi.fn();
  render(<SignInPanel api={api} acceptSession={acceptSession} />);
  draft();
  await act(async () => { fireEvent.click(button()); });
  expect(status()).toHaveTextContent(/^Could not sign in\. Try again\.$/);
  expect(screen.queryByText(/PRIVATE BACKEND ERROR/)).not.toBeInTheDocument();
  expect(api.login).toHaveBeenCalledTimes(1);
  expect(acceptSession).not.toHaveBeenCalled();
  expect(password()).toHaveValue('');
  draft('fake-learner', 'fake-retry');
  await act(async () => { fireEvent.click(button()); });
  expect(api.login).toHaveBeenCalledTimes(2);
  expect(acceptSession.mock.calls).toEqual([[session]]);
  expect(status()).toBeEmptyDOMElement();
});

it.each(['adapter', 'callback'] as const)('preserves a draft on rerender but resets it and aborts on %s changes', async (kind) => {
  let resolve!: (value: AuthSession) => void;
  const api = makeApi();
  api.login.mockImplementation(() => new Promise<AuthSession>((done) => { resolve = done; }));
  const acceptSession = vi.fn();
  const nextApi = kind === 'adapter' ? makeApi() : api;
  const nextAccept = kind === 'callback' ? vi.fn() : acceptSession;
  const { rerender } = render(<SignInPanel api={api} acceptSession={acceptSession} />);
  draft();
  const field = password();
  field.focus();
  rerender(<SignInPanel api={api} acceptSession={acceptSession} />);
  expect(password()).toBe(field);
  expect(field).toHaveFocus();
  expect(field).toHaveValue('fake-password');

  rerender(<SignInPanel api={nextApi} acceptSession={nextAccept} />);
  expect(username()).toHaveValue('');
  expect(password()).toHaveValue('');
  rerender(<SignInPanel api={api} acceptSession={acceptSession} />);
  draft();
  fireEvent.click(button());
  const signal = api.login.mock.calls[0][1];
  expect(signal?.aborted).toBe(false);
  rerender(<SignInPanel api={nextApi} acceptSession={nextAccept} />);
  expect(signal?.aborted).toBe(true);
  draft('stale-user', 'stale-draft');
  rerender(<SignInPanel api={api} acceptSession={acceptSession} />);
  expect(username()).toHaveValue('');
  expect(password()).toHaveValue('');
  await act(async () => { resolve(session); });
  expect(acceptSession).not.toHaveBeenCalled();
  expect(nextAccept).not.toHaveBeenCalled();
  expect(status()).toBeEmptyDOMElement();
});

it('keeps heading and field label relationships distinct between panels', () => {
  const api = makeApi();
  const acceptSession = vi.fn();
  render(<><SignInPanel api={api} acceptSession={acceptSession} /><SignInPanel api={api} acceptSession={acceptSession} /></>);
  const ids = screen.getAllByRole('region', { name: 'Sign in' }).flatMap((region) => {
    const panel = within(region);
    const heading = panel.getByRole('heading', { name: 'Sign in' });
    expect(region).toHaveAttribute('aria-labelledby', heading.id);
    return [heading.id, panel.getByLabelText('Username').id, panel.getByLabelText('Password').id];
  });
  expect(ids).toHaveLength(6);
  expect(ids).not.toContain('');
  expect(new Set(ids).size).toBe(6);
});
