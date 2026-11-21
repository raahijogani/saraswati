import { StrictMode, useLayoutEffect } from 'react';
import { act, renderHook } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { LessonPlanSubgraph, LessonPlanSubgraphApi } from '../api/lessonPlanSubgraph';
import { useLessonPlanSubgraph } from './useLessonPlanSubgraph';

const PLAN_A = '11111111-1111-4111-8111-111111111111';
const PLAN_B = '22222222-2222-4222-8222-222222222222';
const TARGET_A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';

const sampleSubgraph = (planId = PLAN_A, title = 'Plan A'): LessonPlanSubgraph => ({
  plan: { id: planId, title, target_concept_id: TARGET_A },
  nodes: [{ id: TARGET_A, title: `${title} Target` }],
  edges: [],
  truncated: false,
});

function deferred() {
  let resolve!: (value: LessonPlanSubgraph) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<LessonPlanSubgraph>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

it('prioritizes no plan over no adapter and performs no request in either incomplete state', () => {
  const api = { getSubgraph: vi.fn<LessonPlanSubgraphApi['getSubgraph']>() };
  type Props = [Pick<LessonPlanSubgraphApi, 'getSubgraph'> | null, string | null];
  const { result, rerender } = renderHook((props: Props) => useLessonPlanSubgraph(...props), {
    initialProps: [null, null],
  });
  expect(result.current).toEqual({ status: 'unselected' });
  rerender([api, null]);
  expect(result.current).toEqual({ status: 'unselected' });
  rerender([null, PLAN_A]);
  expect(result.current).toEqual({ status: 'unavailable' });
  expect(api.getSubgraph).not.toHaveBeenCalled();
});

it('calls with exact args, receiver, and active signal; preserves subgraph identity across renders', async () => {
  const response = sampleSubgraph();
  const pending = deferred();
  const api = {
    getSubgraph: vi.fn<LessonPlanSubgraphApi['getSubgraph']>(function (this: unknown) {
      expect(this).toBe(api);
      return pending.promise;
    }),
  };
  const { result, rerender } = renderHook(() => useLessonPlanSubgraph(api, PLAN_A));
  expect(result.current).toEqual({ status: 'loading' });
  expect(api.getSubgraph.mock.calls).toEqual([[PLAN_A, undefined, expect.any(AbortSignal)]]);
  expect(api.getSubgraph.mock.calls[0][2]?.aborted).toBe(false);
  await act(async () => { pending.resolve(response); });
  expect(result.current).toEqual({ status: 'ready', subgraph: response });
  if (result.current.status !== 'ready') throw new Error('Expected ready');
  expect(result.current.subgraph).toBe(response);
  rerender();
  expect(api.getSubgraph).toHaveBeenCalledTimes(1);
});

it.each(['throw', 'reject'])('normalizes adapter %s to unavailable without exposing error', async (mode) => {
  const failure = new Error('private adapter error');
  const api = {
    getSubgraph: vi.fn<LessonPlanSubgraphApi['getSubgraph']>(() => {
      if (mode === 'throw') throw failure;
      return Promise.reject(failure);
    }),
  };
  const { result } = renderHook(() => useLessonPlanSubgraph(api, PLAN_A));
  await act(async () => {});
  expect(result.current).toEqual({ status: 'unavailable' });
});

it('ignores a synchronous failure from retired StrictMode effect and aborts on unmount', async () => {
  const pending = deferred();
  const api = {
    getSubgraph: vi.fn<LessonPlanSubgraphApi['getSubgraph']>(() => pending.promise)
      .mockImplementationOnce(() => { throw new Error('retired first effect'); }),
  };
  const { result, unmount } = renderHook(() => useLessonPlanSubgraph(api, PLAN_A), { wrapper: StrictMode });
  await act(async () => {});
  expect(api.getSubgraph).toHaveBeenCalledTimes(2);
  const [firstSignal, secondSignal] = api.getSubgraph.mock.calls.map((call) => call[2]);
  expect(firstSignal?.aborted).toBe(true);
  expect(secondSignal?.aborted).toBe(false);
  expect(result.current).toEqual({ status: 'loading' });
  const fresh = sampleSubgraph(PLAN_A, 'Recovered A');
  await act(async () => { pending.resolve(fresh); });
  expect(result.current).toEqual({ status: 'ready', subgraph: fresh });
  unmount();
  expect(secondSignal?.aborted).toBe(true);
});

it.each([
  { mode: 'selection', staleAction: 'resolve' },
  { mode: 'adapter', staleAction: 'reject' },
] as const)(
  'invalidates before effect replacement via layout snapshot on $mode ABA, ignoring stale $staleAction',
  async ({ mode, staleAction }) => {
    const oldReady = sampleSubgraph(PLAN_A, 'First A');
    const staleB = deferred();
    const currentA = deferred();
    const apiA = {
      getSubgraph: vi.fn<LessonPlanSubgraphApi['getSubgraph']>()
        .mockResolvedValueOnce(oldReady)
        .mockReturnValueOnce(mode === 'selection' ? staleB.promise : currentA.promise)
        .mockReturnValue(currentA.promise),
    };
    const apiB = { getSubgraph: vi.fn<LessonPlanSubgraphApi['getSubgraph']>(() => staleB.promise) };
    const a = { api: apiA, planId: PLAN_A };
    const b = mode === 'selection' ? { api: apiA, planId: PLAN_B } : { api: apiB, planId: PLAN_A };
    const layoutStatuses: string[] = [];
    const { result, rerender, unmount } = renderHook((props) => {
      const state = useLessonPlanSubgraph(props.api, props.planId);
      useLayoutEffect(() => { layoutStatuses.push(state.status); });
      return state;
    }, { initialProps: a });
    await act(async () => {});
    expect(result.current).toEqual({ status: 'ready', subgraph: oldReady });

    for (const props of [b, a]) {
      layoutStatuses.length = 0;
      rerender(props);
      expect(layoutStatuses[0]).toBe('loading');
    }

    const staleSignal = mode === 'selection' ? apiA.getSubgraph.mock.calls[1][2] : apiB.getSubgraph.mock.calls[0][2];
    expect(staleSignal?.aborted).toBe(true);

    const fresh = sampleSubgraph(PLAN_A, 'Newest A');
    await act(async () => {
      if (staleAction === 'resolve') {
        staleB.resolve(sampleSubgraph(PLAN_B, 'Old B'));
      } else {
        staleB.reject(new Error('retired adapter'));
      }
    });
    expect(result.current).toEqual({ status: 'loading' });

    await act(async () => { currentA.resolve(fresh); });
    expect(result.current).toEqual({ status: 'ready', subgraph: fresh });
    unmount();
    const calls = apiA.getSubgraph.mock.calls;
    expect(calls[calls.length - 1][2]?.aborted).toBe(true);
  },
);
