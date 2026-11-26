import { describe, expect, it, vi } from 'vitest';
import { decodeNativeBackendError, decodeNativeBackendReply } from './nativeReply';
import { ApiTransportError } from './transport';

describe('decodeNativeBackendReply', () => {
  it('rejects an array even when its envelope fields look like a record', () => {
    const target = Object.assign(Object.setPrototypeOf([], null), { kind: 'no_content' });
    // The array length is nonconfigurable, so it must remain in ownKeys.
    // Verify the record check rejects the array before consulting its key trap.
    const ownKeys = vi.fn(() => ['length', 'kind']);
    const reply = new Proxy(target, { ownKeys });
    expect(() => decodeNativeBackendReply(reply)).toThrow(ApiTransportError);
    expect(ownKeys).not.toHaveBeenCalled();
  });

  it('uses a single key snapshot and one own descriptor per envelope field', () => {
    const value = { marker: true };
    const ownKeys = vi.fn(Reflect.ownKeys);
    const getOwnPropertyDescriptor = vi.fn(Reflect.getOwnPropertyDescriptor);
    const get = vi.fn(() => { throw new Error('Unexpected property read'); });
    const reply = new Proxy({ value, kind: 'json' }, { ownKeys, getOwnPropertyDescriptor, get });
    expect(decodeNativeBackendReply(reply)).toBe(value);
    expect(ownKeys).toHaveBeenCalledTimes(1);
    expect(getOwnPropertyDescriptor.mock.calls.map(([, key]) => key).sort()).toEqual(['kind', 'value']);
    expect(get).not.toHaveBeenCalled();
  });
  it('decodes real success envelopes with plain records', () => {
    const data = { conceptId: 'c1', label: 'Math', tags: ['stem'] };
    expect(decodeNativeBackendReply({ kind: 'json', value: data })).toBe(data);
    expect(decodeNativeBackendReply({ kind: 'json', value: 'a string' })).toBe('a string');
    expect(decodeNativeBackendReply({ kind: 'json', value: [1, 2, 3] })).toEqual([1, 2, 3]);
    expect(decodeNativeBackendReply({ kind: 'json', value: 42 })).toBe(42);
    expect(decodeNativeBackendReply({ kind: 'json', value: true })).toBe(true);
    expect(decodeNativeBackendReply({ kind: 'json', value: false })).toBe(false);
    expect(decodeNativeBackendReply({ kind: 'json', value: 0 })).toBe(0);
    expect(decodeNativeBackendReply({ kind: 'json', value: '' })).toBe('');
    expect(decodeNativeBackendReply({ value: 'swapped_keys', kind: 'json' })).toBe('swapped_keys');
  });

  it('decodes bounded document bytes into a copied Uint8Array', () => {
    const wireBytes = [0, 1, 127, 255];
    const decoded = decodeNativeBackendReply({
      kind: 'bytes',
      content_type: 'application/pdf',
      bytes: wireBytes,
    }) as { content_type: string; bytes: Uint8Array };

    expect(decoded.content_type).toBe('application/pdf');
    expect(decoded.bytes).toBeInstanceOf(Uint8Array);
    expect(Array.from(decoded.bytes)).toEqual(wireBytes);
    expect(decoded.bytes).not.toBe(wireBytes);
    wireBytes[0] = 99;
    expect(decoded.bytes[0]).toBe(0);
  });

  it('rejects malformed or oversized document byte envelopes without leaking data', () => {
    const oversized = new Array(1_048_577);
    const getter = vi.fn(() => 1);
    const accessorBytes = [1];
    Object.defineProperty(accessorBytes, '0', { get: getter });
    const extraBytes = Object.assign([1], { extra: true });
    const sparseBytes = new Array(1);
    const malformed = [
      { kind: 'bytes', content_type: 'application/octet-stream', bytes: [1] },
      { kind: 'bytes', content_type: 'Application/PDF', bytes: [1] },
      { kind: 'bytes', content_type: 'text/plain; charset=utf-8', bytes: [1] },
      { kind: 'bytes', content_type: 'text/plain', bytes: [] },
      { kind: 'bytes', content_type: 'text/plain', bytes: oversized },
      { kind: 'bytes', content_type: 'text/plain', bytes: [1, -1] },
      { kind: 'bytes', content_type: 'text/plain', bytes: [1, 256] },
      { kind: 'bytes', content_type: 'text/plain', bytes: [1.5] },
      { kind: 'bytes', content_type: 'text/plain', bytes: ['1'] },
      { kind: 'bytes', content_type: 'text/plain', bytes: sparseBytes },
      { kind: 'bytes', content_type: 'text/plain', bytes: accessorBytes },
      { kind: 'bytes', content_type: 'text/plain', bytes: extraBytes },
      { kind: 'bytes', content_type: 'text/plain', bytes: new Uint8Array([1]) },
      { kind: 'bytes', content_type: 'text/plain', bytes: [1], extra: true },
      { kind: 'bytes', content_type: 'text/plain', bytes: Object.assign([1], { [Symbol('extra')]: 2 }) },
    ];

    for (const reply of malformed) {
      try {
        decodeNativeBackendReply(reply);
        expect.unreachable('expected protocol error');
      } catch (error) {
        expect(error).toBeInstanceOf(ApiTransportError);
        expect((error as ApiTransportError).code).toBe('protocol');
        expect((error as Error).message).toBe('Protocol error');
        expect(JSON.stringify(error)).not.toContain('CANARY');
      }
    }
    expect(getter).not.toHaveBeenCalled();
  });

  it('differentiates JSON null from no_content and rejects undefined value', () => {
    expect(decodeNativeBackendReply({ kind: 'json', value: null })).toBeNull();
    expect(decodeNativeBackendReply({ kind: 'no_content' })).toBeUndefined();

    expect(() => decodeNativeBackendReply({ kind: 'json', value: undefined })).toThrow(
      ApiTransportError
    );
    expect(() => decodeNativeBackendReply({ kind: 'no_content', value: null })).toThrow(
      ApiTransportError
    );
    expect(() => decodeNativeBackendReply({ kind: 'no_content', value: undefined })).toThrow(
      ApiTransportError
    );
    expect(() => decodeNativeBackendReply({ kind: 'no_content', value: 123 })).toThrow(
      ApiTransportError
    );
  });

  it('preserves exact nested reference unchanged without deep inspection', () => {
    const nested = { a: { b: [1, 2] } };
    const res = decodeNativeBackendReply({ kind: 'json', value: nested });
    expect(res).toBe(nested);

    const nestedTrap = vi.fn();
    const nestedProxy = new Proxy({ key: 'val' }, {
      get(target, prop, receiver) {
        nestedTrap(prop);
        return Reflect.get(target, prop, receiver);
      },
    });
    const returned = decodeNativeBackendReply({ kind: 'json', value: nestedProxy });
    expect(returned).toBe(nestedProxy);
    expect(nestedTrap).not.toHaveBeenCalled();
  });

  it('accepts null-prototype objects', () => {
    const nullProtoJson = Object.assign(Object.create(null), { kind: 'json', value: { x: 1 } });
    expect(decodeNativeBackendReply(nullProtoJson)).toEqual({ x: 1 });

    const nullProtoNoContent = Object.assign(Object.create(null), { kind: 'no_content' });
    expect(decodeNativeBackendReply(nullProtoNoContent)).toBeUndefined();
  });

  it('rejects foreign prototypes, arrays, functions, and primitives', () => {
    const badCases = [
      null,
      undefined,
      'hello',
      123,
      true,
      Symbol('test'),
      [{ kind: 'json', value: 1 }],
      new (class Custom {
        kind = 'no_content';
      })(),
      new Error('foreign'),
      () => ({ kind: 'no_content' }),
    ];

    for (const val of badCases) {
      expect(() => decodeNativeBackendReply(val)).toThrow(ApiTransportError);
      try {
        decodeNativeBackendReply(val);
      } catch (err) {
        expect(err).toBeInstanceOf(ApiTransportError);
        expect((err as ApiTransportError).code).toBe('protocol');
        expect((err as ApiTransportError).status).toBeNull();
        expect((err as ApiTransportError).retryAfterSeconds).toBeNull();
      }
    }
  });

  it('rejects missing, extra, and symbol fields', () => {
    expect(() => decodeNativeBackendReply({})).toThrow(ApiTransportError);
    expect(() => decodeNativeBackendReply({ kind: 'json' })).toThrow(ApiTransportError);
    expect(() => decodeNativeBackendReply({ value: 123 })).toThrow(ApiTransportError);
    expect(() => decodeNativeBackendReply({ kind: 'json', value: 1, extra: 2 })).toThrow(
      ApiTransportError
    );
    expect(() =>
      decodeNativeBackendReply({ [Symbol('sym')]: 'leak', kind: 'json', value: 1 })
    ).toThrow(ApiTransportError);
    expect(() =>
      decodeNativeBackendReply({ [Symbol('sym')]: 'leak', kind: 'no_content' })
    ).toThrow(ApiTransportError);
    expect(() => decodeNativeBackendReply({ kind: 'unknown', value: 1 })).toThrow(
      ApiTransportError
    );
  });

  it('rejects accessors without invoking getters or proxy get traps', () => {
    const kindGetter = vi.fn();
    const kindAccessor = {
      get kind() {
        kindGetter();
        return 'json';
      },
      value: 42,
    };
    expect(() => decodeNativeBackendReply(kindAccessor)).toThrow(ApiTransportError);
    expect(kindGetter).not.toHaveBeenCalled();

    const valGetter = vi.fn();
    const valAccessor = {
      kind: 'json',
      get value() {
        valGetter();
        return 42;
      },
    };
    expect(() => decodeNativeBackendReply(valAccessor)).toThrow(ApiTransportError);
    expect(valGetter).not.toHaveBeenCalled();

    const proxyGetTrap = vi.fn();
    const proxyReply = new Proxy({ kind: 'json', value: 99 }, {
      get(target, prop, receiver) {
        proxyGetTrap(prop);
        return Reflect.get(target, prop, receiver);
      },
    });
    expect(decodeNativeBackendReply(proxyReply)).toBe(99);
    expect(proxyGetTrap).not.toHaveBeenCalled();
  });

  it('guards throwing proxy traps and attaches no cause or canary leak', () => {
    const throwingOwnKeys = new Proxy({}, {
      ownKeys() {
        throw new Error('CANARY_SECRET_OWNKEYS');
      },
    });
    expect(() => decodeNativeBackendReply(throwingOwnKeys)).toThrow(ApiTransportError);
    try {
      decodeNativeBackendReply(throwingOwnKeys);
    } catch (err) {
      expect((err as any).cause).toBeUndefined();
      expect(JSON.stringify(err)).not.toContain('CANARY_SECRET');
    }

    const throwingProto = new Proxy({}, {
      getPrototypeOf() {
        throw new Error('CANARY_SECRET_PROTO');
      },
    });
    expect(() => decodeNativeBackendReply(throwingProto)).toThrow(ApiTransportError);

    const throwingDesc = new Proxy({ kind: 'json', value: 1 }, {
      getOwnPropertyDescriptor() {
        throw new Error('CANARY_SECRET_DESC');
      },
    });
    expect(() => decodeNativeBackendReply(throwingDesc)).toThrow(ApiTransportError);
  });
});

