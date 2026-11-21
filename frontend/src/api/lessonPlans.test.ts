import { describe, expect, it, vi } from 'vitest';
import { createLessonPlanApi, type LessonPlanQuery } from './lessonPlans';
import { ApiTransportError, ERROR_MESSAGES, type ApiTransport } from './transport';

const PATH = '/api/v1/lesson-plans';
const OPTIONS = { method: 'GET', auth: 'required' } as const;
const CURSOR = 'v1.AAAAAAAAAAAAAAAAAAAAAQ';
const ITEM = {
  id: '00000000-0000-0000-0000-000000000001',
  title: '<b>Title is plain text</b>',
  target_concept_id: 'ffffffff-ffff-ffff-ffff-ffffffffffff',
};
const EMPTY = { items: [], next_cursor: null };

function makeApi(raw: unknown = EMPTY) {
  const request = vi.fn<ApiTransport['request']>().mockResolvedValue(raw);
  return { request, api: createLessonPlanApi({ request }) };
}

function errorMatches(code: 'configuration' | 'protocol') {
  return (error: unknown) => error instanceof ApiTransportError && error.code === code &&
    error.message === ERROR_MESSAGES[code] && error.status === null && !('cause' in error);
}

function forbiddenRead(): never {
  throw new Error('PRIVATE_TEST_CANARY');
}

