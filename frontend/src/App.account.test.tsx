import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import App from './App';
import type { AuthSession } from './api/auth';

const local = 'http://127.0.0.1:8000';
const remote = 'https://learning.example.test';
const credentials = { username: 'test-learner', password: 'test-password' };
const session: AuthSession = {
  access_token: 'fake-access-token-012345678901234567890123456789012345',
  expires_at: '2099-01-01T00:00:00Z',
  token_type: 'bearer',
  user: { user_id: '11111111-2222-3333-4444-555555555555', username: credentials.username },
};

const summary = () => screen.getByText('Backend settings', { selector: 'summary' });
const draft = () => screen.getByLabelText('Backend origin');
const button = (name: string) => screen.getByRole('button', { name });
const notice = () => screen.getByRole('status', { name: 'Account activity' });
const click = async (name: string) => { await act(async () => { fireEvent.click(button(name)); }); };
const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

function deferredResponse() {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((done) => { resolve = done; });
  return { promise, resolve };
}

function mount(origin: string, options: { login?: Promise<Response>; logout?: Promise<Response> } = {}) {
  const fetcher = vi.fn<typeof fetch>(async (url) => {
    switch (url) {
      case `${origin}/health`: return Response.json({ status: 'ok' });
      case `${origin}/api/v1/auth/login`: return options.login ?? Response.json(session);
      case `${origin}/api/v1/auth/logout`: return options.logout ?? new Response(null, { status: 204 });
      default: throw new Error('Unexpected request');
    }
  });
  vi.stubGlobal('fetch', fetcher);
  render(<App />);
  return fetcher;
}

async function adopt(origin: string) {
  fireEvent.click(summary());
  change('Backend origin', origin);
  await click('Check connection');
  await click('Use this backend');
}