describe('decodeNativeBackendError', () => {
  it('maps all accepted valid IPC error shapes accurately', () => {
    const invalidReq = decodeNativeBackendError({
      code: 'invalid_request',
      status: null,
      retry_after_seconds: null,
    });
    expect(invalidReq.code).toBe('configuration');
    expect(invalidReq.status).toBeNull();
    expect(invalidReq.retryAfterSeconds).toBeNull();

    const clientUnavail = decodeNativeBackendError({
      code: 'client_unavailable',
      status: null,
      retry_after_seconds: null,
    });
    expect(clientUnavail.code).toBe('unavailable');
    expect(clientUnavail.status).toBeNull();
    expect(clientUnavail.retryAfterSeconds).toBeNull();

    for (const code of ['network', 'timeout', 'protocol'] as const) {
      const err = decodeNativeBackendError({
        code,
        status: null,
        retry_after_seconds: null,
      });
      expect(err.code).toBe(code);
      expect(err.status).toBeNull();
      expect(err.retryAfterSeconds).toBeNull();
    }

    const unauth = decodeNativeBackendError({
      code: 'unauthorized',
      status: 401,
      retry_after_seconds: null,
    });
    expect(unauth.code).toBe('unauthorized');
    expect(unauth.status).toBe(401);
    expect(unauth.retryAfterSeconds).toBeNull();

    const rateLimitedNull = decodeNativeBackendError({
      code: 'rate_limited',
      status: 429,
      retry_after_seconds: null,
    });
    expect(rateLimitedNull.code).toBe('rate_limited');
    expect(rateLimitedNull.status).toBe(429);
    expect(rateLimitedNull.retryAfterSeconds).toBeNull();

    const rateLimitedLow = decodeNativeBackendError({
      code: 'rate_limited',
      status: 429,
      retry_after_seconds: 1,
    });
    expect(rateLimitedLow.code).toBe('rate_limited');
    expect(rateLimitedLow.status).toBe(429);
    expect(rateLimitedLow.retryAfterSeconds).toBe(1);

    const rateLimitedHigh = decodeNativeBackendError({
      code: 'rate_limited',
      status: 429,
      retry_after_seconds: 3600,
    });
    expect(rateLimitedHigh.code).toBe('rate_limited');
    expect(rateLimitedHigh.status).toBe(429);
    expect(rateLimitedHigh.retryAfterSeconds).toBe(3600);

    const rateLimitedMid = decodeNativeBackendError({
      code: 'rate_limited',
      status: 429,
      retry_after_seconds: 120,
    });
    expect(rateLimitedMid.code).toBe('rate_limited');
    expect(rateLimitedMid.status).toBe(429);
    expect(rateLimitedMid.retryAfterSeconds).toBe(120);

    const unavail = decodeNativeBackendError({
      code: 'unavailable',
      status: 503,
      retry_after_seconds: null,
    });
    expect(unavail.code).toBe('unavailable');
    expect(unavail.status).toBe(503);
    expect(unavail.retryAfterSeconds).toBeNull();

    const httpValidCodes = [100, 199, 301, 302, 400, 403, 404, 500, 502, 504, 599];
    for (const status of httpValidCodes) {
      const err = decodeNativeBackendError({
        code: 'http_status',
        status,
        retry_after_seconds: null,
      });
      expect(err.code).toBe('http');
      expect(err.status).toBe(status);
      expect(err.retryAfterSeconds).toBeNull();
    }
  });

  it('accepts null prototype for error record', () => {
    const nullProto = Object.assign(Object.create(null), {
      code: 'network',
      status: null,
      retry_after_seconds: null,
    });
    const err = decodeNativeBackendError(nullProto);
    expect(err.code).toBe('network');
  });

  it('falls back to protocol on rate_limited retry bounds violations', () => {
    const invalidRetries = [0, -1, 3601, 10000, 1.5, '60', true, undefined, {}];
    for (const retry of invalidRetries) {
      const err = decodeNativeBackendError({
        code: 'rate_limited',
        status: 429,
        retry_after_seconds: retry,
      });
      expect(err.code).toBe('protocol');
      expect(err.status).toBeNull();
      expect(err.retryAfterSeconds).toBeNull();
    }
  });

  it('falls back to protocol on http_status exclusions and invalid ranges', () => {
    const excludedOrInvalid = [
      99,
      600,
      200,
      201,
      204,
      299,
      401,
      429,
      503,
      404.5,
      '404',
      null,
      undefined,
    ];

    for (const status of excludedOrInvalid) {
      const err = decodeNativeBackendError({
        code: 'http_status',
        status,
        retry_after_seconds: null,
      });
      expect(err.code).toBe('protocol');
      expect(err.status).toBeNull();
      expect(err.retryAfterSeconds).toBeNull();
    }

    const withRetry = decodeNativeBackendError({
      code: 'http_status',
      status: 404,
      retry_after_seconds: 60,
    });
    expect(withRetry.code).toBe('protocol');
    expect(withRetry.status).toBeNull();
  });

  it('falls back to protocol on mismatched metadata or unknown codes', () => {
    const mismatched = [
      { code: 'invalid_request', status: 400, retry_after_seconds: null },
      { code: 'client_unavailable', status: 503, retry_after_seconds: null },
      { code: 'network', status: 500, retry_after_seconds: null },
      { code: 'timeout', status: 504, retry_after_seconds: null },
      { code: 'protocol', status: 500, retry_after_seconds: null },
      { code: 'unauthorized', status: 403, retry_after_seconds: null },
      { code: 'unauthorized', status: null, retry_after_seconds: null },
      { code: 'unauthorized', status: 401, retry_after_seconds: 30 },
      { code: 'unavailable', status: null, retry_after_seconds: null },
      { code: 'unavailable', status: 500, retry_after_seconds: null },
      { code: 'unavailable', status: 503, retry_after_seconds: 10 },
      { code: 'rate_limited', status: 400, retry_after_seconds: 30 },
      { code: 'unknown_code', status: null, retry_after_seconds: null },
    ];

    for (const payload of mismatched) {
      const err = decodeNativeBackendError(payload);
      expect(err.code).toBe('protocol');
      expect(err.status).toBeNull();
      expect(err.retryAfterSeconds).toBeNull();
    }
  });

  it('falls back to protocol on missing, extra, or symbol fields', () => {
    const malformed = [
      {},
      { code: 'network' },
      { code: 'network', status: null },
      { code: 'network', retry_after_seconds: null },
      { code: 'network', status: null, retry_after_seconds: null, extra: true },
      { [Symbol('sym')]: 'canary', code: 'network', status: null, retry_after_seconds: null },
    ];

    for (const payload of malformed) {
      const err = decodeNativeBackendError(payload);
      expect(err.code).toBe('protocol');
      expect(err.status).toBeNull();
      expect(err.retryAfterSeconds).toBeNull();
    }
  });

  it('never throws on foreign exceptions, strings, or classes, and never leaks canary', () => {
    const foreign = [
      new Error('CANARY_ERROR_MSG'),
      'string failure',
      12345,
      null,
      undefined,
      false,
      Symbol('err'),
      [{ code: 'network', status: null, retry_after_seconds: null }],
      new (class CustomErr {
        code = 'network';
        status = null;
        retry_after_seconds = null;
      })(),
    ];

    for (const item of foreign) {
      expect(() => decodeNativeBackendError(item)).not.toThrow();
      const err = decodeNativeBackendError(item);
      expect(err).toBeInstanceOf(ApiTransportError);
      expect(err.code).toBe('protocol');
      expect(err.status).toBeNull();
      expect(err.retryAfterSeconds).toBeNull();
      expect((err as any).cause).toBeUndefined();
      expect((err as any).raw).toBeUndefined();
      expect(JSON.stringify(err)).not.toContain('CANARY');
    }
  });

  it('rejects accessors without invoking getters or proxy get traps', () => {
    const codeGetter = vi.fn();
    const codeAccessor = {
      get code() {
        codeGetter();
        return 'network';
      },
      status: null,
      retry_after_seconds: null,
    };
    expect(decodeNativeBackendError(codeAccessor).code).toBe('protocol');
    expect(codeGetter).not.toHaveBeenCalled();

    const statusGetter = vi.fn();
    const statusAccessor = {
      code: 'unauthorized',
      get status() {
        statusGetter();
        return 401;
      },
      retry_after_seconds: null,
    };
    expect(decodeNativeBackendError(statusAccessor).code).toBe('protocol');
    expect(statusGetter).not.toHaveBeenCalled();

    const retryGetter = vi.fn();
    const retryAccessor = {
      code: 'rate_limited',
      status: 429,
      get retry_after_seconds() {
        retryGetter();
        return 60;
      },
    };
    expect(decodeNativeBackendError(retryAccessor).code).toBe('protocol');
    expect(retryGetter).not.toHaveBeenCalled();

    const proxyGetTrap = vi.fn();
    const proxyError = new Proxy(
      { code: 'network', status: null, retry_after_seconds: null },
      {
        get(target, prop, receiver) {
          proxyGetTrap(prop);
          return Reflect.get(target, prop, receiver);
        },
      }
    );
    const err = decodeNativeBackendError(proxyError);
    expect(err.code).toBe('network');
    expect(proxyGetTrap).not.toHaveBeenCalled();
  });

  it('guards throwing proxy traps without throwing or attaching cause', () => {
    const throwingOwnKeys = new Proxy({}, {
      ownKeys() {
        throw new Error('CANARY_OWNKEYS_ERROR');
      },
    });
    expect(() => decodeNativeBackendError(throwingOwnKeys)).not.toThrow();
    const err1 = decodeNativeBackendError(throwingOwnKeys);
    expect(err1.code).toBe('protocol');
    expect((err1 as any).cause).toBeUndefined();

    const throwingProto = new Proxy({}, {
      getPrototypeOf() {
        throw new Error('CANARY_PROTO_ERROR');
      },
    });
    expect(() => decodeNativeBackendError(throwingProto)).not.toThrow();
    const err2 = decodeNativeBackendError(throwingProto);
    expect(err2.code).toBe('protocol');

    const throwingDesc = new Proxy(
      { code: 'network', status: null, retry_after_seconds: null },
      {
        getOwnPropertyDescriptor() {
          throw new Error('CANARY_DESC_ERROR');
        },
      }
    );
    expect(() => decodeNativeBackendError(throwingDesc)).not.toThrow();
    const err3 = decodeNativeBackendError(throwingDesc);
    expect(err3.code).toBe('protocol');
  });
});
