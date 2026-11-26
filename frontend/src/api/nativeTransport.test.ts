import { describe, expect, it, vi } from 'vitest';
import {
  createNativeApiTransport,
  type NativeApiTransportOptions,
  type NativeBackendInvokeArgs,
} from './nativeTransport';
import { ApiTransportError } from './transport';

const VALID_TOKEN = 'valid_test_access_token_with_length_greater_than_43_chars';
const VALID_TOKEN_43 = '1234567890123456789012345678901234567890123'; // length 43
const VALID_TOKEN_128 = 'a'.repeat(128); // length 128

function createDeferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('createNativeApiTransport', () => {
  describe('Construction, origin pinning, and options snapshot', () => {
    it('pins normalized origin once and rejects invalid baseUrls synchronously', () => {
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });

      // Valid variations normalize and pin
      const t1 = createNativeApiTransport({
        baseUrl: 'http://localhost:8000/',
        invoke,
      });
      expect(t1).toBeDefined();

      const t2 = createNativeApiTransport({
        baseUrl: 'https://api.example.com',
        invoke,
      });
      expect(t2).toBeDefined();

      // Invalid baseUrls throw ApiTransportError('configuration')
      const invalidUrls = [
        '',
        'http://example.com', // remote HTTP forbidden
        'http://192.168.1.10:8000', // non-loopback HTTP forbidden
        'ftp://localhost:8000',
        'http://localhost:8000/api', // path forbidden in baseUrl
        'http://localhost:8000?query=1', // search forbidden
        'http://localhost:8000#hash', // hash forbidden
        'http://user:pass@localhost:8000', // credentials forbidden
        123 as unknown as string,
      ];

      for (const badUrl of invalidUrls) {
        expect(() =>
          createNativeApiTransport({ baseUrl: badUrl, invoke })
        ).toThrow(ApiTransportError);
      }
    });

    it('rejects missing or non-function options synchronously', () => {
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });

      expect(() =>
        createNativeApiTransport(null as unknown as NativeApiTransportOptions)
      ).toThrow(ApiTransportError);
      expect(() =>
        createNativeApiTransport(undefined as unknown as NativeApiTransportOptions)
      ).toThrow(ApiTransportError);
      expect(() =>
        createNativeApiTransport({ baseUrl: 'http://localhost:8000' } as unknown as NativeApiTransportOptions)
      ).toThrow(ApiTransportError);
      expect(() =>
        createNativeApiTransport({
          baseUrl: 'http://localhost:8000',
          invoke: 'not-a-func' as unknown as NativeApiTransportOptions['invoke'],
        })
      ).toThrow(ApiTransportError);
      expect(() =>
        createNativeApiTransport({
          baseUrl: 'http://localhost:8000',
          invoke,
          getAccessToken: 'not-a-func' as unknown as NativeApiTransportOptions['getAccessToken'],
        })
      ).toThrow(ApiTransportError);
    });

    it('snapshots options at construction so later mutations have no effect', async () => {
      let invokeCallCount = 0;
      const initialInvoke = vi.fn().mockImplementation(async () => {
        invokeCallCount++;
        return { kind: 'no_content' };
      });
      const options: NativeApiTransportOptions = {
        baseUrl: 'http://localhost:8000',
        invoke: initialInvoke,
      };

      const transport = createNativeApiTransport(options);

      // Mutate options object
      options.baseUrl = 'http://localhost:9999';
      options.invoke = vi.fn().mockRejectedValue(new Error('mutated'));

      await transport.request('/health', { auth: 'none' });

      expect(initialInvoke).toHaveBeenCalledTimes(1);
      expect(initialInvoke).toHaveBeenCalledWith(
        'backend_request',
        expect.objectContaining({ origin: 'http://localhost:8000' })
      );
      expect(options.invoke).not.toHaveBeenCalled();
    });

    it('exposes no arbitrary URL, path, or token in instance properties', () => {
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });
      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        invoke,
      });

      const keys = Reflect.ownKeys(transport);
      expect(keys).toEqual(['request']);
      expect((transport as unknown as Record<string, unknown>).baseUrl).toBeUndefined();
      expect((transport as unknown as Record<string, unknown>).origin).toBeUndefined();
      expect((transport as unknown as Record<string, unknown>).pinnedOrigin).toBeUndefined();
      expect((transport as unknown as Record<string, unknown>).token).toBeUndefined();
    });

    it('invokes callbacks without rebinding callers', async () => {
      let tokenCallerThis: unknown = 'uninitialized';
      let invokeCallerThis: unknown = 'uninitialized';

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken: async function (this: unknown) {
          tokenCallerThis = this;
          return VALID_TOKEN;
        },
        invoke: async function (this: unknown) {
          invokeCallerThis = this;
          return { kind: 'no_content' };
        },
      });

      await transport.request('/api/v1/auth/me');

      expect(tokenCallerThis).toBeUndefined();
      expect(invokeCallerThis).toBeUndefined();
    });
  });

  describe('Exact three authentication variants and payload shaping', () => {
    it('Variant 1: sends { kind: "none" } for auth: none and never accesses token callback', async () => {
      const getAccessToken = vi.fn().mockResolvedValue(VALID_TOKEN);
      const invoke = vi.fn().mockResolvedValue({
        kind: 'json',
        value: { status: 'healthy' },
      });

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        invoke,
      });

      const res = await transport.request('/health', { auth: 'none' });

      expect(res).toEqual({ status: 'healthy' });
      expect(getAccessToken).not.toHaveBeenCalled();
      expect(invoke).toHaveBeenCalledTimes(1);

      const [command, args] = invoke.mock.calls[0] as ['backend_request', NativeBackendInvokeArgs];
      expect(command).toBe('backend_request');
      expect(args).toEqual({
        origin: 'http://localhost:8000',
        operation: { kind: 'health' },
        auth: { kind: 'none' },
      });
      expect(Reflect.ownKeys(args).sort()).toEqual(['auth', 'operation', 'origin']);
      expect(Reflect.ownKeys(args.auth)).toEqual(['kind']);
    });

    it('Variant 2: sends { kind: "login", username, password } for login and never accesses token callback', async () => {
      const getAccessToken = vi.fn().mockResolvedValue(VALID_TOKEN);
      const invoke = vi.fn().mockResolvedValue({
        kind: 'json',
        value: { id: 'user-1' },
      });

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        invoke,
      });

      const res = await transport.request('/api/v1/auth/login', {
        method: 'POST',
        auth: 'none',
        body: { username: 'alice', password: 'secretpassword' },
      });

      expect(res).toEqual({ id: 'user-1' });
      expect(getAccessToken).not.toHaveBeenCalled();
      expect(invoke).toHaveBeenCalledTimes(1);

      const [command, args] = invoke.mock.calls[0] as ['backend_request', NativeBackendInvokeArgs];
      expect(command).toBe('backend_request');
      expect(args).toEqual({
        origin: 'http://localhost:8000',
        operation: { kind: 'login' },
        auth: { kind: 'login', username: 'alice', password: 'secretpassword' },
      });
      expect(Reflect.ownKeys(args).sort()).toEqual(['auth', 'operation', 'origin']);
      expect(Reflect.ownKeys(args.auth).sort()).toEqual(['kind', 'password', 'username']);
    });

    it('Variant 3: sends { kind: "bearer", token } for protected operations', async () => {
      const getAccessToken = vi.fn().mockResolvedValue(VALID_TOKEN);
      const invoke = vi.fn().mockResolvedValue({
        kind: 'json',
        value: { id: 'me-id' },
      });

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        invoke,
      });

      const res = await transport.request('/api/v1/auth/me');

      expect(res).toEqual({ id: 'me-id' });
      expect(getAccessToken).toHaveBeenCalledTimes(1);
      expect(invoke).toHaveBeenCalledTimes(1);

      const [command, args] = invoke.mock.calls[0] as ['backend_request', NativeBackendInvokeArgs];
      expect(command).toBe('backend_request');
      expect(args).toEqual({
        origin: 'http://localhost:8000',
        operation: { kind: 'me' },
        auth: { kind: 'bearer', token: VALID_TOKEN },
      });
      expect(Reflect.ownKeys(args).sort()).toEqual(['auth', 'operation', 'origin']);
      expect(Reflect.ownKeys(args.auth).sort()).toEqual(['kind', 'token']);
    });
  });

  describe('Closed routes and validation', () => {
    it('unsupported path causes zero callback and zero invoke with fixed configuration error', async () => {
      const getAccessToken = vi.fn().mockResolvedValue(VALID_TOKEN);
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        invoke,
      });

      const unsupported = [
        '/unsupported-path',
        '/api/v1/unknown',
        '//health',
        '/health/nested',
        '/health', // missing explicit auth: 'none'
      ];

      for (const path of unsupported) {
        await expect(transport.request(path)).rejects.toMatchObject({
          code: 'configuration',
          status: null,
          retryAfterSeconds: null,
        });
      }

      expect(getAccessToken).not.toHaveBeenCalled();
      expect(invoke).not.toHaveBeenCalled();
    });
  });

  describe('Token validation and lookup requirements', () => {
    it('performs a fresh callback call per protected request', async () => {
      let callCount = 0;
      const getAccessToken = vi.fn().mockImplementation(async () => {
        callCount++;
        return `fresh_token_${callCount}_with_length_greater_than_43_chars`;
      });
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        invoke,
      });

      await transport.request('/api/v1/auth/me');
      await transport.request('/api/v1/auth/me');

      expect(getAccessToken).toHaveBeenCalledTimes(2);
      expect(invoke).toHaveBeenCalledTimes(2);

      const call1Args = (invoke.mock.calls[0] as ['backend_request', NativeBackendInvokeArgs])[1];
      const call2Args = (invoke.mock.calls[1] as ['backend_request', NativeBackendInvokeArgs])[1];

      expect(call1Args.auth).toEqual({
        kind: 'bearer',
        token: 'fresh_token_1_with_length_greater_than_43_chars',
      });
      expect(call2Args.auth).toEqual({
        kind: 'bearer',
        token: 'fresh_token_2_with_length_greater_than_43_chars',
      });
    });

    it('rejects protected request without invoke when getAccessToken option is omitted', async () => {
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });
      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        invoke,
      });

      await expect(transport.request('/api/v1/auth/me')).rejects.toMatchObject({
        code: 'unauthorized',
        status: null,
      });
      expect(invoke).not.toHaveBeenCalled();
    });

    it('rejects missing or malformed tokens including newline without invoke', async () => {
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });

      const malformedTokens = [
        null,
        undefined,
        '',
        'short_token_under_43_chars', // length 26
        'a'.repeat(42), // length 42 (1 char too short)
        'a'.repeat(129), // length 129 (1 char too long)
        `valid_prefix_${'a'.repeat(30)}\nsecond_line`, // newline
        `valid_prefix_${'a'.repeat(30)}\rsecond_line`, // CR
        `valid_prefix_${'a'.repeat(30)} with space`, // space
        `valid_prefix_${'a'.repeat(30)}+plus/slash=`, // non-URL-safe chars
        12345, // non-string
        {},
      ];

      for (const badToken of malformedTokens) {
        const getAccessToken = vi.fn().mockResolvedValue(badToken);
        const transport = createNativeApiTransport({
          baseUrl: 'http://localhost:8000',
          getAccessToken,
          invoke,
        });

        await expect(transport.request('/api/v1/auth/me')).rejects.toMatchObject({
          code: 'unauthorized',
          status: null,
        });
        expect(invoke).not.toHaveBeenCalled();
      }
    });

    it('accepts exact length 43 and length 128 boundary tokens', async () => {
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });

      // Boundary 43
      const t43 = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken: async () => VALID_TOKEN_43,
        invoke,
      });
      await t43.request('/api/v1/auth/me');
      expect(invoke).toHaveBeenLastCalledWith(
        'backend_request',
        expect.objectContaining({ auth: { kind: 'bearer', token: VALID_TOKEN_43 } })
      );

      // Boundary 128
      const t128 = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken: async () => VALID_TOKEN_128,
        invoke,
      });
      await t128.request('/api/v1/auth/me');
      expect(invoke).toHaveBeenLastCalledWith(
        'backend_request',
        expect.objectContaining({ auth: { kind: 'bearer', token: VALID_TOKEN_128 } })
      );
    });
  });

  describe('Safe callback throw and rejection handling', () => {
    it('normalizes synchronous throw from getAccessToken to fixed configuration without cause', async () => {
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });
      const getAccessToken = vi.fn(() => {
        throw new Error('sensitive database credential leak');
      });

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        invoke,
      });

      try {
        await transport.request('/api/v1/auth/me');
        expect.unreachable('expected throw');
      } catch (err) {
        expect(err).toBeInstanceOf(ApiTransportError);
        const apiErr = err as ApiTransportError;
        expect(apiErr.code).toBe('configuration');
        expect(apiErr.status).toBeNull();
        expect(apiErr.retryAfterSeconds).toBeNull();
        expect((apiErr as unknown as { cause?: unknown }).cause).toBeUndefined();
      }
      expect(invoke).not.toHaveBeenCalled();
    });

    it('normalizes async rejection from getAccessToken to fixed configuration without cause', async () => {
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });
      const getAccessToken = vi.fn().mockRejectedValue(new Error('async secret failure'));

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        invoke,
      });

      try {
        await transport.request('/api/v1/auth/me');
        expect.unreachable('expected throw');
      } catch (err) {
        expect(err).toBeInstanceOf(ApiTransportError);
        const apiErr = err as ApiTransportError;
        expect(apiErr.code).toBe('configuration');
        expect(apiErr.status).toBeNull();
        expect(apiErr.retryAfterSeconds).toBeNull();
        expect((apiErr as unknown as { cause?: unknown }).cause).toBeUndefined();
      }
      expect(invoke).not.toHaveBeenCalled();
    });
  });

  describe('Real IPC reply and error shapes', () => {
    it('decodes { kind: "json", value } and { kind: "no_content" } success replies', async () => {
      const invoke = vi.fn();
      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken: async () => VALID_TOKEN,
        invoke,
      });

      // json with payload
      invoke.mockResolvedValueOnce({ kind: 'json', value: { foo: 'bar', count: 42 } });
      const res1 = await transport.request('/api/v1/auth/me');
      expect(res1).toEqual({ foo: 'bar', count: 42 });

      // json with null
      invoke.mockResolvedValueOnce({ kind: 'json', value: null });
      const res2 = await transport.request('/api/v1/auth/me');
      expect(res2).toBeNull();

      // No content is distinct on the wire and uses the shared null sentinel.
      invoke.mockResolvedValueOnce({ kind: 'no_content' });
      const res3 = await transport.request('/api/v1/auth/logout', { method: 'POST' });
      expect(res3).toBeNull();
    });

    it('passes authenticated document-content bytes through as Uint8Array', async () => {
      const invoke = vi.fn().mockResolvedValue({
        kind: 'bytes',
        content_type: 'text/markdown',
        bytes: [35, 32, 72, 105],
      });
      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken: async () => VALID_TOKEN,
        invoke,
      });

      const result = await transport.request(
        '/api/v1/documents/a0000000-0000-4000-8000-000000000001/content'
      ) as { content_type: string; bytes: Uint8Array };

      expect(result.content_type).toBe('text/markdown');
      expect(Array.from(result.bytes)).toEqual([35, 32, 72, 105]);
      expect(invoke).toHaveBeenCalledWith('backend_request', {
        origin: 'http://localhost:8000',
        operation: {
          kind: 'document_content',
          id: 'a0000000-0000-4000-8000-000000000001',
        },
        auth: { kind: 'bearer', token: VALID_TOKEN },
      });
    });

    it('sanitizes malformed IPC replies into protocol errors', async () => {
      const badReplies = [
        { kind: 'json' }, // missing value
        { kind: 'no_content', value: 123 }, // unexpected value
        { kind: 'unknown_kind', value: {} },
        { status: 'ok' },
        null,
        'string',
        [],
      ];

      for (const reply of badReplies) {
        const invoke = vi.fn().mockResolvedValue(reply);
        const transport = createNativeApiTransport({
          baseUrl: 'http://localhost:8000',
          invoke,
        });

        await expect(
          transport.request('/health', { auth: 'none' })
        ).rejects.toMatchObject({
          code: 'protocol',
          status: null,
          retryAfterSeconds: null,
        });
      }
    });

    it('decodes structured IPC error rejections into exact ApiTransportError instances', async () => {
      const testCases = [
        {
          rejection: { code: 'unauthorized', status: 401, retry_after_seconds: null },
          expectedCode: 'unauthorized',
          expectedStatus: 401,
          expectedRetry: null,
        },
        {
          rejection: { code: 'rate_limited', status: 429, retry_after_seconds: 45 },
          expectedCode: 'rate_limited',
          expectedStatus: 429,
          expectedRetry: 45,
        },
        {
          rejection: { code: 'unavailable', status: 503, retry_after_seconds: null },
          expectedCode: 'unavailable',
          expectedStatus: 503,
          expectedRetry: null,
        },
        {
          rejection: { code: 'network', status: null, retry_after_seconds: null },
          expectedCode: 'network',
          expectedStatus: null,
          expectedRetry: null,
        },
        {
          rejection: { code: 'timeout', status: null, retry_after_seconds: null },
          expectedCode: 'timeout',
          expectedStatus: null,
          expectedRetry: null,
        },
        {
          rejection: { code: 'client_unavailable', status: null, retry_after_seconds: null },
          expectedCode: 'unavailable',
          expectedStatus: null,
          expectedRetry: null,
        },
        {
          rejection: { code: 'invalid_request', status: null, retry_after_seconds: null },
          expectedCode: 'configuration',
          expectedStatus: null,
          expectedRetry: null,
        },
        {
          rejection: { code: 'http_status', status: 502, retry_after_seconds: null },
          expectedCode: 'http',
          expectedStatus: 502,
          expectedRetry: null,
        },
      ];

      for (const { rejection, expectedCode, expectedStatus, expectedRetry } of testCases) {
        const invoke = vi.fn().mockRejectedValue(rejection);
        const transport = createNativeApiTransport({
          baseUrl: 'http://localhost:8000',
          invoke,
        });

        await expect(
          transport.request('/health', { auth: 'none' })
        ).rejects.toMatchObject({
          code: expectedCode,
          status: expectedStatus,
          retryAfterSeconds: expectedRetry,
        });
      }
    });

    it('sanitizes foreign or malformed IPC rejections into protocol errors', async () => {
      const malformedRejections = [
        new Error('Tauri command exploded'),
        'internal string failure',
        { code: 'foreign_code' },
        { code: 'unauthorized', status: 200, retry_after_seconds: null }, // status mismatch
        null,
      ];

      for (const rejection of malformedRejections) {
        const invoke = vi.fn().mockRejectedValue(rejection);
        const transport = createNativeApiTransport({
          baseUrl: 'http://localhost:8000',
          invoke,
        });

        await expect(
          transport.request('/health', { auth: 'none' })
        ).rejects.toMatchObject({
          code: 'protocol',
          status: null,
          retryAfterSeconds: null,
        });
      }
    });

    it('normalizes synchronous throw from invoke as a decoded native rejection', async () => {
      // Synchronous structured error throw
      const invokeSyncThrow = vi.fn(() => {
        throw { code: 'network', status: null, retry_after_seconds: null };
      });
      const transport1 = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        invoke: invokeSyncThrow,
      });

      await expect(
        transport1.request('/health', { auth: 'none' })
      ).rejects.toMatchObject({
        code: 'network',
        status: null,
      });

      // Synchronous malformed throw
      const invokeMalformedThrow = vi.fn(() => {
        throw new Error('synchronous panic');
      });
      const transport2 = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        invoke: invokeMalformedThrow,
      });

      await expect(
        transport2.request('/health', { auth: 'none' })
      ).rejects.toMatchObject({
        code: 'protocol',
        status: null,
      });
    });
  });

  describe('Signal inspection and property descriptor safety', () => {
    it('never invokes methods on a non-signal or returns their foreign errors', async () => {
      const addEventListener = vi.fn(() => { throw new Error('RAW_SIGNAL_CANARY'); });
      const signal = { aborted: false, addEventListener, removeEventListener: vi.fn() };
      const invoke = vi.fn();
      const transport = createNativeApiTransport({ baseUrl: 'http://localhost:8000', invoke });
      await expect(transport.request('/health', {
        auth: 'none', signal: signal as unknown as AbortSignal,
      })).rejects.toMatchObject({ code: 'configuration', message: 'Configuration error' });
      expect(addEventListener).not.toHaveBeenCalled();
      expect(invoke).not.toHaveBeenCalled();
    });

    it('uses real signal state without reading shadowed accessors', async () => {
      const { signal } = new AbortController();
      const shadow = vi.fn(() => { throw new Error('RAW_SIGNAL_CANARY'); });
      for (const key of ['aborted', 'addEventListener', 'removeEventListener']) {
        Object.defineProperty(signal, key, { get: shadow });
      }
      const invoke = vi.fn().mockResolvedValue({ kind: 'json', value: 'ok' });
      const transport = createNativeApiTransport({ baseUrl: 'http://localhost:8000', invoke });
      await expect(transport.request('/health', { auth: 'none', signal })).resolves.toBe('ok');
      expect(shadow).not.toHaveBeenCalled();
      expect(invoke).toHaveBeenCalledTimes(1);
    });

    it('a synthetic abort event cannot consume the real cancellation listener', async () => {
      const controller = new AbortController();
      const token = createDeferred<string>();
      const invoke = vi.fn();
      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000', invoke, getAccessToken: () => token.promise,
      });
      const request = transport.request('/api/v1/auth/me', { signal: controller.signal });
      // Use an event from the controller's realm (Vitest can mix Node and jsdom).
      const source = new AbortController();
      let event: Event | undefined;
      source.signal.addEventListener('abort', (value) => { event = value; });
      source.abort();
      expect(event).toBeDefined();
      controller.signal.dispatchEvent(event!);
      // A competing tick wins while the request is still waiting for its token.
      await expect(Promise.race([request, Promise.resolve('pending')])).resolves.toBe('pending');
      controller.abort();
      await expect(request).rejects.toMatchObject({ code: 'aborted' });
      token.resolve(VALID_TOKEN);
      await Promise.resolve();
      expect(invoke).not.toHaveBeenCalled();
    });
    it('takes signal only from own data property and ignores inherited properties', async () => {
      const controller = new AbortController();
      controller.abort();

      const proto = { signal: controller.signal };
      // Object inheriting from proto
      const options = Object.create(proto);
      options.auth = 'none';

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        invoke: vi.fn(),
      });

      // Should be rejected by request mapper because prototype is not Object.prototype or null
      await expect(
        transport.request('/health', options)
      ).rejects.toMatchObject({
        code: 'configuration',
      });
    });

    it('rejects signal accessor descriptor with configuration error without calling getter', async () => {
      const getterSpy = vi.fn(() => {
        throw new Error('getter must never be invoked');
      });

      const options = {
        auth: 'none' as const,
        get signal() {
          return getterSpy();
        },
      };

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        invoke: vi.fn(),
      });

      await expect(
        transport.request('/health', options)
      ).rejects.toMatchObject({
        code: 'configuration',
      });

      expect(getterSpy).not.toHaveBeenCalled();
    });

    it('rejects malformed signal inspection with constant configuration error', async () => {
      const badSignals = [
        null,
        'not-a-signal',
        {},
        { addEventListener: vi.fn() }, // missing removeEventListener
        {
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          get aborted() {
            throw new Error('aborted property trap');
          },
        },
        {
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          aborted: 'not-a-boolean',
        },
      ];

      for (const badSignal of badSignals) {
        const transport = createNativeApiTransport({
          baseUrl: 'http://localhost:8000',
          invoke: vi.fn(),
        });

        await expect(
          transport.request('/health', {
            auth: 'none',
            signal: badSignal as unknown as AbortSignal,
          })
        ).rejects.toMatchObject({
          code: 'configuration',
        });
      }
    });
  });

  describe('Caller abort signal handling and lifecycle', () => {
    it('caller pre-abort prevents token access and invoke', async () => {
      const controller = new AbortController();
      controller.abort();

      const getAccessToken = vi.fn().mockResolvedValue(VALID_TOKEN);
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        invoke,
      });

      await expect(
        transport.request('/api/v1/auth/me', { signal: controller.signal })
      ).rejects.toMatchObject({
        code: 'aborted',
      });

      expect(getAccessToken).not.toHaveBeenCalled();
      expect(invoke).not.toHaveBeenCalled();
    });

    it('abort during pending token resolution settles promptly and prevents later invoke on resolve', async () => {
      const controller = new AbortController();
      const tokenDeferred = createDeferred<string>();
      const getAccessToken = vi.fn().mockReturnValue(tokenDeferred.promise);
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        invoke,
      });

      const requestPromise = transport.request('/api/v1/auth/me', {
        signal: controller.signal,
      });

      // Token lookup is now in-flight
      expect(getAccessToken).toHaveBeenCalledTimes(1);

      // Caller aborts
      controller.abort();

      // Request must settle promptly with aborted
      await expect(requestPromise).rejects.toMatchObject({
        code: 'aborted',
      });

      // Token resolves late
      tokenDeferred.resolve(VALID_TOKEN);
      await Promise.resolve(); // flush microtasks

      // Invoke must never be called
      expect(invoke).not.toHaveBeenCalled();
    });

    it('abort during pending token resolution settles promptly and consumes late token rejection', async () => {
      const controller = new AbortController();
      const tokenDeferred = createDeferred<string>();
      const getAccessToken = vi.fn().mockReturnValue(tokenDeferred.promise);
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken,
        invoke,
      });

      const requestPromise = transport.request('/api/v1/auth/me', {
        signal: controller.signal,
      });

      expect(getAccessToken).toHaveBeenCalledTimes(1);

      // Caller aborts
      controller.abort();

      await expect(requestPromise).rejects.toMatchObject({
        code: 'aborted',
      });

      // Token rejects late
      tokenDeferred.reject(new Error('late token error'));
      await Promise.resolve(); // flush microtasks

      // Rejection is consumed without unhandled rejection; invoke never called
      expect(invoke).not.toHaveBeenCalled();
    });

    it('in-flight invoke abort settles renderer promptly and consumes eventual invoke resolution', async () => {
      const controller = new AbortController();
      const invokeDeferred = createDeferred<unknown>();
      const invoke = vi.fn().mockReturnValue(invokeDeferred.promise);

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken: async () => VALID_TOKEN,
        invoke,
      });

      const requestPromise = transport.request('/api/v1/auth/me', {
        signal: controller.signal,
      });

      // Flush microtasks so token resolves and invoke is called
      await Promise.resolve();
      await Promise.resolve();

      expect(invoke).toHaveBeenCalledTimes(1);

      // Caller aborts while invoke is in-flight
      controller.abort();

      // Renderer must settle promptly
      await expect(requestPromise).rejects.toMatchObject({
        code: 'aborted',
      });

      // Consume settlement without examining the stale envelope.
      const getPrototypeOf = vi.fn(Reflect.getPrototypeOf);
      invokeDeferred.resolve(new Proxy({ kind: 'json', value: 'late' }, { getPrototypeOf }));
      await Promise.resolve();
      expect(getPrototypeOf).not.toHaveBeenCalled();
    });

    it('in-flight invoke abort settles renderer promptly and consumes eventual invoke rejection', async () => {
      const controller = new AbortController();
      const invokeDeferred = createDeferred<unknown>();
      const invoke = vi.fn().mockReturnValue(invokeDeferred.promise);

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken: async () => VALID_TOKEN,
        invoke,
      });

      const requestPromise = transport.request('/api/v1/auth/me', {
        signal: controller.signal,
      });

      await Promise.resolve();
      await Promise.resolve();

      expect(invoke).toHaveBeenCalledTimes(1);

      // Caller aborts while invoke is in-flight
      controller.abort();

      await expect(requestPromise).rejects.toMatchObject({
        code: 'aborted',
      });

      // Consume rejection without examining the stale error envelope.
      const getPrototypeOf = vi.fn(Reflect.getPrototypeOf);
      invokeDeferred.reject(new Proxy({ code: 'network', status: null, retry_after_seconds: null }, {
        getPrototypeOf,
      }));
      await Promise.resolve();
      expect(getPrototypeOf).not.toHaveBeenCalled();
    });

    it('detaches abort listener in all completion paths', async () => {
      const invoke = vi.fn().mockResolvedValue({ kind: 'no_content' });
      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        getAccessToken: async () => VALID_TOKEN,
        invoke,
      });

      const addSpy = vi.spyOn(AbortSignal.prototype, 'addEventListener');
      const remSpy = vi.spyOn(AbortSignal.prototype, 'removeEventListener');

      try {
        // Path 1: Success
        const c1 = new AbortController();
        await transport.request('/health', { auth: 'none', signal: c1.signal });
        expect(addSpy).toHaveBeenCalledTimes(1);
        expect(remSpy).toHaveBeenCalledTimes(1);

        addSpy.mockClear();
        remSpy.mockClear();

        // Path 2: Rejection / Error
        const c2 = new AbortController();
        invoke.mockRejectedValueOnce({ code: 'network', status: null, retry_after_seconds: null });
        await expect(
          transport.request('/health', { auth: 'none', signal: c2.signal })
        ).rejects.toMatchObject({ code: 'network' });
        expect(addSpy).toHaveBeenCalledTimes(1);
        expect(remSpy).toHaveBeenCalledTimes(1);

        addSpy.mockClear();
        remSpy.mockClear();

        // Path 3: Abort
        const c3 = new AbortController();
        const p3 = transport.request('/health', { auth: 'none', signal: c3.signal });
        c3.abort();
        await expect(p3).rejects.toMatchObject({ code: 'aborted' });
        expect(addSpy).toHaveBeenCalledTimes(1);
        expect(remSpy).toHaveBeenCalledTimes(1);
      } finally {
        addSpy.mockRestore();
        remSpy.mockRestore();
      }
    });

    it('prefers abort when signal aborts before publishing result or error', async () => {
      const controller = new AbortController();
      const invoke = vi.fn().mockImplementation(async () => {
        // Abort right before invoke resolves
        controller.abort();
        return { kind: 'json', value: { payload: 123 } };
      });

      const transport = createNativeApiTransport({
        baseUrl: 'http://localhost:8000',
        invoke,
      });

      await expect(
        transport.request('/health', { auth: 'none', signal: controller.signal })
      ).rejects.toMatchObject({
        code: 'aborted',
      });
    });
  });
});
