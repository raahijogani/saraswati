import { StrictMode } from 'react';
import { act, renderHook } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { LearnerApi, LearnerQualitative } from '../api/learner';
import { useLearnerDimensions } from './useLearnerDimensions';

const A = '11111111-1111-4111-8111-111111111111';
const B = '22222222-2222-4222-8222-222222222222';
const sample = (concept_id = A, description = 'Recognizes the definition'): LearnerQualitative => ({
  concept_id,
  dimensions: {
    recognition: { state: 'assessed', description },
    conceptual_intuition: { state: 'unknown', description: null },
    formal_derivation: { state: 'not_applicable', description: null },
    problem_solving: { state: 'unknown', description: null },
    retention: { state: 'unknown', description: null },
  },
});

function deferred() {
  let resolve!: (value: LearnerQualitative) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<LearnerQualitative>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

it('prioritizes no selection over no adapter and performs no request in either incomplete state', () => {
  const api = { getQualitative: vi.fn<LearnerApi['getQualitative']>() };
  type Props = [LearnerApi | null, string | null];
  const { result, rerender } = renderHook((props: Props) => useLearnerDimensions(...props), { initialProps: [null, null] });
  expect(result.current).toEqual({ status: 'unselected' });
  rerender([api, null]);
  expect(result.current).toEqual({ status: 'unselected' });
  rerender([null, A]);
  expect(result.current).toEqual({ status: 'unavailable' });
  expect(api.getQualitative).not.toHaveBeenCalled();
});

it('calls once for the stable pair with its receiver, exact ID and signal; preserves dimensions by identity', async () => {
  const response = sample();
  const pending = deferred();
  const api = {
    getQualitative: vi.fn<LearnerApi['getQualitative']>(function (this: LearnerApi) {
      expect(this).toBe(api);
      return pending.promise;
    }),
  };
  const { result, rerender } = renderHook(() => useLearnerDimensions(api, A));
  expect(result.current).toEqual({ status: 'loading' });
  expect(api.getQualitative.mock.calls).toEqual([[A, expect.any(AbortSignal)]]);
  expect(api.getQualitative.mock.calls[0][1]?.aborted).toBe(false);
  await act(async () => { pending.resolve(response); });
  expect(result.current).toEqual({ status: 'ready', dimensions: response.dimensions });
  if (result.current.status !== 'ready') throw new Error('Expected ready');
  expect(result.current.dimensions).toBe(response.dimensions);
  rerender();
  expect(api.getQualitative).toHaveBeenCalledTimes(1);
});

it.each(['throw', 'reject'])('normalizes adapter %s without diagnostics', async (mode) => {
  const failure = new Error('private adapter failure');
  const api = { getQualitative: vi.fn<LearnerApi['getQualitative']>(() => {
    if (mode === 'throw') throw failure;
    return Promise.reject(failure);
  }) };
  const { result } = renderHook(() => useLearnerDimensions(api, A));
  await act(async () => {});
  expect(result.current).toEqual({ status: 'unavailable' });
});

it('ignores a synchronous failure from the retired StrictMode run', async () => {
  const pending = deferred();
  const api = { getQualitative: vi.fn<LearnerApi['getQualitative']>(() => pending.promise)
    .mockImplementationOnce(() => { throw new Error('retired'); }) };
  const { result, unmount } = renderHook(() => useLearnerDimensions(api, A), { wrapper: StrictMode });
  await act(async () => {});
  expect(api.getQualitative).toHaveBeenCalledTimes(2);
  const [first, second] = api.getQualitative.mock.calls.map((call) => call[1]);
  expect(first?.aborted).toBe(true);
  expect(second?.aborted).toBe(false);
  expect(result.current).toEqual({ status: 'loading' });
  const fresh = sample();
  await act(async () => { pending.resolve(fresh); });
  expect(result.current).toEqual({ status: 'ready', dimensions: fresh.dimensions });
  unmount();
  expect(second?.aborted).toBe(true);
});

it.each(['selection', 'adapter'])('masks ready snapshots on %s ABA and ignores genuinely late settlement', async (mode) => {
  const oldReady = sample(A, 'First A');
  const staleB = deferred();
  const current = deferred();
  const apiA = { getQualitative: vi.fn<LearnerApi['getQualitative']>()
    .mockResolvedValueOnce(oldReady)
    .mockReturnValueOnce(mode === 'selection' ? staleB.promise : current.promise)
    .mockReturnValue(current.promise) };
  const apiB = { getQualitative: vi.fn<LearnerApi['getQualitative']>(() => staleB.promise) };
  const a = { api: apiA, id: A };
  const b = mode === 'selection' ? { api: apiA, id: B } : { api: apiB, id: A };
  const renders: string[] = [];
  const { result, rerender, unmount } = renderHook(({ api, id }) => {
    const state = useLearnerDimensions(api, id);
    renders.push(state.status);
    return state;
  }, { initialProps: a });
  await act(async () => {});
  expect(result.current).toEqual({ status: 'ready', dimensions: oldReady.dimensions });

  for (const props of [b, a]) {
    renders.length = 0;
    rerender(props);
    expect(renders[0]).toBe('loading');
  }
  const staleSignal = mode === 'selection' ? apiA.getQualitative.mock.calls[1][1] : apiB.getQualitative.mock.calls[0][1];
  expect(staleSignal?.aborted).toBe(true);
  const fresh = sample(A, 'Newest A');
  await act(async () => { current.resolve(fresh); });
  await act(async () => {
    if (mode === 'selection') staleB.resolve(sample(B, 'Old B'));
    else staleB.reject(new Error('retired adapter'));
  });
  expect(result.current).toEqual({ status: 'ready', dimensions: fresh.dimensions });
  const calls = apiA.getQualitative.mock.calls;
  unmount();
  expect(calls[calls.length - 1][1]?.aborted).toBe(true);
});
