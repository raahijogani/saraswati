import { StrictMode } from 'react';
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AuthSession } from '../api/auth';
import { signOutBackend } from '../api/signOutBackend';
import { ApiTransportError } from '../api/transport';
import { useBackendSession } from './useBackendSession';

const A = 'http://127.0.0.1:8000';
const B = 'https://backend-b.example';
const now = 1_700_000_000_000;
const session: AuthSession = {
  access_token: 'fixture_access_token_for_testing_only_0000000000',
  token_type: 'bearer',
  expires_at: new Date(now + 3600_000).toISOString(),
  user: { user_id: '123e4567-e89b-12d3-a456-426614174000', username: 'test_user' },
};

describe('useBackendSession', () => {
  const fetchMock = vi.fn<typeof globalThis.fetch>();
  beforeEach(() => {
    vi.spyOn(Date, 'now').mockReturnValue(now);
    fetchMock.mockReset().mockRejectedValue(new Error('Unexpected test request'));
    vi.stubGlobal('fetch', fetchMock);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('starts unbound under StrictMode and binds only an explicitly adopted canonical origin', async () => {
    const login = { username: 'test_user', password: 'fixture-password-only' };
    const { result } = renderHook(useBackendSession, { wrapper: StrictMode });
    expect(result.current.backend).toBeNull();
    expect(result.current.signedInBackend).toBeNull();
    expect(result.current.signOutResult).toBeNull();
    act(() => result.current.acceptSession(A, session));
    expect(result.current.signedInBackend).toBeNull();
    act(() => result.current.onUseOrigin(`${A}/`));
    expect(result.current.backend?.origin).toBe(A);
    expect(fetchMock).not.toHaveBeenCalled();
    const binding = result.current.backend!;
    const accept = result.current.acceptSession;
    act(() => result.current.onUseOrigin(A));
    expect(result.current.backend).toBe(binding);
    expect(result.current.acceptSession).toBe(accept);
    expect(() => result.current.onUseOrigin('ftp://unsupported.example')).toThrow(ApiTransportError);
    expect(result.current.backend).toBe(binding);

    fetchMock.mockResolvedValueOnce(Response.json(session));
    const validated = await binding.api.login(login);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`${A}/api/v1/auth/login`);
    expect(init?.method).toBe('POST');
    expect(new Headers(init?.headers).has('authorization')).toBe(false);
    act(() => accept(A, validated));
    expect(result.current.signedInBackend?.principal).toEqual(session.user);
  });

  it('drops old binding callbacks across A → B → A, even before React commits', () => {
    const { result } = renderHook(useBackendSession);
    act(() => result.current.onUseOrigin(A));
    const acceptA = result.current.acceptSession;
    act(() => {
      result.current.onUseOrigin(B);
      acceptA(A, session);
    });
    expect(result.current.backend?.origin).toBe(B);
    expect(result.current.signedInBackend).toBeNull();
    const acceptB = result.current.acceptSession;
    act(() => result.current.onUseOrigin(A));
    act(() => {
      acceptA(A, session);
      acceptB(B, session);
      result.current.acceptSession(B, session);
      result.current.acceptSession(`${A}/`, session);
    });
    expect(result.current.signedInBackend).toBeNull();
    act(() => result.current.acceptSession(A, session));
    expect(result.current.signedInBackend?.origin).toBe(A);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('ignores duplicate acceptance and origin changes in the same batch as a successful sign-in', () => {
    const { result } = renderHook(useBackendSession);
    act(() => result.current.onUseOrigin(A));
    act(() => {
      const { acceptSession, onUseOrigin } = result.current;
      acceptSession(A, session);
      acceptSession(A, { ...session, user: { ...session.user, username: 'other_user' } });
      onUseOrigin(B);
    });
    expect(result.current.backend?.origin).toBe(A);
    expect(result.current.signedInBackend?.principal).toEqual(session.user);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each(['confirmed', 'unconfirmed'] as const)('reports %s sign-out and prevents reviving an old acceptance callback', async (outcome) => {
    const a = renderHook(useBackendSession);
    const b = renderHook(useBackendSession);
    act(() => {
      a.result.current.onUseOrigin(A);
      b.result.current.onUseOrigin(A);
    });
    const binding = a.result.current.backend;
    const accept = a.result.current.acceptSession;
    act(() => {
      accept(A, session);
      b.result.current.acceptSession(A, session);
    });
    const current = a.result.current.signedInBackend!;
    const other = b.result.current.signedInBackend!;
    act(() => a.result.current.onSignedOut(other, outcome));
    expect(a.result.current.signedInBackend).toBe(current);
    expect(a.result.current.signOutResult).toBeNull();

    if (outcome === 'confirmed') fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    const actual = await signOutBackend(current);
    expect(actual).toBe(outcome);
    act(() => {
      a.result.current.onSignedOut(current, actual);
      accept(A, session);
    });
    expect(a.result.current.backend).toBe(binding);
    expect(a.result.current.signedInBackend).toBeNull();
    expect(a.result.current.signOutResult).toBe(outcome);
    expect(b.result.current.signedInBackend).toBe(other);
    await expect(current.auth.me()).rejects.toMatchObject({ code: 'unauthorized' });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    act(() => a.result.current.acceptSession(A, session));
    const next = a.result.current.signedInBackend;
    expect(next).not.toBeNull();
    expect(next).not.toBe(current);
    expect(a.result.current.signOutResult).toBeNull();
    act(() => a.result.current.onSignedOut(current, outcome));
    expect(a.result.current.signedInBackend).toBe(next);
  });

  it('clears the owned handle on teardown without issuing a request or accepting later callbacks', async () => {
    const { result, unmount } = renderHook(useBackendSession);
    act(() => result.current.onUseOrigin(A));
    act(() => result.current.acceptSession(A, session));
    const { signedInBackend, onUseOrigin, acceptSession } = result.current;
    fetchMock.mockResolvedValueOnce(Response.json(session.user));
    await expect(signedInBackend!.auth.me()).resolves.toEqual(session.user);
    unmount();
    onUseOrigin(B);
    acceptSession(A, session);
    await expect(signedInBackend!.auth.me()).rejects.toMatchObject({ code: 'unauthorized' });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('rejects an expired session without disturbing a valid binding', () => {
    const { result } = renderHook(useBackendSession);
    act(() => result.current.onUseOrigin(A));
    const binding = result.current.backend;
    expect(() => result.current.acceptSession(A, {
      ...session, expires_at: new Date(now).toISOString(),
    })).toThrow(ApiTransportError);
    expect(result.current.backend).toBe(binding);
    expect(result.current.signedInBackend).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
