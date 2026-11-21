import { afterEach, describe, expect, it, vi } from 'vitest';
import { signOutBackend } from './signOutBackend';
import { createSignedInBackend } from './signedInBackend';
import { ApiTransportError } from './transport';

const me = async (): Promise<never> => { throw new Error('Unexpected me call'); };
const ORIGIN = 'https://learn.example.test';
const TEST_TOKEN = 'A'.repeat(43);
const NOW = 1_700_000_000_000;

function createHandle(fetch: typeof globalThis.fetch) {
  vi.spyOn(Date, 'now').mockReturnValue(NOW);
  return createSignedInBackend(ORIGIN, {
    access_token: TEST_TOKEN,
    token_type: 'bearer',
    expires_at: new Date(NOW + 60_000).toISOString(),
    user: { user_id: '123e4567-e89b-12d3-a456-426614174000', username: 'test_owner' },
  }, { fetch });
}

async function expectCleared(backend: ReturnType<typeof createHandle>) {
  await expect(backend.auth.me()).rejects.toSatisfy(
    (error) => error instanceof ApiTransportError && error.code === 'unauthorized',
  );
}

describe('signOutBackend', () => {
  afterEach(() => vi.restoreAllMocks());

  it('keeps access available until the single logout attempt settles, then clears before returning', async () => {
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => { finish = resolve; });
    const signal = new AbortController().signal;
    const auth = {
      me,
      logout: vi.fn(function (this: unknown, requestSignal?: AbortSignal) {
        expect(requestSignal).toBe(signal);
        return pending;
      }),
    };
    const backend = { auth, clearAccess: vi.fn() };
    const result = signOutBackend(backend, signal);
    expect(auth.logout).toHaveBeenCalledTimes(1);
    expect(auth.logout.mock.contexts[0]).toBe(auth);
    expect(backend.clearAccess).not.toHaveBeenCalled();
    finish();
    await expect(result).resolves.toBe('confirmed');
    expect(backend.clearAccess).toHaveBeenCalledTimes(1);
    expect(backend.clearAccess.mock.contexts[0]).toBe(backend);
  });

  it.each(['sync', 'async'])('clears access after %s remote failure without exposing the error', async (when) => {
    const privateError = new Error('PRIVATE_TEST_CANARY');
    const logout = vi.fn(() => {
      if (when === 'sync') throw privateError;
      return Promise.reject(privateError);
    });
    const clearAccess = vi.fn();
    await expect(signOutBackend({ auth: { logout, me }, clearAccess })).resolves.toBe('unconfirmed');
    expect(logout).toHaveBeenCalledTimes(1);
    expect(clearAccess).toHaveBeenCalledTimes(1);
  });

  it('does not mask a broken clearAccess implementation', async () => {
    const error = new Error('Expected caller contract violation');
    const backend = { auth: { logout: async () => {}, me }, clearAccess: () => { throw error; } };
    await expect(signOutBackend(backend)).rejects.toBe(error);
  });

  it.each([[204, 'confirmed'], [503, 'unconfirmed']] as const)(
    'performs one origin-pinned POST and clears future token access after HTTP %i',
    async (status, outcome) => {
      const fetch = vi.fn<typeof globalThis.fetch>(async () => new Response(null, { status }));
      const backend = createHandle(fetch);
      await expect(signOutBackend(backend)).resolves.toBe(outcome);
      expect(fetch).toHaveBeenCalledTimes(1);
      const [url, init] = fetch.mock.calls[0];
      expect(url).toBe(`${ORIGIN}/api/v1/auth/logout`);
      expect(init?.method).toBe('POST');
      expect(new Headers(init?.headers).get('authorization')).toBe(`Bearer ${TEST_TOKEN}`);
      expect(init?.body).toBeUndefined();
      await expectCleared(backend);
      expect(fetch).toHaveBeenCalledTimes(1);
    },
  );

  it('clears access with no network call when the caller already aborted', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    const backend = createHandle(fetch);
    const controller = new AbortController();
    controller.abort();
    await expect(signOutBackend(backend, controller.signal)).resolves.toBe('unconfirmed');
    await expectCleared(backend);
    expect(fetch).not.toHaveBeenCalled();
  });
});
