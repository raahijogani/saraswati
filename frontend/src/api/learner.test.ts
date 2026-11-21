import { expect, it, vi } from 'vitest';
import { createLearnerApi, type LearnerQualitative } from './learner';
import { ApiTransportError, ERROR_MESSAGES, type ApiTransport } from './transport';

const id = '123e4567-e89b-12d3-a456-426614174000';
const path = `/api/v1/graph/concepts/${id}/learner`;
const payload = (): LearnerQualitative => ({
  concept_id: id,
  dimensions: {
    recognition: { state: 'not_applicable', description: ' legacy text\t' },
    conceptual_intuition: { state: 'assessed', description: '  actual reasoning  ' },
    formal_derivation: { state: 'unknown', description: null },
    problem_solving: { state: 'unknown', description: '' },
    retention: { state: 'assessed', description: '\ufeff' },
  },
});

function mock(raw: unknown = payload()) {
  const request = vi.fn<ApiTransport['request']>().mockResolvedValue(raw);
  return { request, api: createLearnerApi({ request }) };
}

it('binds the receiver and projects a fresh five-dimension response from one exact authenticated GET', async () => {
  const raw = payload();
  const transport = {
    request: vi.fn<ApiTransport['request']>(async function (this: ApiTransport) {
      expect(this).toBe(transport);
      return raw;
    }),
  };
  const result = await createLearnerApi(transport).getQualitative(id);
  expect(transport.request.mock.calls).toEqual([[path, { method: 'GET', auth: 'required' }]]);
  expect(result).toEqual(raw);
  expect(result).not.toBe(raw);
  expect(result.dimensions).not.toBe(raw.dimensions);
  for (const key of Object.keys(raw.dimensions) as (keyof LearnerQualitative['dimensions'])[]) {
    expect(result.dimensions[key]).not.toBe(raw.dimensions[key]);
  }
});

it('forwards the exact optional signal without inspecting it', async () => {
  const signal = new Proxy(new AbortController().signal, {
    get() { throw new Error('signal inspected'); },
  });
  const { request, api } = mock();
  await api.getQualitative(id, signal);
  expect(request.mock.calls).toHaveLength(1);
  const [actualPath, options] = request.mock.calls[0];
  expect(actualPath).toBe(path);
  expect(Object.keys(options!).sort()).toEqual(['auth', 'method', 'signal']);
  expect(options?.signal).toBe(signal);
});

it('rejects malformed identifiers before requesting', async () => {
  const { request, api } = mock();
  for (const invalid of [null, {}, id.toUpperCase(), ` ${id}`, `${id}\n`, '../learner', id.slice(1)]) {
    await expect(api.getQualitative(invalid as string)).rejects.toMatchObject({ code: 'configuration' });
  }
  expect(request).not.toHaveBeenCalled();
});

it('redacts missing and throwing transport methods', () => {
  for (const transport of [null, {}, { get request(): ApiTransport['request'] { throw new Error('PRIVATE TRANSPORT ERROR'); } }]) {
    let failure: unknown;
    try {
      createLearnerApi(transport as ApiTransport);
    } catch (error) {
      failure = error;
    }
    expect(failure).toBeInstanceOf(ApiTransportError);
    expect(failure).toMatchObject({ code: 'configuration', message: ERROR_MESSAGES.configuration });
    expect(failure).not.toHaveProperty('cause');
  }
});

it('does not reinterpret transport failures', async () => {
  const { request, api } = mock();
  for (const error of [new ApiTransportError('unauthorized', 401), new Error('transport failure')]) {
    request.mockRejectedValueOnce(error);
    await expect(api.getQualitative(id)).rejects.toBe(error);
  }
});

const invalidRecord = [
  ['mismatched ID', (raw) => ({ ...raw, concept_id: '11111111-1111-4111-8111-111111111111' })],
  ['outer symbol', (raw) => ({ ...raw, [Symbol()]: 'extra' })],
  ['array record', (raw) => Object.assign([], raw)],
  ['foreign prototype', (raw) => Object.assign(Object.create({ unexpected: null }), raw)],
  ['missing dimension', (raw) => ({ ...raw, dimensions: { recognition: raw.dimensions.recognition } })],
  ['extra dimension', (raw) => ({ ...raw, dimensions: { ...raw.dimensions, ability: null } })],
  ['extra field', (raw) => ({ ...raw, dimensions: { ...raw.dimensions, recognition: { ...raw.dimensions.recognition, score: 1 } } })],
  ['missing description', (raw) => ({ ...raw, dimensions: { ...raw.dimensions, recognition: { state: 'unknown' } } })],
  ['invalid state', (raw) => ({ ...raw, dimensions: { ...raw.dimensions, retention: { state: false, description: null } } })],
  ['invalid description', (raw) => ({ ...raw, dimensions: { ...raw.dimensions, recognition: { state: 'unknown', description: 0 } } })],
] satisfies Array<[string, (raw: LearnerQualitative) => unknown]>;

it.each(invalidRecord)('rejects %s as a protocol error', async (_name, invalid) => {
  const { api } = mock(invalid(payload()));
  await expect(api.getQualitative(id)).rejects.toMatchObject({ code: 'protocol', message: ERROR_MESSAGES.protocol });
});

it.each([null, '', '\u001c\u001d\u001e\u001f', '\x85\u200a \xa0', '\r\n\t'])('rejects blank assessed description %j', async (description) => {
  const raw = payload();
  raw.dimensions.retention.description = description;
  await expect(mock(raw).api.getQualitative(id)).rejects.toMatchObject({ code: 'protocol' });
});

it('accepts null prototypes and avoids Get on the raw records', async () => {
  const expected = payload();
  const value = payload();
  const forbidGet = vi.fn(() => { throw new Error('raw field read'); });
  value.dimensions.retention = new Proxy(Object.setPrototypeOf(value.dimensions.retention, null), { get: forbidGet });
  value.dimensions = new Proxy(Object.setPrototypeOf(value.dimensions, null), { get: forbidGet });
  const raw = new Proxy(Object.setPrototypeOf(value, null), {
    // Promise resolution is entitled to inspect then; the parser never uses Get.
    get: (_target, key) => key === 'then' ? undefined : forbidGet(),
  });
  await expect(mock(raw).api.getQualitative(id)).resolves.toEqual(expected);
  expect(forbidGet).not.toHaveBeenCalled();
});

it('rejects an accessor without running it or accepting an inherited value', async () => {
  const raw = payload();
  const getter = vi.fn(() => 'hidden field');
  Object.defineProperty(raw.dimensions.recognition, 'description', { get: getter });
  await expect(mock(raw).api.getQualitative(id)).rejects.toMatchObject({ code: 'protocol' });
  expect(getter).not.toHaveBeenCalled();
});

it.each(['getPrototypeOf', 'ownKeys', 'getOwnPropertyDescriptor'] as const)(
  'redacts a throwing %s trap', async (trap) => {
    const raw = payload();
    raw.dimensions = new Proxy(raw.dimensions, { [trap]() { throw new Error('PRIVATE PROXY ERROR'); } });
    const result = mock(raw).api.getQualitative(id);
    await expect(result).rejects.toBeInstanceOf(ApiTransportError);
    await expect(result).rejects.toMatchObject({ code: 'protocol', message: ERROR_MESSAGES.protocol });
    await expect(result).rejects.not.toHaveProperty('cause');
  },
);
