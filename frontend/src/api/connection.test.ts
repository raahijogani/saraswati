import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import {
  probeBackendConnection,
  type BackendProbeOptions,
  type BackendProbeResult,
} from './connection';

describe('probeBackendConnection', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  function createLiveJsonResponse(): Response {
    return new Response(JSON.stringify({ status: 'ok' }), {
      status: 200,
      headers: {
        'Content-Type': 'application/json',
      },
    });
  }

  // =========================================================================
  // 1. Canonical targets, HTTP method, headers, credentials, and live payload
  // =========================================================================
  describe('Canonical targets, methods, headers, and credentials', () => {
    it('probes local loopback http target with GET /health, no Auth/Cookie, omit credentials, returning live state and canonical origin', async () => {
      let capturedUrl: string | undefined;
      let capturedInit: RequestInit | undefined;

      const fakeFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        capturedUrl = typeof input === 'string' ? input : input.toString();
        capturedInit = init;
        return createLiveJsonResponse();
      });

      const result: BackendProbeResult = await probeBackendConnection(
        'http://localhost:8000',
        { fetch: fakeFetch }
      );

      expect(result).toEqual({
        state: 'live',
        origin: 'http://localhost:8000',
      });
      expect(fakeFetch).toHaveBeenCalledTimes(1);
      expect(capturedUrl).toBe('http://localhost:8000/health');
      expect(capturedInit?.method).toBe('GET');
      expect(capturedInit?.credentials).toBe('omit');
      expect(capturedInit?.cache).toBe('no-store');
      expect(capturedInit?.redirect).toBe('error');
      expect(capturedInit?.referrerPolicy).toBe('no-referrer');

      const headers = capturedInit?.headers as Record<string, string>;
      expect(headers).toBeDefined();
      expect(headers['Accept']).toBe('application/json');
      expect(headers['Authorization']).toBeUndefined();
      expect(headers['Cookie']).toBeUndefined();
    });

    it('probes local 127.0.0.1 loopback target and normalizes trailing slash', async () => {
      let capturedUrl: string | undefined;

      const fakeFetch = vi.fn(async (input: RequestInfo | URL) => {
        capturedUrl = typeof input === 'string' ? input : input.toString();
        return createLiveJsonResponse();
      });

      const result = await probeBackendConnection('http://127.0.0.1:8000/', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({
        state: 'live',
        origin: 'http://127.0.0.1:8000',
      });
      expect(capturedUrl).toBe('http://127.0.0.1:8000/health');
    });

    it('probes local IPv6 [::1] loopback target', async () => {
      let capturedUrl: string | undefined;

      const fakeFetch = vi.fn(async (input: RequestInfo | URL) => {
        capturedUrl = typeof input === 'string' ? input : input.toString();
        return createLiveJsonResponse();
      });

      const result = await probeBackendConnection('http://[::1]:9000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({
        state: 'live',
        origin: 'http://[::1]:9000',
      });
      expect(capturedUrl).toBe('http://[::1]:9000/health');
    });

    it('probes remote HTTPS target and normalizes origin', async () => {
      let capturedUrl: string | undefined;

      const fakeFetch = vi.fn(async (input: RequestInfo | URL) => {
        capturedUrl = typeof input === 'string' ? input : input.toString();
        return createLiveJsonResponse();
      });

      const result = await probeBackendConnection('https://api.saraswati.study/', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({
        state: 'live',
        origin: 'https://api.saraswati.study',
      });
      expect(capturedUrl).toBe('https://api.saraswati.study/health');
    });

    it('works with undefined options using global fetch', async () => {
      const originalFetch = globalThis.fetch;
      const fakeFetch = vi.fn(async () => createLiveJsonResponse());
      globalThis.fetch = fakeFetch as any;

      try {
        const result = await probeBackendConnection('http://localhost:8000');
        expect(result).toEqual({
          state: 'live',
          origin: 'http://localhost:8000',
        });
        expect(fakeFetch).toHaveBeenCalledTimes(1);
      } finally {
        globalThis.fetch = originalFetch;
      }
    });
  });

  // =========================================================================
  // 2. Invalid / noncanonical origin failures before fetch
  // =========================================================================
  describe('Invalid and noncanonical origin handling', () => {
    it('rejects remote HTTP origin before fetch', async () => {
      const fakeFetch = vi.fn();
      const result = await probeBackendConnection('http://api.saraswati.study', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'configuration' });
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('rejects private non-loopback IP HTTP origin before fetch', async () => {
      const fakeFetch = vi.fn();
      const result = await probeBackendConnection('http://192.168.1.50:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'configuration' });
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('rejects unsupported schemes before fetch', async () => {
      const fakeFetch = vi.fn();

      for (const badScheme of [
        'ftp://localhost:8000',
        'ws://localhost:8000',
        'file:///etc/hosts',
        'javascript:alert(1)',
      ]) {
        const result = await probeBackendConnection(badScheme, { fetch: fakeFetch });
        expect(result).toEqual({ state: 'failed', code: 'configuration' });
        expect(fakeFetch).not.toHaveBeenCalled();
      }
    });

    it('rejects URLs with paths, queries, hashes, or credentials before fetch', async () => {
      const fakeFetch = vi.fn();

      for (const badUrl of [
        'http://localhost:8000/api',
        'http://localhost:8000?query=1',
        'http://localhost:8000#section',
        'https://user:pass@api.saraswati.study',
        'not-a-url',
        '',
      ]) {
        const result = await probeBackendConnection(badUrl, { fetch: fakeFetch });
        expect(result).toEqual({ state: 'failed', code: 'configuration' });
        expect(fakeFetch).not.toHaveBeenCalled();
      }
    });

    it('rejects non-string baseUrl before fetch without throwing', async () => {
      const fakeFetch = vi.fn();

      for (const badBaseUrl of [
        123 as any,
        null as any,
        undefined as any,
        {} as any,
        [] as any,
      ]) {
        const result = await probeBackendConnection(badBaseUrl, { fetch: fakeFetch });
        expect(result).toEqual({ state: 'failed', code: 'configuration' });
        expect(fakeFetch).not.toHaveBeenCalled();
      }
    });
  });

  // =========================================================================
  // 3. Raw options and getter throws (fails before fetch, no throw/canary echo)
  // =========================================================================
  describe('Raw options and getter throws', () => {
    it('rejects null, primitive, and array options before fetch', async () => {
      const fakeFetch = vi.fn();

      for (const badOptions of [
        null as any,
        'string' as any,
        123 as any,
        true as any,
        [] as any,
      ]) {
        const result = await probeBackendConnection('http://localhost:8000', badOptions);
        expect(result).toEqual({ state: 'failed', code: 'configuration' });
        expect(fakeFetch).not.toHaveBeenCalled();
      }
    });

    it('catches fetch getter throw and returns configuration failure without rethrowing or echoing canary', async () => {
      const fakeFetch = vi.fn();
      const options: BackendProbeOptions = {
        get fetch(): typeof globalThis.fetch {
          throw new Error('canary fetch getter exception');
        },
      };

      const result = await probeBackendConnection('http://localhost:8000', options);
      expect(result).toEqual({ state: 'failed', code: 'configuration' });
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('catches timeoutMs getter throw and returns configuration failure without rethrowing or echoing canary', async () => {
      const fakeFetch = vi.fn();
      const options: BackendProbeOptions = {
        fetch: fakeFetch,
        get timeoutMs(): number {
          throw new Error('canary timeoutMs getter exception');
        },
      };

      const result = await probeBackendConnection('http://localhost:8000', options);
      expect(result).toEqual({ state: 'failed', code: 'configuration' });
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('catches signal getter throw and returns configuration failure without rethrowing or echoing canary', async () => {
      const fakeFetch = vi.fn();
      const options: BackendProbeOptions = {
        fetch: fakeFetch,
        get signal(): AbortSignal {
          throw new Error('canary signal getter exception');
        },
      };

      const result = await probeBackendConnection('http://localhost:8000', options);
      expect(result).toEqual({ state: 'failed', code: 'configuration' });
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('rejects invalid timeoutMs value bounds before fetch', async () => {
      const fakeFetch = vi.fn();

      for (const badTimeout of [-10, 50, 35000, 1000.5, '5000' as any]) {
        const result = await probeBackendConnection('http://localhost:8000', {
          fetch: fakeFetch,
          timeoutMs: badTimeout,
        });
        expect(result).toEqual({ state: 'failed', code: 'configuration' });
        expect(fakeFetch).not.toHaveBeenCalled();
      }
    });

    it('rejects non-callable fetch before network access', async () => {
      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: 'not-a-function' as any,
      });
      expect(result).toEqual({ state: 'failed', code: 'configuration' });
    });
  });

  // =========================================================================
  // 4. Injected extra token getter never touched
  // =========================================================================
  describe('Injected extra properties and token getter isolation', () => {
    it('never reads or invokes injected getAccessToken getter or extra properties', async () => {
      const tokenGetter = vi.fn(() => {
        throw new Error('injected token getter was executed');
      });
      const extraGetter = vi.fn(() => {
        throw new Error('injected extra property getter was executed');
      });

      const fakeFetch = vi.fn(async () => createLiveJsonResponse());

      const maliciousOptions = {
        fetch: fakeFetch,
        get getAccessToken() {
          return tokenGetter();
        },
        get token() {
          return extraGetter();
        },
        get headers() {
          return extraGetter();
        },
        get credentials() {
          return extraGetter();
        },
      } as unknown as BackendProbeOptions;

      const result = await probeBackendConnection(
        'http://localhost:8000',
        maliciousOptions
      );

      expect(result).toEqual({
        state: 'live',
        origin: 'http://localhost:8000',
      });
      expect(fakeFetch).toHaveBeenCalledTimes(1);
      expect(tokenGetter).not.toHaveBeenCalled();
      expect(extraGetter).not.toHaveBeenCalled();
    });
  });

  // =========================================================================
  // 5. Malformed, non-JSON success, HTTP statuses (401, 429, 503), rejected fetch
  // =========================================================================
  describe('Response payloads, error statuses, and network rejections', () => {
    it('maps non-JSON 200 response to unexpected_response', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response('OK', {
          status: 200,
          headers: { 'Content-Type': 'text/plain' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
      expect(fakeFetch).toHaveBeenCalledTimes(1);
    });

    it('maps HTML 200 response to unexpected_response', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response('<!DOCTYPE html><html><body>ok</body></html>', {
          status: 200,
          headers: { 'Content-Type': 'text/html' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
    });

    it('maps malformed JSON 200 response to unexpected_response', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response('{ invalid json', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
    });

    it('rejects a JSON body over the transport byte limit without retrying', async () => {
      const fakeFetch = vi.fn(async () => new Response(' '.repeat(1024 * 1024) + '{"status":"ok"}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }));
      const result = await probeBackendConnection('http://localhost:8000', { fetch: fakeFetch });
      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
      expect(fakeFetch).toHaveBeenCalledTimes(1);
    });

    it('maps JSON with non-ok status to unexpected_response', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response(JSON.stringify({ status: 'degraded' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
    });

    it('maps JSON with extra unexpected keys to unexpected_response', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response(JSON.stringify({ status: 'ok', extra_field: 123 }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
    });

    it('maps 401 Unauthorized to unexpected_response', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response(JSON.stringify({ detail: 'Unauthorized' }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
    });

    it('maps 429 Rate Limited to unexpected_response', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response(JSON.stringify({ detail: 'Too many requests' }), {
          status: 429,
          headers: {
            'Content-Type': 'application/json',
            'Retry-After': '30',
          },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
    });

    it('maps other HTTP error statuses (500) to unexpected_response', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response(JSON.stringify({ detail: 'Internal error' }), {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
    });

    it('maps 503 Service Unavailable to unreachable', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response(JSON.stringify({ detail: 'Unavailable' }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unreachable' });
    });

    it('maps rejected fetch (network error) to unreachable', async () => {
      const fakeFetch = vi.fn(async () => {
        throw new TypeError('Failed to fetch (ECONNREFUSED)');
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unreachable' });
    });
  });

  // =========================================================================
  // 6. Timeout handling (deterministic fake clock and short bounded real clock)
  // =========================================================================
  describe('Timeout handling', () => {
    it('maps timeout to unreachable using deterministic fake clock', async () => {
      vi.useFakeTimers();

      let fetchStartedResolve!: () => void;
      const fetchStarted = new Promise<void>((resolve) => {
        fetchStartedResolve = resolve;
      });

      const fakeFetch = vi.fn((_url: RequestInfo | URL) => {
        fetchStartedResolve();
        return new Promise<Response>(() => {});
      });

      const probePromise = probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
        timeoutMs: 1000,
      });

      await fetchStarted;
      expect(fakeFetch).toHaveBeenCalledTimes(1);

      await vi.advanceTimersByTimeAsync(1000);

      const result = await probePromise;
      expect(result).toEqual({ state: 'failed', code: 'unreachable' });
    });

    it('maps timeout to unreachable using short bounded real clock', async () => {
      const fakeFetch = vi.fn((_url: RequestInfo | URL, init?: RequestInit) => {
        return new Promise<Response>((_, reject) => {
          init?.signal?.addEventListener('abort', () => {
            reject(new DOMException('Aborted', 'AbortError'));
          });
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
        timeoutMs: 100,
      });

      expect(result).toEqual({ state: 'failed', code: 'unreachable' });
    });
  });

  // =========================================================================
  // 7. Abort handling (pre-abort and in-flight abort)
  // =========================================================================
  describe('Abort handling', () => {
    it('skips fetch when signal is pre-aborted and returns aborted', async () => {
      const fakeFetch = vi.fn();
      const controller = new AbortController();
      controller.abort();

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
        signal: controller.signal,
      });

      expect(result).toEqual({ state: 'failed', code: 'aborted' });
      expect(fakeFetch).not.toHaveBeenCalled();
    });

    it('maps in-flight abort to aborted', async () => {
      const controller = new AbortController();
      let requestSignal: AbortSignal | null | undefined;
      const fakeFetch = vi.fn((_url: RequestInfo | URL, init?: RequestInit) => {
        requestSignal = init?.signal;
        return new Promise<Response>((_, reject) => {
          requestSignal?.addEventListener('abort', () => {
            reject(new DOMException('Aborted', 'AbortError'));
          }, { once: true });
        });
      });

      const pending = probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
        signal: controller.signal,
      });
      expect(fakeFetch).toHaveBeenCalledTimes(1);
      expect(requestSignal?.aborted).toBe(false);
      controller.abort();
      expect(await pending).toEqual({ state: 'failed', code: 'aborted' });
      expect(requestSignal?.aborted).toBe(true);
    });

    it('maps invalid signal object to configuration failure', async () => {
      const fakeFetch = vi.fn();
      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
        signal: {} as any,
      });

      expect(result).toEqual({ state: 'failed', code: 'configuration' });
      expect(fakeFetch).not.toHaveBeenCalled();
    });
  });

  // =========================================================================
  // 8. One fetch per call, no retries, and no raw payload diagnostics
  // =========================================================================
  describe('One fetch per call, no retries, and strict response record shape', () => {
    it('executes exactly one fetch per call and does not retry on network failures', async () => {
      const fakeFetch = vi.fn(async () => {
        throw new TypeError('Network error');
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unreachable' });
      expect(fakeFetch).toHaveBeenCalledTimes(1);
    });

    it('executes exactly one fetch per call and does not retry on 503 failures', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response(JSON.stringify({ detail: 'Service Unavailable' }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unreachable' });
      expect(fakeFetch).toHaveBeenCalledTimes(1);
    });

    it('executes exactly one fetch per call and does not retry on 429 failures', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response(JSON.stringify({ detail: 'Rate Limited' }), {
          status: 429,
          headers: { 'Content-Type': 'application/json' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
      expect(fakeFetch).toHaveBeenCalledTimes(1);
    });

    it('never leaks error objects, raw input, response details, or origin in failed results', async () => {
      const fakeFetch = vi.fn(async () => {
        return new Response('secret server internal traceback', {
          status: 500,
          headers: { 'Content-Type': 'text/plain' },
        });
      });

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({ state: 'failed', code: 'unexpected_response' });
      expect(Object.keys(result).sort()).toEqual(['code', 'state']);
      expect('origin' in result).toBe(false);
      expect('error' in result).toBe(false);
      expect('message' in result).toBe(false);
      expect('detail' in result).toBe(false);
      expect('details' in result).toBe(false);
      expect('cause' in result).toBe(false);
      expect('raw' in result).toBe(false);
    });

    it('only contains state and canonical origin in live result', async () => {
      const fakeFetch = vi.fn(async () => createLiveJsonResponse());

      const result = await probeBackendConnection('http://localhost:8000', {
        fetch: fakeFetch,
      });

      expect(result).toEqual({
        state: 'live',
        origin: 'http://localhost:8000',
      });
      expect(Object.keys(result).sort()).toEqual(['origin', 'state']);
    });
  });
});