describe('lesson-plan catalog adapter', () => {
  it('captures the original callable once with its receiver, without trusting its bind property', async () => {
    const original = vi.fn<ApiTransport['request']>().mockResolvedValue(EMPTY);
    const transport = { request: Object.defineProperty(original, 'bind', { get: forbiddenRead }) };
    const api = createLessonPlanApi(transport);
    transport.request = vi.fn<ApiTransport['request']>();
    await expect(api.listLessonPlans()).resolves.toEqual(EMPTY);
    expect(original.mock.calls).toEqual([[PATH, OPTIONS]]);
    expect(original.mock.contexts[0]).toBe(transport);
    expect(transport.request).not.toHaveBeenCalled();
  });

  it('sanitizes transport setup failures', () => {
    for (const invalid of [null, {}, { request: 1 }, { get request() { return forbiddenRead(); } }]) {
      expect(() => createLessonPlanApi(invalid as unknown as ApiTransport)).toThrow(expect.toSatisfy(errorMatches('configuration')));
    }
  });

  it('serializes only supplied options in fixed order and passes the signal untouched', async () => {
    const { request, api } = makeApi();
    const get = vi.fn(forbiddenRead);
    const signal = new Proxy(new AbortController().signal, { get });
    await api.listLessonPlans();
    await api.listLessonPlans({ limit: undefined, cursor: undefined });
    await api.listLessonPlans({ cursor: CURSOR, limit: 500 }, signal);
    await api.listLessonPlans(Object.setPrototypeOf({ limit: 1 }, null));
    expect(get).not.toHaveBeenCalled();
    expect(request.mock.calls).toHaveLength(4);
    expect(request.mock.calls.slice(0, 2)).toEqual([[PATH, OPTIONS], [PATH, OPTIONS]]);
    expect(request.mock.calls[2][0]).toBe(`${PATH}?limit=500&cursor=${CURSOR}`);
    const sent = request.mock.calls[2][1];
    expect(Object.keys(sent ?? {}).sort()).toEqual(['auth', 'method', 'signal']);
    expect(sent?.auth).toBe('required');
    expect(sent?.method).toBe('GET');
    expect(sent?.signal).toBe(signal);
    expect(request.mock.calls[3]).toEqual([`${PATH}?limit=1`, OPTIONS]);
  });

  it('passes all four canonical final characters through verbatim', async () => {
    const { request, api } = makeApi();
    for (const last of 'AQgw') {
      const cursor = CURSOR.slice(0, -1) + last;
      await api.listLessonPlans({ cursor });
      expect(request).toHaveBeenLastCalledWith(`${PATH}?cursor=${cursor}`, OPTIONS);
    }
  });

  it('rejects invalid queries before transport and does not call accessors', async () => {
    const { request, api } = makeApi();
    const get = vi.fn(forbiddenRead);
    const invalid = [null, [], { owner_id: ITEM.id }, { [Symbol()]: 1 }, Object.create({ limit: 1 }),
      Object.defineProperty({}, 'limit', { get }), { limit: 0 }, { limit: 501 }, { limit: true },
      { limit: 1.5 }, { cursor: CURSOR.slice(0, -1) + 'B' }, { cursor: CURSOR + '\n' },
      { cursor: CURSOR + '=' }, new Proxy({}, { ownKeys: forbiddenRead })];
    for (const query of invalid) {
      await expect(api.listLessonPlans(query as LessonPlanQuery)).rejects.toSatisfy(errorMatches('configuration'));
    }
    expect(get).not.toHaveBeenCalled();
    expect(request).not.toHaveBeenCalled();
  });

  it('preserves transport rejection identity', async () => {
    const { request, api } = makeApi();
    const failure = new ApiTransportError('unauthorized');
    request.mockRejectedValueOnce(failure);
    await expect(api.listLessonPlans()).rejects.toBe(failure);
  });

  it('copies exact wire fields, preserving empty titles and accepting null-prototype records', async () => {
    const item = Object.setPrototypeOf({ ...ITEM }, null);
    const raw = Object.setPrototypeOf({ items: [item, { ...ITEM, title: '' }], next_cursor: CURSOR }, null);
    const { api } = makeApi(raw);
    const result = await api.listLessonPlans({ limit: 2 });
    expect(result).toEqual({ items: [ITEM, { ...ITEM, title: '' }], next_cursor: CURSOR });
    expect(result).not.toBe(raw);
    expect(result.items).not.toBe(raw.items);
    expect(result.items[0]).not.toBe(item);
  });

  it('projects nested data descriptors without ordinary array or item reads', async () => {
    const get = vi.fn(forbiddenRead);
    const items = new Proxy([new Proxy(ITEM, { get })], { get });
    const { api } = makeApi({ items, next_cursor: null });
    await expect(api.listLessonPlans()).resolves.toEqual({ items: [ITEM], next_cursor: null });
    expect(get).not.toHaveBeenCalled();
  });

  it('rejects holes, accessors, extra keys and index descriptors missing from the key snapshot', async () => {
    const get = vi.fn(forbiddenRead);
    const hiddenIndex = new Proxy([ITEM], { ownKeys: () => ['length', 'substituted'] });
    const invalid = [new Array(1), Object.assign([ITEM], { extra: 0 }),
      Object.defineProperty([ITEM], '0', { get }), hiddenIndex, Object.setPrototypeOf([ITEM], null)];
    for (const items of invalid) {
      await expect(makeApi({ items, next_cursor: null }).api.listLessonPlans()).rejects.toSatisfy(errorMatches('protocol'));
    }
    expect(get).not.toHaveBeenCalled();
  });

  it('checks the default and explicit page sizes before visiting array keys', async () => {
    const ownKeys = vi.fn(forbiddenRead);
    const oversized = (length: number) => ({ items: new Proxy(new Array(length), { ownKeys }), next_cursor: null });
    await expect(makeApi(oversized(101)).api.listLessonPlans()).rejects.toSatisfy(errorMatches('protocol'));
    await expect(makeApi(oversized(2)).api.listLessonPlans({ limit: 1 })).rejects.toSatisfy(errorMatches('protocol'));
    expect(ownKeys).not.toHaveBeenCalled();
  });

  it('sanitizes malformed pages and items with no attached payload', async () => {
    const pages = [null, {}, { ...EMPTY, extra: 1 }, { ...EMPTY, next_cursor: CURSOR.slice(0, -1) + 'B' },
      ...[null, { ...ITEM, secret: 'PRIVATE_TEST_CANARY' }, { ...ITEM, id: 'bad' },
        { ...ITEM, target_concept_id: ITEM.target_concept_id.toUpperCase() }, { ...ITEM, title: 1 },
        new Proxy(ITEM, { getOwnPropertyDescriptor: forbiddenRead })]
        .map((item) => ({ items: [item], next_cursor: null }))];
    for (const page of pages) {
      await expect(makeApi(page).api.listLessonPlans()).rejects.toSatisfy(errorMatches('protocol'));
    }
  });
});
