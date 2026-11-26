import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import {
  createApiTransport,
  normalizeBackendOrigin,
  ApiTransportError,
  ERROR_MESSAGES,
} from './transport';

describe('ApiTransport', () => {
  const VALID_TOKEN = 'valid_test_access_token_with_length_greater_than_43_chars';
  const encoder = new TextEncoder();

  function createStream(
    chunks: Uint8Array[],
    onCancel?: () => void
  ): ReadableStream<Uint8Array> {
    let index = 0;
    return new ReadableStream<Uint8Array>({
      pull(controller) {
        if (index < chunks.length) {
          controller.enqueue(chunks[index]);
          index++;
        } else {
          controller.close();
        }
      },
      cancel() {
        onCancel?.();
      },
    });
  }

  function createJsonResponse(data: unknown, init?: ResponseInit): Response {
    const bytes = encoder.encode(JSON.stringify(data));
    const stream = createStream([bytes]);
    return new Response(stream, {
      status: 200,
      headers: {
        'Content-Type': 'application/json',
        ...init?.headers,
      },
      ...init,
    });
  }

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  // 1. ApiTransportError Contract
  describe('ApiTransportError Contract', () => {
    it('initializes with bounded properties and constant error message', () => {
      const err = new ApiTransportError('rate_limited', 429, 30);
      expect(err.name).toBe('ApiTransportError');
      expect(err.code).toBe('rate_limited');
      expect(err.message).toBe(ERROR_MESSAGES.rate_limited);
      expect(err.status).toBe(429);
      expect(err.retryAfterSeconds).toBe(30);
      expect((err as any).cause).toBeUndefined();
    });

    it('falls back to protocol constant for invalid runtime code', () => {
      const err = new ApiTransportError('unknown_error_code' as any, 999.5 as any, 5000 as any);
      expect(err.code).toBe('protocol');
      expect(err.message).toBe(ERROR_MESSAGES.protocol);
      expect(err.status).toBeNull();
      expect(err.retryAfterSeconds).toBeNull();
    });
  });

  // 2. Base URL & Transport Options Validation
  describe('Base URL & Transport Options Validation', () => {
    it('rejects remote HTTP baseUrl and non-http/https schemes', () => {
      const dummyFetch = vi.fn();
      expect(() =>
        createApiTransport({ baseUrl: 'http://example.com', fetch: dummyFetch })
      ).toThrow(ApiTransportError);
      expect(() =>
        createApiTransport({ baseUrl: 'http://192.168.1.1', fetch: dummyFetch })
      ).toThrow(ApiTransportError);
      expect(() =>
        createApiTransport({ baseUrl: 'ftp://localhost:8000', fetch: dummyFetch })
      ).toThrow(ApiTransportError);
    });

    it('allows remote HTTPS baseUrl and local canonical HTTP hostnames', () => {
      const dummyFetch = vi.fn();
      expect(() =>
        createApiTransport({ baseUrl: 'https://api.example.com', fetch: dummyFetch })
      ).not.toThrow();
      expect(() =>
        createApiTransport({ baseUrl: 'http://localhost:8000/', fetch: dummyFetch })
      ).not.toThrow();
      expect(() =>
        createApiTransport({ baseUrl: 'http://127.0.0.1:8000', fetch: dummyFetch })
      ).not.toThrow();
      expect(() =>
        createApiTransport({ baseUrl: 'http://[::1]:8000', fetch: dummyFetch })
      ).not.toThrow();
    });

    it('rejects baseUrl with userinfo, query, fragment, non-root path, or whitespace', () => {
      const dummyFetch = vi.fn();
      expect(() =>
        createApiTransport({ baseUrl: 'http://user:pass@localhost:8000', fetch: dummyFetch })
      ).toThrow(ApiTransportError);
      expect(() =>
        createApiTransport({ baseUrl: 'http://localhost:8000?query=1', fetch: dummyFetch })
      ).toThrow(ApiTransportError);
      expect(() =>
        createApiTransport({ baseUrl: 'http://localhost:8000#hash', fetch: dummyFetch })
      ).toThrow(ApiTransportError);
      expect(() =>
        createApiTransport({ baseUrl: 'http://localhost:8000/api', fetch: dummyFetch })
      ).toThrow(ApiTransportError);
      expect(() =>
        createApiTransport({ baseUrl: ' http://localhost:8000', fetch: dummyFetch })
      ).toThrow(ApiTransportError);
    });

    it('validates timeoutMs bounds (integer 100..30000) and callable options', () => {
      const dummyFetch = vi.fn();
      expect(() =>
        createApiTransport({ baseUrl: 'http://localhost:8000', fetch: dummyFetch, timeoutMs: 50 })
      ).toThrow(ApiTransportError);
      expect(() =>
        createApiTransport({ baseUrl: 'http://localhost:8000', fetch: dummyFetch, timeoutMs: 35000 })
      ).toThrow(ApiTransportError);
      expect(() =>
        createApiTransport({ baseUrl: 'http://localhost:8000', fetch: dummyFetch, timeoutMs: 1000.5 })
      ).toThrow(ApiTransportError);
      expect(() =>
        createApiTransport({ baseUrl: 'http://localhost:8000', fetch: 'not-a-fn' as any })
      ).toThrow(ApiTransportError);
      expect(() =>
        createApiTransport({ baseUrl: 'http://localhost:8000', fetch: dummyFetch, getAccessToken: 'not-a-fn' as any })
      ).toThrow(ApiTransportError);
    });
  });

  // 3. Request Path & Request Options Validation
  describe('Request Path & Request Options Validation', () => {
    it('rejects malformed paths before token lookup or network', async () => {
      const getAccessToken = vi.fn().mockResolvedValue(VALID_TOKEN);
      const fakeFetch = vi.fn();
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken,
      });

      const invalidPaths = [
        'relative/path',
        '//double-slash.com/path',
        '/backslash\\path',
        '/path#fragment',
        '/path with space',
        '/path\twithcontrol',
      ];

      for (const p of invalidPaths) {
        await expect(transport.request(p)).rejects.toMatchObject({
          code: 'configuration',
        });
      }
      expect(getAccessToken).not.toHaveBeenCalled();
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('permits query pagination parameters on same-origin path', async () => {
      const fakeFetch = vi.fn((_input: URL | RequestInfo, _init?: RequestInit) =>
        Promise.resolve(createJsonResponse({ items: [1, 2] }))
      );
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      const res = await transport.request('/api/items?page=2&limit=50');
      expect(res).toEqual({ items: [1, 2] });
      expect(fakeFetch).toHaveBeenCalledWith(
        'http://localhost:8000/api/items?page=2&limit=50',
        expect.anything()
      );
    });

    it('rejects invalid method and forbids GET with body', async () => {
      const fakeFetch = vi.fn();
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      await expect(
        transport.request('/test', { method: 'INVALID' as any })
      ).rejects.toMatchObject({ code: 'configuration' });

      await expect(
        transport.request('/test', { method: 'GET', body: { forbidden: true } })
      ).rejects.toMatchObject({ code: 'configuration' });

      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('rejects non-serializable or cyclic body before fetch with protocol error', async () => {
      const fakeFetch = vi.fn();
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      const cyclic: Record<string, unknown> = {};
      cyclic.self = cyclic;

      await expect(
        transport.request('/test', { method: 'POST', body: cyclic })
      ).rejects.toMatchObject({ code: 'protocol' });

      await expect(
        transport.request('/test', { method: 'POST', body: () => {} })
      ).rejects.toMatchObject({ code: 'protocol' });

      expect(fakeFetch).not.toHaveBeenCalled();
    });
  });

  // 4. Authentication Contract & Fetch Headers
  describe('Authentication Contract & Fetch Headers', () => {
    it('auth: none never calls token getter and does not send Authorization header', async () => {
      const getAccessToken = vi.fn().mockResolvedValue(VALID_TOKEN);
      const fakeFetch = vi.fn((_input: URL | RequestInfo, _init?: RequestInit) =>
        Promise.resolve(createJsonResponse({ status: 'ok' }))
      );
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken,
      });

      const res = await transport.request('/public', { auth: 'none' });
      expect(res).toEqual({ status: 'ok' });
      expect(getAccessToken).not.toHaveBeenCalled();

      const options = fakeFetch.mock.calls[0][1] as RequestInit;
      expect((options.headers as Record<string, string>)['Authorization']).toBeUndefined();
    });

    it('auth: required without configured getter throws unauthorized without fetch', async () => {
      const fakeFetch = vi.fn();
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
      });

      await expect(transport.request('/protected')).rejects.toMatchObject({
        code: 'unauthorized',
      });
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('rejects missing or malformed token (<43, >128, non-ascii, un-trimmed) without fetch', async () => {
      const fakeFetch = vi.fn();
      const malformedTokens = [
        null,
        'short_token',
        'a'.repeat(129),
        'contains space ' + 'a'.repeat(43),
        'special$chars*not_allowed_' + 'a'.repeat(30),
      ];

      for (const token of malformedTokens) {
        const getAccessToken = vi.fn().mockResolvedValue(token);
        const transport = createApiTransport({
          baseUrl: 'http://localhost:8000',
          fetch: fakeFetch,
          getAccessToken,
        });

        await expect(transport.request('/test')).rejects.toMatchObject({
          code: 'unauthorized',
        });
      }
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('getter exception throws unavailable and redacts canary secrets from error fields', async () => {
      const canarySecret = 'CANARY_SECRET_NEVER_LEAK_12345';
      const getAccessToken = vi.fn().mockRejectedValue(new Error(canarySecret));
      const fakeFetch = vi.fn();
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken,
      });

      try {
        await transport.request('/test');
        expect.unreachable('Should have thrown');
      } catch (err) {
        expect(err).toBeInstanceOf(ApiTransportError);
        const transportErr = err as ApiTransportError;
        expect(transportErr.code).toBe('unavailable');
        expect(transportErr.message).toBe(ERROR_MESSAGES.unavailable);
        expect(JSON.stringify(transportErr)).not.toContain(canarySecret);
        expect((transportErr as any).cause).toBeUndefined();
      }
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('sets fixed security fetch options and adds Content-Type only when body present', async () => {
      const fakeFetch = vi.fn((_input: URL | RequestInfo, _init?: RequestInit) =>
        Promise.resolve(createJsonResponse({ success: true }))
      );
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      await transport.request('/test-no-body', { method: 'POST' });
      const call1Options = fakeFetch.mock.calls[0][1] as RequestInit;
      expect(call1Options.credentials).toBe('omit');
      expect(call1Options.cache).toBe('no-store');
      expect(call1Options.redirect).toBe('error');
      expect(call1Options.referrerPolicy).toBe('no-referrer');
      expect((call1Options.headers as Record<string, string>)['Accept']).toBe('application/json');
      expect((call1Options.headers as Record<string, string>)['Authorization']).toBe(`Bearer ${VALID_TOKEN}`);
      expect((call1Options.headers as Record<string, string>)['Content-Type']).toBeUndefined();

      await transport.request('/test-with-body', {
        method: 'POST',
        body: { key: 'value' },
      });
      const call2Options = fakeFetch.mock.calls[1][1] as RequestInit;
      expect((call2Options.headers as Record<string, string>)['Content-Type']).toBe('application/json');
      expect(call2Options.body).toBe('{"key":"value"}');
    });
  });

  // 5. Response Status & Headers Handling
  describe('Response Status & Headers Handling', () => {
    it('204 response returns null immediately without JSON reading', async () => {
      const fakeFetch = vi.fn().mockResolvedValue(
        new Response(null, { status: 204 })
      );

      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      const res = await transport.request('/empty');
      expect(res).toBeNull();
    });

    it('maps non-2xx statuses to typed errors and ignores hostile response bodies', async () => {
      const hostileBodies = [
        { status: 401, code: 'unauthorized' },
        { status: 429, code: 'rate_limited' },
        { status: 503, code: 'unavailable' },
        { status: 500, code: 'http' },
        { status: 404, code: 'http' },
      ];

      for (const { status, code } of hostileBodies) {
        let streamPulled = false;
        let streamCancelled = false;
        const hostileStream = new ReadableStream<Uint8Array>(
          {
            pull(controller) {
              streamPulled = true;
              controller.enqueue(encoder.encode('RAW_HOSTILE_SERVER_SECRET'));
              controller.close();
            },
            cancel() {
              streamCancelled = true;
            },
          },
          new CountQueuingStrategy({ highWaterMark: 0 })
        );
        const getReaderSpy = vi.spyOn(hostileStream, 'getReader');

        const fakeFetch = vi.fn().mockResolvedValue(
          new Response(hostileStream, {
            status,
            headers: { 'Content-Type': 'application/json' },
          })
        );

        const transport = createApiTransport({
          baseUrl: 'http://localhost:8000',
          fetch: fakeFetch,
          getAccessToken: async () => VALID_TOKEN,
        });

        try {
          await transport.request('/test');
          expect.unreachable('Should have thrown');
        } catch (err) {
          expect(err).toBeInstanceOf(ApiTransportError);
          const transportErr = err as ApiTransportError;
          expect(transportErr.code).toBe(code);
          expect(transportErr.status).toBe(status);
          expect(transportErr.message).toBe(ERROR_MESSAGES[transportErr.code]);
          expect(JSON.stringify(transportErr)).not.toContain('RAW_HOSTILE_SERVER_SECRET');
        }
        expect(getReaderSpy).not.toHaveBeenCalled();
        expect(streamPulled).toBe(false);
        expect(streamCancelled).toBe(true);
      }
    });

    it('strictly parses 429 Retry-After header (1..4 digits, 1..3600 seconds)', async () => {
      const cases: Array<{ header: string | null; expected: number | null }> = [
        { header: '60', expected: 60 },
        { header: '3600', expected: 3600 },
        { header: '1', expected: 1 },
        { header: '0', expected: null },
        { header: '3601', expected: null },
        { header: '12345', expected: null },
        { header: ' 60 ', expected: null },
        { header: 'Wed, 21 Oct 2026 07:28:00 GMT', expected: null },
        { header: null, expected: null },
      ];

      for (const { header, expected } of cases) {
        const response = new Response(null, { status: 429 });
        if (header !== null) {
          vi.spyOn(response.headers, 'get').mockImplementation((name: string) => {
            if (name.toLowerCase() === 'retry-after') return header;
            return null;
          });
        }

        const fakeFetch = vi.fn().mockResolvedValue(response);

        const transport = createApiTransport({
          baseUrl: 'http://localhost:8000',
          fetch: fakeFetch,
          getAccessToken: async () => VALID_TOKEN,
        });

        try {
          await transport.request('/rate-limit');
          expect.unreachable('Should have thrown');
        } catch (err) {
          const transportErr = err as ApiTransportError;
          expect(transportErr.code).toBe('rate_limited');
          expect(transportErr.status).toBe(429);
          expect(transportErr.retryAfterSeconds).toBe(expected);
        }
      }
    });

    it('rejects redirected response or response with changed origin as protocol error', async () => {
      const redirectedResp = new Response(encoder.encode('{}'), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
      Object.defineProperty(redirectedResp, 'redirected', { value: true });

      const fakeFetch1 = vi.fn().mockResolvedValue(redirectedResp);
      const transport1 = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch1,
        getAccessToken: async () => VALID_TOKEN,
      });

      await expect(transport1.request('/redirect')).rejects.toMatchObject({
        code: 'protocol',
      });

      const changedOriginResp = new Response(encoder.encode('{}'), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
      Object.defineProperty(changedOriginResp, 'url', {
        value: 'http://evil.com/target',
      });

      const fakeFetch2 = vi.fn().mockResolvedValue(changedOriginResp);
      const transport2 = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch2,
        getAccessToken: async () => VALID_TOKEN,
      });

      await expect(transport2.request('/cross')).rejects.toMatchObject({
        code: 'protocol',
      });
    });

    it('rejects non-JSON Content-Type response as protocol error', async () => {
      const nonJsonResp = new Response(encoder.encode('<html><body>Hello</body></html>'), {
        status: 200,
        headers: { 'Content-Type': 'text/html' },
      });
      const fakeFetch = vi.fn().mockResolvedValue(nonJsonResp);
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      await expect(transport.request('/html')).rejects.toMatchObject({
        code: 'protocol',
      });
    });
  });

  // 6. Streaming Safety & Payload Bounds
  describe('Streaming Safety & Payload Bounds', () => {
    it('early rejects declared oversized Content-Length as protocol error', async () => {
      let cancelled = false;
      const stream = createStream([encoder.encode('{}')], () => {
        cancelled = true;
      });
      const fakeFetch = vi.fn().mockResolvedValue(
        new Response(stream, {
          status: 200,
          headers: {
            'Content-Type': 'application/json',
            'Content-Length': '2000000', // > 1 MiB
          },
        })
      );

      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      await expect(transport.request('/oversized-declared')).rejects.toMatchObject({
        code: 'protocol',
      });
      expect(cancelled).toBe(true);
    });

    it('bounds stream incrementally: cancels reader BEFORE appending when exceeding 1 MiB', async () => {
      let cancelled = false;
      let chunk4Pulled = false;
      const chunkSize = 500000;
      let index = 0;
      const stream = new ReadableStream<Uint8Array>(
        {
          pull(controller) {
            if (index === 0) {
              controller.enqueue(new Uint8Array(chunkSize));
              index++;
            } else if (index === 1) {
              controller.enqueue(new Uint8Array(chunkSize));
              index++;
            } else if (index === 2) {
              controller.enqueue(new Uint8Array(chunkSize));
              index++;
            } else {
              chunk4Pulled = true;
              controller.enqueue(new Uint8Array(chunkSize));
              controller.close();
            }
          },
          cancel() {
            cancelled = true;
          },
        },
        new CountQueuingStrategy({ highWaterMark: 0 })
      );

      const fakeFetch = vi.fn().mockResolvedValue(
        new Response(stream, {
          status: 200,
          headers: {
            'Content-Type': 'application/json',
            'Content-Length': '500', // False Content-Length
          },
        })
      );

      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      await expect(transport.request('/stream-overflow')).rejects.toMatchObject({
        code: 'protocol',
      });
      expect(cancelled).toBe(true);
      expect(chunk4Pulled).toBe(false);
    });

    it('rejects invalid UTF-8 bytes with fatal decoding error as protocol error', async () => {
      const invalidUtf8 = new Uint8Array([0xff, 0xff]);
      const fakeFetch = vi.fn().mockResolvedValue(
        new Response(createStream([invalidUtf8]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      await expect(transport.request('/invalid-utf8')).rejects.toMatchObject({
        code: 'protocol',
      });
    });

    it('rejects malformed JSON, zero-byte 200 response, and missing body as protocol error', async () => {
      const fakeFetch1 = vi.fn().mockResolvedValue(
        new Response(createStream([encoder.encode('{ invalid json ')]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );
      const transport1 = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch1,
        getAccessToken: async () => VALID_TOKEN,
      });
      await expect(transport1.request('/malformed')).rejects.toMatchObject({
        code: 'protocol',
      });

      const fakeFetch2 = vi.fn().mockResolvedValue(
        new Response(createStream([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );
      const transport2 = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch2,
        getAccessToken: async () => VALID_TOKEN,
      });
      await expect(transport2.request('/zero-bytes')).rejects.toMatchObject({
        code: 'protocol',
      });

      const nullBodyResponse = new Response(null, {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
      const fakeFetch3 = vi.fn().mockResolvedValue(nullBodyResponse);
      const transport3 = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch3,
        getAccessToken: async () => VALID_TOKEN,
      });
      await expect(transport3.request('/no-body')).rejects.toMatchObject({
        code: 'protocol',
      });
    });

    it('handles split multibyte UTF-8, zero-length chunks, and exact 1 MiB boundary', async () => {
      const part1 = encoder.encode('{"message":"');
      const euro1 = new Uint8Array([0xe2]);
      const zero = new Uint8Array(0);
      const euro2 = new Uint8Array([0x82]);
      const euro3 = new Uint8Array([0xac]);
      const part2 = encoder.encode('"}');

      const stream1 = createStream([part1, euro1, zero, euro2, euro3, part2]);
      const transport1 = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: vi.fn().mockResolvedValue(
          new Response(stream1, {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          })
        ),
        getAccessToken: async () => VALID_TOKEN,
      });

      const res1 = await transport1.request('/multibyte');
      expect(res1).toEqual({ message: '€' });

      const exactPrefix = '{"data":"';
      const exactSuffix = '"}';
      const fillLen = 1048576 - exactPrefix.length - exactSuffix.length;
      const exactPayload = exactPrefix + 'a'.repeat(fillLen) + exactSuffix;
      expect(encoder.encode(exactPayload).byteLength).toBe(1048576);

      const stream2 = createStream([encoder.encode(exactPayload)]);
      const transport2 = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: vi.fn().mockResolvedValue(
          new Response(stream2, {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          })
        ),
        getAccessToken: async () => VALID_TOKEN,
      });

      const res2 = await transport2.request('/exact-1mib');
      expect((res2 as any).data.length).toBe(fillLen);
    });
  });

  // 7. Deadlines, Abort & Lifecycle Cleanup
  describe('Deadlines, Abort & Lifecycle Cleanup', () => {
    it('pre-aborted signal throws aborted error immediately without calling getter or fetch', async () => {
      const controller = new AbortController();
      controller.abort();

      const getAccessToken = vi.fn().mockResolvedValue(VALID_TOKEN);
      const fakeFetch = vi.fn();
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken,
      });

      await expect(
        transport.request('/test', { signal: controller.signal })
      ).rejects.toMatchObject({ code: 'aborted' });

      expect(getAccessToken).not.toHaveBeenCalled();
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('caller abort during fetch rejects with aborted error and cancels signal', async () => {
      const controller = new AbortController();
      let fetchStartedResolve!: () => void;
      const fetchStarted = new Promise<void>((resolve) => {
        fetchStartedResolve = resolve;
      });
      let fetchSignal: AbortSignal | null | undefined;

      const fakeFetch = vi.fn((_url: URL | RequestInfo, init?: RequestInit) => {
        fetchSignal = init?.signal;
        fetchStartedResolve();
        return new Promise<Response>((_, reject) => {
          init?.signal?.addEventListener('abort', () => {
            reject(new DOMException('Aborted', 'AbortError'));
          });
        });
      });

      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      const reqPromise = transport.request('/test', { signal: controller.signal });
      await fetchStarted;
      expect(fakeFetch).toHaveBeenCalled();
      controller.abort();

      await expect(reqPromise).rejects.toMatchObject({ code: 'aborted' });
      expect(fetchSignal?.aborted).toBe(true);
    });

    it('timeout during fetch throws timeout error using fake timers', async () => {
      vi.useFakeTimers();

      let fetchStartedResolve!: () => void;
      const fetchStarted = new Promise<void>((resolve) => {
        fetchStartedResolve = resolve;
      });
      let fetchSignal: AbortSignal | null | undefined;

      const fakeFetch = vi.fn((_url: URL | RequestInfo, init?: RequestInit) => {
        fetchSignal = init?.signal;
        fetchStartedResolve();
        return new Promise<Response>(() => {});
      });
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        timeoutMs: 1000,
        getAccessToken: async () => VALID_TOKEN,
      });

      const reqPromise = transport.request('/test');
      const rejected = expect(reqPromise).rejects.toMatchObject({ code: 'timeout' });
      await fetchStarted;
      expect(fakeFetch).toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(1000);

      await rejected;
      expect(fetchSignal?.aborted).toBe(true);
    });

    it('timeout during token getter throws timeout and does not fetch', async () => {
      vi.useFakeTimers();

      let getterStartedResolve!: () => void;
      const getterStarted = new Promise<void>((resolve) => {
        getterStartedResolve = resolve;
      });

      const getAccessToken = vi.fn(() => {
        getterStartedResolve();
        return new Promise<string | null>(() => {});
      });
      const fakeFetch = vi.fn();
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        timeoutMs: 500,
        getAccessToken,
      });

      const reqPromise = transport.request('/test');
      const rejected = expect(reqPromise).rejects.toMatchObject({ code: 'timeout' });
      await getterStarted;
      await vi.advanceTimersByTimeAsync(500);

      await rejected;
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('caller abort during getter prevents subsequent fetch call', async () => {
      const controller = new AbortController();
      let resolveGetter: (val: string) => void;
      const getAccessToken = vi.fn(
        () =>
          new Promise<string>((resolve) => {
            resolveGetter = resolve;
          })
      );
      const fakeFetch = vi.fn();

      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken,
      });

      const reqPromise = transport.request('/test', { signal: controller.signal });
      controller.abort();
      resolveGetter!(VALID_TOKEN);

      await expect(reqPromise).rejects.toMatchObject({ code: 'aborted' });
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('timeout during stream reading cancels reader and throws timeout error', async () => {
      vi.useFakeTimers();

      let pullStartedResolve!: () => void;
      const pullStarted = new Promise<void>((resolve) => {
        pullStartedResolve = resolve;
      });

      let readerCancelled = false;
      const hangingStream = new ReadableStream<Uint8Array>(
        {
          pull() {
            pullStartedResolve();
            return new Promise(() => {});
          },
          cancel() {
            readerCancelled = true;
          },
        },
        new CountQueuingStrategy({ highWaterMark: 0 })
      );

      const fakeFetch = vi.fn().mockResolvedValue(
        new Response(hangingStream, {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      );

      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        timeoutMs: 1000,
        getAccessToken: async () => VALID_TOKEN,
      });

      const reqPromise = transport.request('/hanging-stream');
      const rejected = expect(reqPromise).rejects.toMatchObject({ code: 'timeout' });
      await pullStarted;
      await vi.advanceTimersByTimeAsync(1000);

      await rejected;
      expect(readerCancelled).toBe(true);
    });

    it('cleans up timers and abort listeners upon successful completion', async () => {
      const fakeFetch = vi.fn((_input: URL | RequestInfo, _init?: RequestInit) =>
        Promise.resolve(createJsonResponse({ ok: true }))
      );
      const controller = new AbortController();
      const removeSpy = vi.spyOn(controller.signal, 'removeEventListener');

      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      const res = await transport.request('/clean', { signal: controller.signal });
      expect(res).toEqual({ ok: true });
      expect(removeSpy).toHaveBeenCalled();
    });
  });

  describe('Coordinator boundary regressions', () => {
    it('rejects raw non-origin or noncanonical loopback bases before URL normalization', () => {
      for (const baseUrl of [
        'https:/api.example.com',
        'https://@api.example.com',
        'https://api.example.com\\',
        'https://api.example.com/a/..',
        'http://127.1:8000',
        'http://2130706433:8000',
        'http://[0:0:0:0:0:0:0:1]:8000',
      ]) {
        expect(() => createApiTransport({ baseUrl, fetch: vi.fn() })).toThrow(ApiTransportError);
      }
    });

    it('rejects explicit null option values instead of defaulting them', async () => {
      const fetch = vi.fn();
      const baseUrl = 'https://api.example.com';
      expect(() => createApiTransport({ baseUrl, fetch, timeoutMs: null as never })).toThrow(ApiTransportError);
      const api = createApiTransport({ baseUrl, fetch });
      await expect(api.request('/path', { method: null as never })).rejects.toMatchObject({ code: 'configuration' });
      await expect(api.request('/path', { auth: null as never })).rejects.toMatchObject({ code: 'configuration' });
      expect(fetch).not.toHaveBeenCalled();
    });

    it.each(['getter', 'fetch', 'serializer', 'reader'] as const)(
      'remaps a foreign typed error from the %s boundary without leaking its fields',
      async (boundary) => {
        const foreign = new ApiTransportError('unauthorized');
        foreign.message = 'PRIVATE_TRANSPORT_CALLBACK_CANARY';
        const brokenBody = new ReadableStream<Uint8Array>({ start: (controller) => controller.error(foreign) });
        const response = new Response(boundary === 'reader' ? brokenBody : null, {
          headers: { 'Content-Type': 'application/json' },
        });
        const api = createApiTransport({
          baseUrl: 'https://api.example.com',
          fetch: vi.fn(async () => {
            if (boundary === 'fetch') throw foreign;
            return response;
          }),
          getAccessToken: async () => {
            if (boundary === 'getter') throw foreign;
            return VALID_TOKEN;
          },
        });
        const body = boundary === 'serializer' ? { toJSON() { throw foreign; } } : undefined;
        const expected = { getter: 'unavailable', fetch: 'network', serializer: 'protocol', reader: 'protocol' } as const;
        await expect(api.request('/path', { method: 'POST', body })).rejects.toMatchObject({
          code: expected[boundary], message: ERROR_MESSAGES[expected[boundary]],
        });
      },
    );

    it('does not expose a response metadata callback exception', async () => {
      const response = new Response(null, { status: 204 });
      Object.defineProperty(response, 'status', { get() { throw new Error('PRIVATE_TRANSPORT_METADATA_CANARY'); } });
      const api = createApiTransport({ baseUrl: 'https://api.example.com', fetch: vi.fn().mockResolvedValue(response) });
      await expect(api.request('/path', { auth: 'none' })).rejects.toMatchObject({
        code: 'protocol', message: ERROR_MESSAGES.protocol,
      });
    });

    it('redacts foreign typed errors from configuration and request options', async () => {
      const foreign = new ApiTransportError('unauthorized');
      foreign.message = 'PRIVATE_TRANSPORT_OPTIONS_CANARY';
      const fail = () => { throw foreign; };
      const fetch = vi.fn();
      expect(() => createApiTransport({ get baseUrl(): string { return fail(); }, fetch }))
        .toThrow(ERROR_MESSAGES.configuration);
      const api = createApiTransport({ baseUrl: 'https://api.example.com', fetch });
      await expect(api.request('/path', { get auth(): 'none' { return fail(); } }))
        .rejects.toMatchObject({ code: 'configuration', message: ERROR_MESSAGES.configuration });
      expect(fetch).not.toHaveBeenCalled();
    });

    it('detaches the listener when caller signal registration partially fails', async () => {
      vi.useFakeTimers();
      const controller = new AbortController();
      const add = controller.signal.addEventListener.bind(controller.signal);
      vi.spyOn(controller.signal, 'addEventListener').mockImplementation((type, listener, opts) => {
        add(type, listener, opts);
        throw new Error('PRIVATE_TRANSPORT_SIGNAL_CANARY');
      });
      const remove = vi.spyOn(controller.signal, 'removeEventListener');
      const fetch = vi.fn();
      const api = createApiTransport({ baseUrl: 'https://api.example.com', fetch });
      await expect(api.request('/path', { auth: 'none', signal: controller.signal }))
        .rejects.toMatchObject({ code: 'configuration', message: ERROR_MESSAGES.configuration });
      expect(remove).toHaveBeenCalledOnce();
      expect(fetch).not.toHaveBeenCalled();
      expect(vi.getTimerCount()).toBe(0);
    });

    it.each(['typed-status', 'body-getter', 'bad-url', 'bad-media-type', 'retry-header'] as const)(
      'rejects invalid response metadata without leaking diagnostics: %s',
      async (boundary) => {
        const foreign = new ApiTransportError('unauthorized');
        foreign.message = 'PRIVATE_TRANSPORT_RESPONSE_CANARY';
        const response = new Response('{}', {
          status: boundary === 'retry-header' ? 429 : 200,
          headers: { 'Content-Type': boundary === 'bad-media-type' ? 'application/ bad+json' : 'application/json' },
        });
        if (boundary === 'typed-status' || boundary === 'body-getter') {
          Object.defineProperty(response, boundary === 'typed-status' ? 'status' : 'body', {
            get() { throw foreign; },
          });
        } else if (boundary === 'bad-url') {
          Object.defineProperty(response, 'url', { value: null });
        } else if (boundary === 'retry-header') {
          vi.spyOn(response.headers, 'get').mockImplementation(() => { throw foreign; });
        }
        const api = createApiTransport({ baseUrl: 'https://api.example.com', fetch: vi.fn().mockResolvedValue(response) });
        await expect(api.request('/path', { auth: 'none' })).rejects.toMatchObject({
          code: 'protocol', message: ERROR_MESSAGES.protocol,
        });
      },
    );

    it('rejects a non-byte typed array even when it supplies a Uint8Array tag', async () => {
      const wrongChunk = new Uint16Array([123, 125]);
      Object.defineProperty(wrongChunk, Symbol.toStringTag, { value: 'Uint8Array' });
      Object.defineProperty(wrongChunk, 'byteLength', { value: 2 });
      const body = new ReadableStream({ start(c) { c.enqueue(wrongChunk); c.close(); } });
      const response = new Response(body, { headers: { 'Content-Type': 'application/json' } });
      const api = createApiTransport({ baseUrl: 'https://api.example.com', fetch: vi.fn().mockResolvedValue(response) });
      await expect(api.request('/path', { auth: 'none' })).rejects.toMatchObject({ code: 'protocol' });
    });

    it('checks the monotonic deadline even when repeated empty reads never yield to timers', async () => {
      let now = 5;
      vi.spyOn(performance, 'now').mockImplementation(() => now);
      const cancel = vi.fn();
      const pull = vi.fn((controller: ReadableStreamDefaultController<Uint8Array>) => {
        now += 60;
        if (pull.mock.calls.length <= 3) controller.enqueue(new Uint8Array());
        else { controller.enqueue(new TextEncoder().encode('{}')); controller.close(); }
      });
      const response = new Response(new ReadableStream({ pull, cancel }, { highWaterMark: 0 }), {
        headers: { 'Content-Type': 'application/json' },
      });
      const api = createApiTransport({ baseUrl: 'https://api.example.com', fetch: vi.fn().mockResolvedValue(response), timeoutMs: 100 });
      await expect(api.request('/path', { auth: 'none' })).rejects.toMatchObject({ code: 'timeout' });
      expect(pull).toHaveBeenCalledTimes(2);
      expect(cancel).toHaveBeenCalledOnce();
    });

    it('does not call a getter when serialization synchronously aborts the request', async () => {
      const controller = new AbortController();
      const fetch = vi.fn();
      const getAccessToken = vi.fn().mockResolvedValue(VALID_TOKEN);
      const api = createApiTransport({ baseUrl: 'https://api.example.com', fetch, getAccessToken });
      await expect(api.request('/path', {
        method: 'POST', signal: controller.signal, body: { toJSON() { controller.abort(); return {}; } },
      })).rejects.toMatchObject({ code: 'aborted' });
      expect(getAccessToken).not.toHaveBeenCalled();
      expect(fetch).not.toHaveBeenCalled();
    });

    it('cancels an unconsumed response that arrives after an abort-ignoring fetch times out', async () => {
      vi.useFakeTimers();
      const cancel = vi.fn();
      const response = new Response(new ReadableStream({ cancel }));
      let resolveFetch!: (value: Response) => void;
      const fetch = vi.fn(() => new Promise<Response>((resolve) => { resolveFetch = resolve; }));
      const api = createApiTransport({ baseUrl: 'https://api.example.com', fetch, timeoutMs: 100 });
      const rejected = expect(api.request('/path', { auth: 'none' })).rejects.toMatchObject({ code: 'timeout' });
      await vi.advanceTimersByTimeAsync(100);
      await rejected;
      resolveFetch(response);
      await vi.advanceTimersByTimeAsync(0);
      expect(cancel).toHaveBeenCalledOnce();
      expect(vi.getTimerCount()).toBe(0);
    });
  });

  describe('normalizeBackendOrigin helper', () => {
    it('returns canonical origin outputs for valid base URLs', () => {
      // Mixed-case remote, default port (443) and trailing slash
      expect(normalizeBackendOrigin('HTTPS://API.Example.COM:443/')).toBe('https://api.example.com');
      expect(normalizeBackendOrigin('https://api.example.com/')).toBe('https://api.example.com');
      expect(normalizeBackendOrigin('https://api.example.com')).toBe('https://api.example.com');
      expect(normalizeBackendOrigin('HTTPS://Sub.Domain.Example.com:443')).toBe('https://sub.domain.example.com');

      // HTTPS nondefault port
      expect(normalizeBackendOrigin('https://api.example.com:8443')).toBe('https://api.example.com:8443');
      expect(normalizeBackendOrigin('https://api.example.com:8443/')).toBe('https://api.example.com:8443');

      // Loopback IPv4
      expect(normalizeBackendOrigin('http://127.0.0.1:8000')).toBe('http://127.0.0.1:8000');
      expect(normalizeBackendOrigin('http://127.0.0.1:8000/')).toBe('http://127.0.0.1:8000');
      expect(normalizeBackendOrigin('http://127.0.0.1')).toBe('http://127.0.0.1');
      expect(normalizeBackendOrigin('http://127.0.0.1/')).toBe('http://127.0.0.1');
      expect(normalizeBackendOrigin('http://localhost:8000')).toBe('http://localhost:8000');
      expect(normalizeBackendOrigin('http://localhost:8000/')).toBe('http://localhost:8000');
      expect(normalizeBackendOrigin('http://localhost')).toBe('http://localhost');
      expect(normalizeBackendOrigin('http://localhost:80/')).toBe('http://localhost');

      // Loopback IPv6
      expect(normalizeBackendOrigin('http://[::1]:8080')).toBe('http://[::1]:8080');
      expect(normalizeBackendOrigin('http://[::1]:8080/')).toBe('http://[::1]:8080');
      expect(normalizeBackendOrigin('http://[::1]')).toBe('http://[::1]');
      expect(normalizeBackendOrigin('http://[::1]/')).toBe('http://[::1]');
      expect(normalizeBackendOrigin('http://[::1]:80/')).toBe('http://[::1]');
    });

    it('refuses lexical aliases, userinfo, paths, query, fragment, and whitespace', () => {
      const invalidBases = [
        // Lexical aliases / non-canonical loopback / remote HTTP
        'http://127.1:8000',
        'http://2130706433:8000',
        'http://0177.0.0.1:8000',
        'http://[0:0:0:0:0:0:0:1]:8000',
        'http://example.com',
        'http://192.168.1.1',
        'https:/api.example.com',
        'https://@api.example.com',
        'https://api.example.com\\',
        'https://api.example.com/a/..',
        'ftp://localhost:8000',
        // Userinfo
        'http://user:pass@localhost:8000',
        'https://user:pass@api.example.com',
        'https://user@api.example.com',
        // Paths
        'http://localhost:8000/api',
        'https://api.example.com/subpath',
        'http://127.0.0.1:8000/foo/',
        // Query
        'http://localhost:8000?query=1',
        'https://api.example.com?query=1',
        // Fragment
        'http://localhost:8000#hash',
        'https://api.example.com#hash',
        // Whitespace
        ' http://localhost:8000',
        'http://localhost:8000 ',
        'https://api.example.com\n',
        'https://api.example.com\t',
        'http://local host:8000',
        'https://api.example.com ',
        '',
        '   ',
      ];

      for (const base of invalidBases) {
        expect(() => normalizeBackendOrigin(base)).toThrow(ApiTransportError);
      }
    });

    it('refuses an untrusted object without invoking its throwing toString', () => {
      let toStringCalled = false;
      const untrusted = {
        toString() {
          toStringCalled = true;
          throw new Error('toString must not be invoked');
        },
      };

      expect(() => normalizeBackendOrigin(untrusted as unknown as string)).toThrow(ApiTransportError);
      expect(toStringCalled).toBe(false);

      expect(() => normalizeBackendOrigin(null as unknown as string)).toThrow(ApiTransportError);
      expect(() => normalizeBackendOrigin(undefined as unknown as string)).toThrow(ApiTransportError);
      expect(() => normalizeBackendOrigin(12345 as unknown as string)).toThrow(ApiTransportError);
      expect(() => normalizeBackendOrigin(true as unknown as string)).toThrow(ApiTransportError);
      expect(() => normalizeBackendOrigin(Symbol('origin') as unknown as string)).toThrow(ApiTransportError);
    });

    it('throws fresh constant error with no cause or raw input attached', () => {
      const hostileString = 'CANARY_HOSTILE_INPUT_VALUE';
      const hostileObj = {
        toString() {
          throw new Error('CANARY_OBJECT_TOSTRING_ERROR');
        },
      };

      const errors = new Set<unknown>();
      for (const input of [hostileString, hostileObj as unknown as string, 'http://localhost:8000/path', 'ftp://localhost', hostileString]) {
        try {
          normalizeBackendOrigin(input);
          expect.unreachable('Should have thrown');
        } catch (err) {
          expect(err).toBeInstanceOf(ApiTransportError);
          const transportErr = err as ApiTransportError;
          expect(transportErr.code).toBe('configuration');
          expect(transportErr.message).toBe(ERROR_MESSAGES.configuration);
          expect(transportErr.status).toBeNull();
          expect(transportErr.retryAfterSeconds).toBeNull();
          expect('cause' in transportErr).toBe(false);
          expect(JSON.stringify(transportErr)).not.toContain('CANARY_');
          expect(errors.has(transportErr)).toBe(false);
          errors.add(transportErr);
        }
      }
    });

    it('matches transport request URL with helper output for public path', async () => {
      const baseUrl = 'HTTPS://API.Example.COM:8443/';
      const expectedOrigin = normalizeBackendOrigin(baseUrl);
      expect(expectedOrigin).toBe('https://api.example.com:8443');

      const publicPath = '/api/v1/public/status?check=1';
      const fakeFetch = vi.fn((_input: URL | RequestInfo, _init?: RequestInit) =>
        Promise.resolve(createJsonResponse({ ok: true }))
      );

      const transport = createApiTransport({
        baseUrl,
        fetch: fakeFetch,
      });

      const res = await transport.request(publicPath, { auth: 'none' });
      expect(res).toEqual({ ok: true });
      expect(fakeFetch).toHaveBeenCalledOnce();
      const calledUrl = fakeFetch.mock.calls[0][0];
      expect(calledUrl).toBe(`${expectedOrigin}${publicPath}`);
    });
  });

  describe('Binary Request Bodies with Explicit Content-Type', () => {
    it('sends an isolated Uint8Array copy with explicit Content-Type and preserves auth headers', async () => {
      const fakeFetch = vi.fn((_input: URL | RequestInfo, _init?: RequestInit) =>
        Promise.resolve(createJsonResponse({ id: 'doc-1' }))
      );
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      const payload = new Uint8Array([1, 2, 3, 4]);
      const res = await transport.request('/api/v1/documents?display_name=notes.txt', {
        method: 'POST',
        auth: 'required',
        contentType: 'text/plain',
        body: payload,
      });
      payload[0] = 99;

      expect(res).toEqual({ id: 'doc-1' });
      expect(fakeFetch).toHaveBeenCalledOnce();
      const init = fakeFetch.mock.calls[0][1] as RequestInit;
      expect((init.headers as Record<string, string>)['Content-Type']).toBe('text/plain');
      expect((init.headers as Record<string, string>)['Authorization']).toBe(`Bearer ${VALID_TOKEN}`);
      expect(init.body).toBeInstanceOf(Uint8Array);
      expect(Array.from(init.body as Uint8Array)).toEqual([1, 2, 3, 4]);
    });

    it('rejects invalid contentType, non-Uint8Array body, GET with contentType, and oversized binary body before fetch', async () => {
      const fakeFetch = vi.fn();
      const transport = createApiTransport({
        baseUrl: 'http://localhost:8000',
        fetch: fakeFetch,
        getAccessToken: async () => VALID_TOKEN,
      });

      const invalidCases = [
        { method: 'GET' as const, contentType: 'text/plain', body: new Uint8Array([1]) },
        { method: 'POST' as const, contentType: 'text/plain', body: undefined },
        { method: 'POST' as const, contentType: 'text/plain', body: { text: 'not bytes' } },
        { method: 'POST' as const, contentType: 'text/plain\r\nX-Injected: 1', body: new Uint8Array([1]) },
        { method: 'POST' as const, contentType: '', body: new Uint8Array([1]) },
        { method: 'POST' as const, contentType: 'application/pdf', body: new Uint8Array(1048577) },
      ];

      for (const options of invalidCases) {
        await expect(transport.request('/api/v1/documents', options)).rejects.toMatchObject({
          code: 'configuration',
        });
      }
      expect(fakeFetch).not.toHaveBeenCalled();
    });
  });
});
