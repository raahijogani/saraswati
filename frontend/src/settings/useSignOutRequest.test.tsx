import { act, renderHook } from '@testing-library/react';
import { flushSync } from 'react-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { signOutBackend, type SignOutResult } from '../api/signOutBackend';
import type { SignedInBackend } from '../api/signedInBackend';
import { useSignOutRequest } from './useSignOutRequest';

vi.mock('../api/signOutBackend', () => ({ signOutBackend: vi.fn() }));
const operation = vi.mocked(signOutBackend);
const privateError = new Error('PRIVATE_TEST_CANARY');

function deferred() {
  let resolve!: (result: SignOutResult) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<SignOutResult>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function fakeBackend(): SignedInBackend {
  return {
    origin: 'https://learn.example.test',
    principal: { user_id: '00000000-0000-0000-0000-000000000001', username: 'test_owner' },
    expiresAtMs: 1_700_000_000_000,
    conceptApi: { listConcepts: vi.fn(), getConcept: vi.fn() },
    neighborhoodApi: { getNeighborhood: vi.fn() },
    learnerApi: { getQualitative: vi.fn() },
    lessonPlanApi: { listLessonPlans: vi.fn() },
    lessonPlanSubgraphApi: { getSubgraph: vi.fn() },
    teachingSessionApi: {
      create: vi.fn(), read: vi.fn(), next: vi.fn(), answer: vi.fn(), cancel: vi.fn(), resume: vi.fn(),
    },
    auth: { me: vi.fn(), logout: vi.fn() },
    clearAccess: vi.fn(),
  };
}

type Callback = Parameters<typeof useSignOutRequest>[1];
function setup(backend: SignedInBackend | null = fakeBackend(), onSignedOut = vi.fn<Callback>()) {
  return {
    backend, onSignedOut,
    ...renderHook(({ backend, callback }) => useSignOutRequest(backend, callback), {
      initialProps: { backend, callback: onSignedOut as Callback },
    }),
  };
}

beforeEach(() => operation.mockReset());

describe('useSignOutRequest', () => {
  it('never automatically signs out and ignores explicit submission without a handle', () => {
    const { result, rerender, onSignedOut } = setup(null);
    expect(result.current.status).toBe('unavailable');
    act(result.current.submit);
    rerender({ backend: fakeBackend(), callback: onSignedOut });
    expect(result.current.status).toBe('idle');
    expect(operation).not.toHaveBeenCalled();
  });

  it.each(['confirmed', 'unconfirmed'] as const)('hands off %s once and leaves the scope terminal', async (outcome) => {
    const pending = deferred();
    operation.mockReturnValueOnce(pending.promise);
    const { result, backend, onSignedOut } = setup();
    act(() => { result.current.submit(); result.current.submit(); });
    expect(result.current.status).toBe('pending');
    expect(operation).toHaveBeenCalledTimes(1);
    const [handle, signal] = operation.mock.calls[0];
    expect(handle).toBe(backend);
    expect(signal?.aborted).toBe(false);
    expect(onSignedOut).not.toHaveBeenCalled();
    await act(async () => { pending.resolve(outcome); });
    expect(result.current.status).toBe(outcome);
    expect(onSignedOut.mock.calls).toEqual([[backend, outcome]]);
    act(result.current.submit);
    expect(operation).toHaveBeenCalledTimes(1);
    expect(backend?.clearAccess).not.toHaveBeenCalled();
  });

  it('uses the latest committed callback without restarting or aborting the request', async () => {
    const pending = deferred();
    operation.mockReturnValueOnce(pending.promise);
    const backend = fakeBackend();
    const { result, rerender, onSignedOut } = setup(backend);
    act(result.current.submit);
    const next = vi.fn<Callback>();
    rerender({ backend, callback: next });
    act(result.current.submit);
    expect(result.current.status).toBe('pending');
    expect(operation).toHaveBeenCalledTimes(1);
    expect(operation.mock.calls[0][1]?.aborted).toBe(false);
    await act(async () => { pending.resolve('confirmed'); });
    expect(onSignedOut).not.toHaveBeenCalled();
    expect(next.mock.calls).toEqual([[backend, 'confirmed']]);
  });

  it.each(['resolve', 'reject'] as const)('ignores stale %s and old submit across handle A → B → A', async (end) => {
    const old = deferred();
    const current = deferred();
    operation.mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
    const a = fakeBackend();
    const { result, rerender, onSignedOut: callback } = setup(a);
    const staleSubmit = result.current.submit;
    act(staleSubmit);
    rerender({ backend: fakeBackend(), callback });
    expect(result.current.status).toBe('idle');
    expect(operation.mock.calls[0][1]?.aborted).toBe(true);
    rerender({ backend: a, callback });
    expect(result.current.status).toBe('idle');
    act(staleSubmit);
    expect(operation).toHaveBeenCalledTimes(1);
    act(result.current.submit);
    await act(async () => {
      if (end === 'resolve') old.resolve('confirmed');
      else old.reject(privateError);
    });
    expect(result.current.status).toBe('pending');
    expect(callback).not.toHaveBeenCalled();
    await act(async () => { current.resolve('unconfirmed'); });
    expect(callback.mock.calls).toEqual([[a, 'unconfirmed']]);
  });

  it.each(['detach', 'unmount'] as const)('aborts before ignoring a late result on %s', async (action) => {
    const pending = deferred();
    operation.mockReturnValueOnce(pending.promise);
    const { result, rerender, unmount, onSignedOut } = setup();
    const submit = result.current.submit;
    act(submit);
    if (action === 'unmount') unmount();
    else {
      rerender({ backend: null, callback: onSignedOut });
      expect(result.current.status).toBe('unavailable');
    }
    expect(operation.mock.calls[0][1]?.aborted).toBe(true);
    await act(async () => { pending.resolve('confirmed'); });
    act(submit);
    expect(operation).toHaveBeenCalledTimes(1);
    expect(onSignedOut).not.toHaveBeenCalled();
  });

  it.each(['sync', 'async'] as const)('maps %s unexpected helper failure to a neutral terminal state', async (when) => {
    operation.mockImplementationOnce(() => {
      if (when === 'sync') throw privateError;
      return Promise.reject(privateError);
    });
    const { result, onSignedOut } = setup();
    act(() => { result.current.submit(); result.current.submit(); });
    expect(result.current.status).toBe('pending');
    await act(async () => {});
    expect(result.current).toEqual({ status: 'failed', submit: expect.any(Function) });
    act(result.current.submit);
    expect(operation).toHaveBeenCalledTimes(1);
    expect(onSignedOut).not.toHaveBeenCalled();
  });

  it('stays terminal when the current callback throws', async () => {
    operation.mockResolvedValueOnce('confirmed');
    const handoff = vi.fn<Callback>(() => { throw privateError; });
    const { result, backend } = setup(fakeBackend(), handoff);
    await act(async () => { result.current.submit(); });
    expect(handoff.mock.calls).toEqual([[backend, 'confirmed']]);
    expect(result.current.status).toBe('failed');
    act(result.current.submit);
    expect(operation).toHaveBeenCalledTimes(1);
  });

  it('does not clobber the new pending attempt when an old callback replaces scope and throws', async () => {
    const first = deferred();
    const second = deferred();
    operation.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const a = fakeBackend();
    const b = fakeBackend();
    const next = vi.fn<Callback>();
    const old = vi.fn<Callback>(() => {
      flushSync(() => hook.rerender({ backend: b, callback: next }));
      hook.result.current.submit();
      throw privateError;
    });
    const hook = setup(a, old);
    act(hook.result.current.submit);
    await act(async () => { first.resolve('confirmed'); });
    expect(old.mock.calls).toEqual([[a, 'confirmed']]);
    expect(hook.result.current.status).toBe('pending');
    act(hook.result.current.submit);
    expect(operation.mock.calls.map(([backend]) => backend)).toEqual([a, b]);
    await act(async () => { second.resolve('unconfirmed'); });
    expect(next.mock.calls).toEqual([[b, 'unconfirmed']]);
  });
});