function submit() {
  change('Username', credentials.username);
  change('Password', credentials.password);
  fireEvent.click(button('Sign in'));
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('mounts collapsed with an editable suggestion, not an active backend or a request', () => {
  const fetcher = mount(local);
  const details = summary().closest('details');
  expect(details).not.toHaveAttribute('open');
  expect(draft()).toHaveValue(local);
  expect(notice()).toBeEmptyDOMElement();
  fireEvent.click(summary());
  expect(details).toHaveAttribute('open');
  expect(screen.queryByText('Active backend')).not.toBeInTheDocument();
  expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
  fireEvent.click(summary());
  expect(details).not.toHaveAttribute('open');
  expect(fetcher).not.toHaveBeenCalled();
});

it('checks only the draft and enables sign-in only after explicit use of the latest checked origin', async () => {
  const fetcher = mount(remote);
  fireEvent.click(summary());
  change('Backend origin', remote);
  await click('Check connection');
  expect(fetcher).toHaveBeenCalledTimes(1);
  const [url, init] = fetcher.mock.calls[0];
  expect(url).toBe(`${remote}/health`);
  expect(init?.method).toBe('GET');
  expect(new Headers(init?.headers).has('Authorization')).toBe(false);
  expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();

  change('Backend origin', local);
  change('Backend origin', remote);
  expect(screen.queryByRole('button', { name: 'Use this backend' })).not.toBeInTheDocument();
  await click('Check connection');
  await click('Use this backend');
  expect(fetcher).toHaveBeenCalledTimes(2);
  expect(screen.getByText(remote, { selector: 'dd' })).toBeInTheDocument();
  expect(screen.getByLabelText('Password')).toBeInTheDocument();
});

it('clears the password before a pending login and posts to the adopted origin, not the draft', async () => {
  const pending = deferredResponse();
  const fetcher = mount(remote, { login: pending.promise });
  await adopt(remote);
  change('Backend origin', local);
  submit();
  expect(screen.getByLabelText('Password')).toHaveValue('');
  expect(fetcher).toHaveBeenCalledTimes(2);
  const [url, init] = fetcher.mock.calls[1];
  expect(url).toBe(`${remote}/api/v1/auth/login`);
  expect(init?.method).toBe('POST');
  expect(new Headers(init?.headers).has('Authorization')).toBe(false);
  expect(JSON.parse(String(init?.body))).toEqual(credentials);
  await act(async () => { pending.resolve(Response.json(session)); });
  expect(screen.getByText(credentials.username, { selector: 'dd' })).toBeInTheDocument();
});

it('keeps a pending sign-out alive while collapsed and announces the result on the existing live region', async () => {
  const pending = deferredResponse();
  const fetcher = mount(local, { logout: pending.promise });
  const live = notice();
  await adopt(local);
  await act(async () => { submit(); });
  await click('Sign out');
  expect(fetcher).toHaveBeenCalledTimes(3);
  const [url, init] = fetcher.mock.calls[2];
  expect(url).toBe(`${local}/api/v1/auth/logout`);
  expect(init?.method).toBe('POST');
  expect(new Headers(init?.headers).get('Authorization')).toBe(`Bearer ${session.access_token}`);
  expect(screen.getByText('Signing out…')).toBeInTheDocument();
  fireEvent.click(summary());
  expect(summary().closest('details')).not.toHaveAttribute('open');
  await act(async () => { pending.resolve(new Response(null, { status: 204 })); });
  expect(notice()).toBe(live);
  expect(live.textContent).toBe('Signed out.');
  expect(fetcher).toHaveBeenCalledTimes(3);
  fireEvent.click(summary());
  expect(screen.getByText(local, { selector: 'dd' })).toBeInTheDocument();
  expect(screen.queryByText('Signed in as')).not.toBeInTheDocument();
  expect(button('Sign in')).toBeInTheDocument();
});

it('reports an unconfirmed sign-out and clears the notice after a new sign-in', async () => {
  const pending = deferredResponse();
  mount(local, { logout: pending.promise });
  const live = notice();
  await adopt(local);
  await act(async () => { submit(); });
  await click('Sign out');
  await act(async () => { pending.resolve(Response.json({ detail: 'private fake error' }, { status: 503 })); });
  expect(live.textContent).toBe('Signed out locally. Server sign-out could not be confirmed.');
  await act(async () => { submit(); });
  expect(notice()).toBe(live);
  expect(live).toBeEmptyDOMElement();
  expect(screen.getByText(credentials.username, { selector: 'dd' })).toBeInTheDocument();
});

it('exposes keyboard focus styling on Backend settings and surfaces configuration, pending/cancel, unreachable, and canonical remote states', async () => {
  const pendingHealth = deferredResponse();
  const signals: Array<AbortSignal | null | undefined> = [];
  let healthMode: 'pending' | 'unreachable' | 'live' = 'pending';

  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    signals.push(init?.signal);
    if (url === `${remote}/health`) {
      if (healthMode === 'pending') return pendingHealth.promise;
      if (healthMode === 'unreachable') return Response.json({ detail: 'down' }, { status: 503 });
      return Response.json({ status: 'ok' });
    }
    throw new Error('Unexpected request');
  });
  vi.stubGlobal('fetch', fetcher);
  render(<App />);

  const settingsSummary = summary();
  expect(settingsSummary.className).toContain('focus:ring-accent');

  fireEvent.click(settingsSummary);
  expect(screen.getByRole('status', { name: 'Sign in' })).toHaveTextContent('Connect to a backend to sign in.');

  // Non-loopback HTTP fails configuration validation without network I/O
  change('Backend origin', 'http://remote.example');
  await click('Check connection');
  expect(fetcher).not.toHaveBeenCalled();
  expect(screen.getByText('Enter a valid backend origin.')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Use this backend' })).not.toBeInTheDocument();

  // Pending check shows Cancel, aborts signal on Cancel, and ignores late resolution
  change('Backend origin', `${remote}/`);
  fireEvent.click(button('Check connection'));
  expect(screen.getByText('Checking backend connection…')).toBeInTheDocument();
  expect(signals[0]?.aborted).toBe(false);
  fireEvent.click(button('Cancel'));
  expect(signals[0]?.aborted).toBe(true);
  expect(screen.getByText('Connection check canceled.')).toBeInTheDocument();
  await act(async () => { pendingHealth.resolve(Response.json({ status: 'ok' })); });
  expect(screen.getByText('Connection check canceled.')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Use this backend' })).not.toBeInTheDocument();

  // Unreachable backend
  healthMode = 'unreachable';
  await click('Check connection');
  expect(screen.getByText('Backend did not respond.')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Use this backend' })).not.toBeInTheDocument();

  // Live remote origin with trailing slash canonicalizes on adoption
  healthMode = 'live';
  await click('Check connection');
  expect(screen.getByText('Backend responded.')).toBeInTheDocument();
  await click('Use this backend');
  expect(screen.getByText(remote, { selector: 'dd' })).toBeInTheDocument();
});

it('rejects unavailable/expired login sessions, enforces expiration on sign-out, and never persists tokens', async () => {
  const baseNow = 1_700_000_000_000;
  const nowSpy = vi.spyOn(Date, 'now').mockReturnValue(baseNow);
  const expiredSession: AuthSession = {
    ...session,
    expires_at: new Date(baseNow - 1000).toISOString(),
  };
  const shortSession: AuthSession = {
    ...session,
    expires_at: new Date(baseNow + 60_000).toISOString(),
  };

  let loginStep = 0;
  const fetcher = vi.fn<typeof fetch>(async (url) => {
    if (url === `${remote}/health`) return Response.json({ status: 'ok' });
    if (url === `${remote}/api/v1/auth/login`) {
      loginStep += 1;
      if (loginStep === 1) return Response.json({ detail: 'unavailable' }, { status: 503 });
      if (loginStep === 2) return Response.json(expiredSession);
      return Response.json(shortSession);
    }
    throw new Error('Unexpected request');
  });
  vi.stubGlobal('fetch', fetcher);

  const { container } = render(<App />);
  await adopt(remote);

  // 1. Unavailable backend during sign-in
  await act(async () => { submit(); });
  expect(screen.getByRole('status', { name: 'Sign in' })).toHaveTextContent('Could not sign in. Try again.');
  expect(screen.getByLabelText('Username')).toHaveValue(credentials.username);
  expect(screen.getByLabelText('Password')).toHaveValue('');
  expect(screen.queryByText('Signed in as')).not.toBeInTheDocument();

  // 2. Expired session returned by backend login is rejected
  change('Password', credentials.password);
  await act(async () => { fireEvent.click(button('Sign in')); });
  expect(screen.getByRole('status', { name: 'Sign in' })).toHaveTextContent('Could not sign in. Try again.');
  expect(screen.queryByText('Signed in as')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();
  expect(screen.getByText(remote, { selector: 'dd' })).toBeInTheDocument();

  // 3. Valid session signs in with strictly in-memory storage
  const storageSetSpy = vi.spyOn(Storage.prototype, 'setItem');
  change('Password', credentials.password);
  await act(async () => { fireEvent.click(button('Sign in')); });
  expect(screen.getByText(credentials.username, { selector: 'dd' })).toBeInTheDocument();
  expect(storageSetSpy).not.toHaveBeenCalled();
  expect(window.sessionStorage.length).toBe(0);
  expect(document.cookie).toBe('');
  expect(container.innerHTML).not.toContain(shortSession.access_token);
  expect(container.innerHTML).not.toContain(credentials.password);

  // 4. Session expires in memory -> sign-out does not send expired token and reports local unconfirmed sign-out
  const callsBeforeLogout = fetcher.mock.calls.length;
  nowSpy.mockReturnValue(baseNow + 60_000);
  await click('Sign out');
  expect(fetcher).toHaveBeenCalledTimes(callsBeforeLogout);
  expect(notice()).toHaveTextContent('Signed out locally. Server sign-out could not be confirmed.');
  expect(screen.queryByText('Signed in as')).not.toBeInTheDocument();
  expect(button('Sign in')).toBeInTheDocument();
});

it('aborts a pending login and ignores late settlement across A -> B -> A backend switches', async () => {
  const pendingLogin = deferredResponse();
  let loginSignal: AbortSignal | null | undefined;

  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    if (url === `${local}/health` || url === `${remote}/health`) {
      return Response.json({ status: 'ok' });
    }
    if (url === `${local}/api/v1/auth/login`) {
      loginSignal = init?.signal;
      return pendingLogin.promise;
    }
    throw new Error('Unexpected request');
  });
  vi.stubGlobal('fetch', fetcher);

  render(<App />);
  await adopt(local);
  submit();
  expect(loginSignal?.aborted).toBe(false);

  // Switch A -> B -> A while login is in flight
  change('Backend origin', remote);
  await click('Check connection');
  await click('Use this backend');
  expect(loginSignal?.aborted).toBe(true);
  expect(screen.getByText(remote, { selector: 'dd' })).toBeInTheDocument();

  change('Backend origin', local);
  await click('Check connection');
  await click('Use this backend');
  expect(screen.getByText(local, { selector: 'dd' })).toBeInTheDocument();

  // Late resolution from retired A scope must not sign in
  await act(async () => { pendingLogin.resolve(Response.json(session)); });
  expect(screen.queryByText('Signed in as')).not.toBeInTheDocument();
  expect(notice()).toBeEmptyDOMElement();
  expect(button('Sign in')).toBeInTheDocument();
});
