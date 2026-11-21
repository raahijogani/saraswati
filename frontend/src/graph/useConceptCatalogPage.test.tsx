import { StrictMode } from 'react';
import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { GraphApi, GraphConceptPage } from '../api/graph';
import { useConceptCatalogPage, type ConceptCatalogPageState } from './useConceptCatalogPage';

type Api = Pick<GraphApi, 'listConcepts'>;
type Input = { api: Api | null; cursor: string | null };
const next = 'v1.AAAAAAAAAAAAAAAAAAAAAQ';
const first: GraphConceptPage = {
  items: [{ id: '00000000-0000-0000-0000-000000000001', title: 'First' }], next_cursor: next,
};
const empty: GraphConceptPage = { items: [], next_cursor: null };

function deferred() {
  let resolve!: (page: GraphConceptPage) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<GraphConceptPage>((fulfill, fail) => { resolve = fulfill; reject = fail; });
  return { promise, resolve, reject };
}

function renderCatalog(initialProps: Input, inspect?: (state: ConceptCatalogPageState) => void) {
  return renderHook<ConceptCatalogPageState, Input>(({ api, cursor }) => {
    const state = useConceptCatalogPage(api, cursor);
    inspect?.(state);
    return state;
  }, { initialProps });
}

describe('useConceptCatalogPage', () => {
  it('loads one page with exact query and receiver, never auto-follows a cursor, and keeps an empty page ready', async () => {
    const listConcepts = vi.fn<Api['listConcepts']>().mockResolvedValueOnce(first).mockResolvedValueOnce(empty);
    const api = { listConcepts };
    const { result, rerender } = renderCatalog({ api, cursor: null });
    expect(result.current).toEqual({ status: 'loading' });
    expect(listConcepts.mock.calls).toEqual([[{ limit: 50 }, expect.any(AbortSignal)]]);
    expect(listConcepts.mock.contexts[0]).toBe(api);
    await act(async () => {});
    const ready = result.current;
    expect(ready.status === 'ready' && ready.page).toBe(first);
    rerender({ api, cursor: null });
    expect(listConcepts).toHaveBeenCalledTimes(1);
    expect(result.current).toBe(ready);
    rerender({ api, cursor: next });
    expect(listConcepts.mock.calls[1]).toEqual([{ limit: 50, cursor: next }, expect.any(AbortSignal)]);
    await act(async () => {});
    expect(result.current).toEqual({ status: 'ready', page: empty });
  });

  it('makes the first page ready only for an adapter; removal masks and aborts work', async () => {
    const pending = deferred();
    const listConcepts = vi.fn<Api['listConcepts']>().mockReturnValue(pending.promise);
    const api = { listConcepts };
    const { result, rerender } = renderCatalog({ api: null, cursor: null });
    expect(result.current).toEqual({ status: 'unavailable' });
    rerender({ api, cursor: null });
    const signal = listConcepts.mock.calls[0][1];
    expect(signal?.aborted).toBe(false);
    rerender({ api: null, cursor: null });
    expect(signal?.aborted).toBe(true);
    expect(result.current).toEqual({ status: 'unavailable' });
    await act(async () => pending.resolve(first));
    expect(result.current).toEqual({ status: 'unavailable' });
  });

  it.each(['api', 'cursor'] as const)('masks stale results in the first render when only %s changes', async (field) => {
    const api: Api = { listConcepts: vi.fn().mockResolvedValue(first) };
    const initial = { api, cursor: null };
    const seen: ConceptCatalogPageState[] = [];
    const { result, rerender } = renderCatalog(initial, (state) => seen.push(state));
    await act(async () => {});
    expect(result.current).toEqual({ status: 'ready', page: first });
    seen.length = 0;
    rerender(field === 'api' ? { ...initial, api: { listConcepts: async () => empty } } : { ...initial, cursor: next });
    expect(seen[0]).toEqual({ status: 'loading' });
    await act(async () => {});
    expect(result.current.status).toBe('ready');
  });

  it.each(['resolve', 'reject'] as const)('ignores a late %s after the replacement page is ready', async (mode) => {
    const pending = deferred();
    const listConcepts = vi.fn<Api['listConcepts']>().mockReturnValueOnce(pending.promise).mockResolvedValueOnce(empty);
    const api = { listConcepts };
    const { result, rerender, unmount } = renderCatalog({ api, cursor: null });
    const old = listConcepts.mock.calls[0][1];
    rerender({ api, cursor: next });
    const replacement = listConcepts.mock.calls[1][1];
    expect(old?.aborted).toBe(true);
    expect(replacement?.aborted).toBe(false);
    expect(replacement).not.toBe(old);
    await act(async () => {});
    const ready = result.current;
    expect(ready).toEqual({ status: 'ready', page: empty });
    await act(async () => {
      if (mode === 'resolve') pending.resolve(first);
      else pending.reject(new Error('discarded diagnostic'));
    });
    expect(result.current).toBe(ready);
    unmount();
    expect(replacement?.aborted).toBe(true);
  });

  it.each(['async', 'sync'] as const)('returns only a fixed status on %s failure', async (mode) => {
    const error = new Error('private diagnostic');
    const api: Api = { listConcepts() {
      if (mode === 'sync') throw error;
      return Promise.reject(error);
    } };
    const { result } = renderCatalog({ api, cursor: null });
    await act(async () => {});
    expect(result.current).toEqual({ status: 'unavailable' });
  });

  it('discards a StrictMode synchronous failure and accepts the replayed request', async () => {
    const pending = deferred();
    const listConcepts = vi.fn<Api['listConcepts']>()
      .mockImplementationOnce(() => { throw new Error('discarded setup'); })
      .mockReturnValueOnce(pending.promise);
    const api = { listConcepts };
    const seen: ConceptCatalogPageState[] = [];
    const { result } = renderHook(() => {
      const state = useConceptCatalogPage(api, null);
      seen.push(state);
      return state;
    }, { wrapper: StrictMode });
    expect(listConcepts).toHaveBeenCalledTimes(2);
    expect(listConcepts.mock.calls[0][1]?.aborted).toBe(true);
    await act(async () => {});
    expect(result.current.status).toBe('loading');
    expect(seen.every(({ status }) => status === 'loading')).toBe(true);
    await act(async () => pending.resolve(first));
    expect(result.current).toEqual({ status: 'ready', page: first });
  });
});
