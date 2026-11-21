import { StrictMode } from 'react';
import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { GraphNeighborhood, GraphNeighborhoodApi, GraphNeighborhoodQuery } from '../api/graphNeighborhood';
import { useGraphNeighborhood, type GraphNeighborhoodState } from './useGraphNeighborhood';

type Api = Pick<GraphNeighborhoodApi, 'getNeighborhood'>;
const rootA = '11111111-1111-4111-8111-111111111111';
const rootB = '22222222-2222-4222-8222-222222222222';
const first: GraphNeighborhood = { nodes: [{ id: rootA, title: 'First' }], edges: [], truncated: true };
const second: GraphNeighborhood = { nodes: [{ id: rootB, title: 'Second' }], edges: [], truncated: false };

function deferred() {
  let resolve!: (value: GraphNeighborhood) => void;
  const promise = new Promise<GraphNeighborhood>((fulfill) => { resolve = fulfill; });
  return { promise, resolve };
}

describe('useGraphNeighborhood', () => {
  it('prioritizes unselected and avoids requests without both a root and an adapter', () => {
    const getNeighborhood = vi.fn<Api['getNeighborhood']>();
    const api = { getNeighborhood };
    const { result, rerender } = renderHook<GraphNeighborhoodState, { client: Api | null; root: string | null }>(
      ({ client, root }) => useGraphNeighborhood(client, root),
      { initialProps: { client: null, root: null } },
    );
    expect(result.current).toEqual({ status: 'unselected' });
    rerender({ client: api, root: null });
    expect(result.current).toEqual({ status: 'unselected' });
    rerender({ client: null, root: rootA });
    expect(result.current).toEqual({ status: 'unavailable' });
    expect(getNeighborhood).not.toHaveBeenCalled();
  });

  it('passes the exact query and receiver, preserves the ready payload, and does not refetch unchanged input', async () => {
    const pending = deferred();
    const getNeighborhood = vi.fn<Api['getNeighborhood']>().mockReturnValue(pending.promise);
    const api = { getNeighborhood };
    const query: GraphNeighborhoodQuery = Object.freeze({ direction: 'predecessors', max_depth: 3 });
    const { result, rerender } = renderHook(() => useGraphNeighborhood(api, rootA, query));
    expect(result.current).toEqual({ status: 'loading' });
    expect(getNeighborhood.mock.contexts[0]).toBe(api);
    expect(getNeighborhood.mock.calls).toEqual([[rootA, query, expect.any(AbortSignal)]]);
    expect(getNeighborhood.mock.calls[0][1]).toBe(query);
    expect(getNeighborhood.mock.calls[0][2]?.aborted).toBe(false);
    await act(async () => pending.resolve(first));
    const ready = result.current;
    expect(ready.status).toBe('ready');
    expect(ready.status === 'ready' && ready.neighborhood).toBe(first);
    rerender();
    expect(result.current).toBe(ready);
    expect(getNeighborhood).toHaveBeenCalledTimes(1);
  });

  it.each(['root', 'query', 'api'] as const)('masks stale data in the first render after changing %s', async (field) => {
    const api: Api = { getNeighborhood: vi.fn().mockResolvedValue(first) };
    const renders: GraphNeighborhoodState[] = [];
    const initialProps = { api, root: rootA, query: { max_depth: 1 } };
    const { result, rerender } = renderHook((props) => {
      const state = useGraphNeighborhood(props.api, props.root, props.query);
      renders.push(state);
      return state;
    }, { initialProps });
    await act(async () => {});
    expect(result.current.status).toBe('ready');
    renders.length = 0;
    rerender({ ...initialProps, [field]: {
      root: rootB,
      query: { max_depth: 2 },
      api: { getNeighborhood: vi.fn().mockResolvedValue(second) },
    }[field] });
    expect(renders[0]).toEqual({ status: 'loading' });
    await act(async () => {});
    expect(result.current.status).toBe('ready');
  });

  it('aborts replacement work and ignores a late result even after the new one is ready', async () => {
    const oldRequest = deferred();
    const newRequest = deferred();
    const getNeighborhood = vi.fn<Api['getNeighborhood']>()
      .mockReturnValueOnce(oldRequest.promise).mockReturnValueOnce(newRequest.promise);
    const api = { getNeighborhood };
    const { result, rerender, unmount } = renderHook((root) => useGraphNeighborhood(api, root), { initialProps: rootA });
    const oldSignal = getNeighborhood.mock.calls[0][2];
    expect(oldSignal?.aborted).toBe(false);
    rerender(rootB);
    const newSignal = getNeighborhood.mock.calls[1][2];
    expect(oldSignal?.aborted).toBe(true);
    expect(newSignal).not.toBe(oldSignal);
    expect(newSignal?.aborted).toBe(false);
    await act(async () => newRequest.resolve(second));
    const ready = result.current;
    expect(ready).toEqual({ status: 'ready', neighborhood: second });
    await act(async () => oldRequest.resolve(first));
    expect(result.current).toBe(ready);
    unmount();
    expect(newSignal?.aborted).toBe(true);
  });

  it.each(['async', 'sync'] as const)('returns only the fixed unavailable state for %s failure', async (mode) => {
    const getNeighborhood = () => {
      const error = new Error('private diagnostic');
      if (mode === 'sync') throw error;
      return Promise.reject(error);
    };
    const api = { getNeighborhood };
    const { result } = renderHook(() => useGraphNeighborhood(api, rootA));
    await act(async () => {});
    expect(result.current).toEqual({ status: 'unavailable' });
  });

  it('discards the first synchronous StrictMode failure while the replay is pending', async () => {
    const pending = deferred();
    const getNeighborhood = vi.fn<Api['getNeighborhood']>()
      .mockImplementationOnce(() => { throw new Error('discarded setup'); })
      .mockReturnValueOnce(pending.promise);
    const api = { getNeighborhood };
    const renders: GraphNeighborhoodState[] = [];
    const { result, unmount } = renderHook(() => {
      const state = useGraphNeighborhood(api, rootA);
      renders.push(state);
      return state;
    }, { wrapper: StrictMode });
    expect(getNeighborhood).toHaveBeenCalledTimes(2);
    const [firstSignal, replaySignal] = getNeighborhood.mock.calls.map((call) => call[2]);
    expect(firstSignal?.aborted).toBe(true);
    expect(replaySignal?.aborted).toBe(false);
    await act(async () => {});
    expect(result.current.status).toBe('loading');
    expect(renders.every(({ status }) => status === 'loading')).toBe(true);
    await act(async () => pending.resolve(first));
    expect(result.current).toEqual({ status: 'ready', neighborhood: first });
    unmount();
    expect(replaySignal?.aborted).toBe(true);
  });
});
