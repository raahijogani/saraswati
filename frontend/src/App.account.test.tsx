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

afterEach(() => vi.unstubAllGlobals());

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
