export type ApiErrorCode =
  | 'configuration'
  | 'unauthorized'
  | 'rate_limited'
  | 'unavailable'
  | 'http'
  | 'network'
  | 'timeout'
  | 'aborted'
  | 'protocol';

export const ERROR_MESSAGES: Readonly<Record<ApiErrorCode, string>> = Object.freeze({
  configuration: 'Configuration error',
  unauthorized: 'Unauthorized',
  rate_limited: 'Rate limit exceeded',
  unavailable: 'Service unavailable',
  http: 'HTTP error',
  network: 'Network error',
  timeout: 'Request timed out',
  aborted: 'Request aborted',
  protocol: 'Protocol error',
});

const VALID_CODES = new Set<ApiErrorCode>([
  'configuration',
  'unauthorized',
  'rate_limited',
  'unavailable',
  'http',
  'network',
  'timeout',
  'aborted',
  'protocol',
]);

const CANONICAL_HTTP_HOSTNAMES = new Set(['localhost', '127.0.0.1', '[::1]']);
const TOKEN_REGEX = /^[A-Za-z0-9_-]{43,128}$/;
const MAX_RESPONSE_BYTES = 1048576; // 1 MiB
const ALLOWED_METHODS = new Set(['GET', 'POST', 'PUT', 'PATCH', 'DELETE'] as const);

export class ApiTransportError extends Error {
  readonly code: ApiErrorCode;
  readonly status: number | null;
  readonly retryAfterSeconds: number | null;
  override readonly name = 'ApiTransportError';

  constructor(
    code: unknown,
    status?: number | null,
    retryAfterSeconds?: number | null
  ) {
    const validCode: ApiErrorCode =
      typeof code === 'string' && VALID_CODES.has(code as ApiErrorCode)
        ? (code as ApiErrorCode)
        : 'protocol';

    super(ERROR_MESSAGES[validCode]);
    Object.setPrototypeOf(this, ApiTransportError.prototype);

    this.code = validCode;
    this.status =
      typeof status === 'number' &&
      Number.isInteger(status) &&
      status >= 100 &&
      status <= 599
        ? status
        : null;
    this.retryAfterSeconds =
      typeof retryAfterSeconds === 'number' &&
      Number.isInteger(retryAfterSeconds) &&
      retryAfterSeconds >= 1 &&
      retryAfterSeconds <= 3600
        ? retryAfterSeconds
        : null;
  }
}

export interface CreateApiTransportOptions {
  baseUrl: string;
  getAccessToken?: () => Promise<string | null>;
  fetch?: typeof globalThis.fetch;
  timeoutMs?: number;
}

export interface ApiRequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  body?: unknown;
  contentType?: string;
  auth?: 'required' | 'none';
  signal?: AbortSignal;
}

export interface ApiTransport {
  request(path: string, options?: ApiRequestOptions): Promise<unknown>;
}

const typedArrayPrototype = Object.getPrototypeOf(Uint8Array.prototype);
const typedArrayTag = Object.getOwnPropertyDescriptor(typedArrayPrototype, Symbol.toStringTag)!.get!;
const typedArrayByteLength = Object.getOwnPropertyDescriptor(typedArrayPrototype, 'byteLength')!.get!;
const JSON_MEDIA_TYPE = /^[!#$%&'*+.^_`|~0-9a-z-]+\/[!#$%&'*+.^_`|~0-9a-z-]+\+json$/;
const REQUEST_MEDIA_TYPE = /^[!#$%&'*+.^_`|~0-9a-z-]+\/[!#$%&'*+.^_`|~0-9a-z-]+(?:\s*;\s*[!#$%&'*+.^_`|~0-9a-z-]+=(?:[!#$%&'*+.^_`|~0-9a-z-]+|"[^"\r\n\\]*"))*$/i;

function isUint8Array(val: unknown): val is Uint8Array {
  return ArrayBuffer.isView(val) && typedArrayTag.call(val) === 'Uint8Array';
}

function isCallerAborted(signal: AbortSignal | undefined): boolean {
  try {
    if (signal === undefined) return false;
    const aborted = signal.aborted;
    if (typeof aborted !== 'boolean') throw new ApiTransportError('configuration');
    return aborted;
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function safeCancelBody(response: unknown): void {
  try {
    if (response && typeof response === 'object' && 'body' in response) {
      const body = (response as Response).body;
      if (body && typeof body.cancel === 'function') {
        const p = body.cancel();
        if (p && typeof p.catch === 'function') {
          p.catch(() => {});
        }
      }
    }
  } catch {
    // ignore
  }
}

function safeCancelReader(reader: ReadableStreamDefaultReader<Uint8Array> | null): void {
  if (reader) {
    try {
      const p = reader.cancel();
      if (p && typeof p.catch === 'function') {
        p.catch(() => {});
      }
    } catch {
      // ignore
    }
  }
}

function safeReleaseReader(reader: ReadableStreamDefaultReader<Uint8Array> | null): void {
  if (reader) {
    try {
      reader.releaseLock();
    } catch {
      // ignore
    }
  }
}

/**
 * Normalizes and validates a backend base URL into an origin string.
 *
 * This configuration check validates syntax and security constraints
 * (HTTPS origin-only, HTTP exact loopback only), but says nothing about
 * server reachability or trust.
 */
export function normalizeBackendOrigin(baseUrl: string): string {
  if (typeof baseUrl !== 'string') {
    throw new ApiTransportError('configuration');
  }

  const rawMatch = baseUrl.match(/^(https?):\/\/([^/?#\s\\@\x00-\x1f\x7f-\x9f]+)\/?$/i);
  if (!rawMatch) {
    throw new ApiTransportError('configuration');
  }
  const rawScheme = rawMatch[1].toLowerCase();
  const rawAuthority = rawMatch[2];

  if (rawScheme === 'http') {
    if (!/^(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?$/i.test(rawAuthority)) {
      throw new ApiTransportError('configuration');
    }
  }

  let parsedBase: URL;
  try {
    parsedBase = new URL(baseUrl);
  } catch {
    throw new ApiTransportError('configuration');
  }

  if (parsedBase.protocol !== 'http:' && parsedBase.protocol !== 'https:') {
    throw new ApiTransportError('configuration');
  }

  if (parsedBase.username || parsedBase.password) {
    throw new ApiTransportError('configuration');
  }

  if (parsedBase.search || parsedBase.hash) {
    throw new ApiTransportError('configuration');
  }

  if (parsedBase.pathname !== '' && parsedBase.pathname !== '/') {
    throw new ApiTransportError('configuration');
  }

  if (parsedBase.protocol === 'http:') {
    if (!CANONICAL_HTTP_HOSTNAMES.has(parsedBase.hostname)) {
      throw new ApiTransportError('configuration');
    }
  }

  const pinnedOrigin = parsedBase.origin;
  if (!pinnedOrigin || pinnedOrigin === 'null') {
    throw new ApiTransportError('configuration');
  }

  return pinnedOrigin;
}

export function createApiTransport(options: CreateApiTransportOptions): ApiTransport {
  if (!options || typeof options !== 'object') {
    throw new ApiTransportError('configuration');
  }

  let baseUrl: string;
  let timeoutMs: number;
  let fetchFn: typeof globalThis.fetch;
  let getAccessToken: (() => Promise<string | null>) | undefined;

  try {
    baseUrl = options.baseUrl;
    if (typeof baseUrl !== 'string') {
      throw new ApiTransportError('configuration');
    }

    const suppliedTimeout = options.timeoutMs;
    timeoutMs = suppliedTimeout === undefined ? 10000 : suppliedTimeout;
    if (
      typeof timeoutMs !== 'number' ||
      !Number.isInteger(timeoutMs) ||
      timeoutMs < 100 ||
      timeoutMs > 30000
    ) {
      throw new ApiTransportError('configuration');
    }

    const suppliedFetch = options.fetch;
    fetchFn = suppliedFetch === undefined ? globalThis.fetch : suppliedFetch;
    getAccessToken = options.getAccessToken;
    if (typeof fetchFn !== 'function' || (getAccessToken !== undefined && typeof getAccessToken !== 'function')) {
      throw new ApiTransportError('configuration');
    }
  } catch {
    throw new ApiTransportError('configuration');
  }

  const pinnedOrigin = normalizeBackendOrigin(baseUrl);

  return {
    async request(path: string, requestOptions?: ApiRequestOptions): Promise<unknown> {
      if (typeof path !== 'string') {
        throw new ApiTransportError('configuration');
      }

      if (!path.startsWith('/') || path.startsWith('//')) {
        throw new ApiTransportError('configuration');
      }

      if (path.includes('\\') || path.includes('#') || /[\s\x00-\x1f\x7f-\x9f]/.test(path)) {
        throw new ApiTransportError('configuration');
      }

      let targetUrl: URL;
      try {
        targetUrl = new URL(path, pinnedOrigin);
      } catch {
        throw new ApiTransportError('configuration');
      }

      if (targetUrl.origin !== pinnedOrigin) {
        throw new ApiTransportError('configuration');
      }

      let method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
      let auth: 'required' | 'none';
      let callerSignal: AbortSignal | undefined;
      let bodyOption: unknown = undefined;
      let contentTypeOption: string | undefined = undefined;

      try {
        if (requestOptions !== undefined) {
          if (typeof requestOptions !== 'object' || requestOptions === null) {
            throw new ApiTransportError('configuration');
          }

          const suppliedMethod = requestOptions.method;
          method = suppliedMethod === undefined ? 'GET' : suppliedMethod;
          if (!ALLOWED_METHODS.has(method)) {
            throw new ApiTransportError('configuration');
          }

          const suppliedAuth = requestOptions.auth;
          auth = suppliedAuth === undefined ? 'required' : suppliedAuth;
          if (auth !== 'required' && auth !== 'none') {
            throw new ApiTransportError('configuration');
          }

          bodyOption = requestOptions.body;
          if (method === 'GET' && bodyOption !== undefined) {
            throw new ApiTransportError('configuration');
          }

          const suppliedContentType = requestOptions.contentType;
          if (suppliedContentType !== undefined) {
            if (
              method === 'GET' ||
              bodyOption === undefined ||
              typeof suppliedContentType !== 'string' ||
              suppliedContentType.length === 0 ||
              suppliedContentType.length > 128 ||
              !REQUEST_MEDIA_TYPE.test(suppliedContentType) ||
              !isUint8Array(bodyOption) ||
              typedArrayByteLength.call(bodyOption) > MAX_RESPONSE_BYTES
            ) {
              throw new ApiTransportError('configuration');
            }
            contentTypeOption = suppliedContentType;
          }

          callerSignal = requestOptions.signal;
          if (callerSignal !== undefined && (
            callerSignal === null || typeof callerSignal !== 'object' ||
            typeof callerSignal.addEventListener !== 'function' ||
            typeof callerSignal.removeEventListener !== 'function'
          )) {
            throw new ApiTransportError('configuration');
          }
        } else {
          method = 'GET';
          auth = 'required';
        }
      } catch {
        throw new ApiTransportError('configuration');
      }
      if (isCallerAborted(callerSignal)) throw new ApiTransportError('aborted');

      let requestBody: BodyInit | undefined;
      let requestContentType: string | undefined;
      if (bodyOption !== undefined) {
        if (contentTypeOption !== undefined) {
          try {
            if (!isUint8Array(bodyOption)) throw new ApiTransportError('configuration');
            requestBody = new Uint8Array(bodyOption);
            requestContentType = contentTypeOption;
          } catch {
            if (isCallerAborted(callerSignal)) throw new ApiTransportError('aborted');
            throw new ApiTransportError('configuration');
          }
        } else {
          try {
            const serializedBody = JSON.stringify(bodyOption);
            if (serializedBody === undefined) throw new ApiTransportError('protocol');
            requestBody = serializedBody;
            requestContentType = 'application/json';
          } catch {
            if (isCallerAborted(callerSignal)) throw new ApiTransportError('aborted');
            throw new ApiTransportError('protocol');
          }
        }
      }
      if (isCallerAborted(callerSignal)) throw new ApiTransportError('aborted');

      const controller = new AbortController();
      let cancellationReason: 'timeout' | 'caller' | null = null;
      let rejectAbort: ((err: ApiTransportError) => void) | null = null;
      let timerId: ReturnType<typeof setTimeout> | null = null;
      let callerListener: (() => void) | null = null;
      let activeReader: ReadableStreamDefaultReader<Uint8Array> | null = null;
      let cancelReaderCalled = false;
      let deadline = 0;

      function bestEffortCancelActiveReader(): void {
        if (activeReader && !cancelReaderCalled) {
          cancelReaderCalled = true;
          safeCancelReader(activeReader);
        }
      }

      function triggerCancellation(reason: 'timeout' | 'caller'): void {
        if (cancellationReason !== null) return;
        cancellationReason = reason;
        try {
          controller.abort();
        } catch {
          // ignore
        }
        bestEffortCancelActiveReader();
        if (rejectAbort) {
          rejectAbort(new ApiTransportError(reason === 'timeout' ? 'timeout' : 'aborted'));
        }
      }

      const abortPromise = new Promise<never>((_, reject) => {
        rejectAbort = reject;
      });
      abortPromise.catch(() => {});

      function wasCancelled(): boolean {
        // A stream can resolve every read in a microtask, starving the timer.
        if (cancellationReason === null && performance.now() >= deadline) {
          triggerCancellation('timeout');
        }
        return cancellationReason !== null;
      }

      const executeRequest = async (): Promise<unknown> => {
        if (wasCancelled()) return;
        let token: string | null = null;
        if (auth === 'required') {
          if (!getAccessToken) {
            throw new ApiTransportError('unauthorized');
          }
          let rawToken: string | null;
          try {
            rawToken = await getAccessToken();
          } catch {
            if (wasCancelled()) return;
            throw new ApiTransportError('unavailable');
          }
          if (wasCancelled()) return;
          if (typeof rawToken !== 'string' || !TOKEN_REGEX.test(rawToken)) {
            throw new ApiTransportError('unauthorized');
          }
          token = rawToken;
        }

        if (wasCancelled()) return;

        const headers: Record<string, string> = {
          Accept: 'application/json',
        };
        if (auth === 'required' && token) {
          headers['Authorization'] = `Bearer ${token}`;
        }
        if (requestBody !== undefined && requestContentType !== undefined) {
          headers['Content-Type'] = requestContentType;
        }

        const fetchOptions: RequestInit = {
          method,
          headers,
          body: requestBody,
          credentials: 'omit',
          cache: 'no-store',
          redirect: 'error',
          referrerPolicy: 'no-referrer',
          signal: controller.signal,
        };

        let response: Response;
        try {
          response = await fetchFn(targetUrl.href, fetchOptions);
        } catch {
          if (wasCancelled()) return;
          throw new ApiTransportError('network');
        }

        if (wasCancelled()) {
          safeCancelBody(response);
          return;
        }

        let status: number;
        try {
          if (!response || typeof response !== 'object') throw new ApiTransportError('protocol');
          status = response.status;
          const redirected = response.redirected;
          const responseUrl = response.url;
          if (
            typeof status !== 'number' || !Number.isInteger(status) || status < 100 || status > 599 ||
            redirected !== false || typeof responseUrl !== 'string' ||
            (responseUrl !== '' && new URL(responseUrl).origin !== pinnedOrigin)
          ) {
            throw new ApiTransportError('protocol');
          }
        } catch {
          safeCancelBody(response);
          if (wasCancelled()) return;
          throw new ApiTransportError('protocol');
        }

        if (wasCancelled()) {
          safeCancelBody(response);
          return;
        }

        if (status < 200 || status >= 300) {
          safeCancelBody(response);
          if (wasCancelled()) return;
          if (status === 401) {
            throw new ApiTransportError('unauthorized', 401);
          }
          if (status === 429) {
            let retryAfterSeconds: number | null = null;
            try {
              const retryHeader = response.headers.get('Retry-After');
              if (typeof retryHeader === 'string' && /^[0-9]{1,4}$/.test(retryHeader)) {
                const val = parseInt(retryHeader, 10);
                if (val >= 1 && val <= 3600) {
                  retryAfterSeconds = val;
                }
              }
            } catch {
              if (wasCancelled()) return;
              throw new ApiTransportError('protocol');
            }
            if (wasCancelled()) return;
            throw new ApiTransportError('rate_limited', 429, retryAfterSeconds);
          }
          if (status === 503) {
            throw new ApiTransportError('unavailable', 503);
          }
          throw new ApiTransportError('http', status);
        }

        if (status === 204) {
          safeCancelBody(response);
          if (wasCancelled()) return;
          return null;
        }

        let contentType: string | null = null;
        let declaredContentLength: string | null = null;

        try {
          const headers = response.headers;
          contentType = headers.get('Content-Type');
          declaredContentLength = headers.get('Content-Length');
          if (declaredContentLength !== null && typeof declaredContentLength !== 'string') {
            throw new ApiTransportError('protocol');
          }
        } catch {
          safeCancelBody(response);
          if (wasCancelled()) return;
          throw new ApiTransportError('protocol');
        }
        if (wasCancelled()) {
          safeCancelBody(response);
          return;
        }

        if (!contentType || typeof contentType !== 'string') {
          safeCancelBody(response);
          throw new ApiTransportError('protocol');
        }
        const mediaType = contentType.split(';')[0].trim().toLowerCase();
        const isJson = mediaType === 'application/json' || JSON_MEDIA_TYPE.test(mediaType);
        const isDocumentContent =
          /^\/api\/v1\/documents\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\/content$/.test(path) &&
          (mediaType === 'application/pdf' ||
            mediaType === 'text/plain' ||
            mediaType === 'text/markdown');
        if (!isJson && !isDocumentContent) {
          safeCancelBody(response);
          throw new ApiTransportError('protocol');
        }

        if (declaredContentLength && /^[0-9]+$/.test(declaredContentLength.trim())) {
          const len = parseInt(declaredContentLength.trim(), 10);
          if (len > MAX_RESPONSE_BYTES) {
            safeCancelBody(response);
            throw new ApiTransportError('protocol');
          }
        }

        let reader: ReadableStreamDefaultReader<Uint8Array>;
        try {
          const body = response.body;
          if (body === null) throw new ApiTransportError('protocol');
          reader = body.getReader();
        } catch {
          safeCancelBody(response);
          if (wasCancelled()) return;
          throw new ApiTransportError('protocol');
        }
        activeReader = reader;

        const buffer = new Uint8Array(MAX_RESPONSE_BYTES);
        let totalBytes = 0;
        try {
          while (!wasCancelled()) {
            const result = await reader.read();
            if (wasCancelled()) return;
            const done = result.done;
            if (done === true) break;
            const chunk = result.value;
            if (done !== false || !isUint8Array(chunk)) throw new ApiTransportError('protocol');
            const byteLength: number = typedArrayByteLength.call(chunk);
            if (byteLength > MAX_RESPONSE_BYTES - totalBytes) throw new ApiTransportError('protocol');
            if (byteLength === 0) continue;
            buffer.set(chunk, totalBytes);
            totalBytes += byteLength;
          }
          if (wasCancelled()) {
            bestEffortCancelActiveReader();
            return;
          }
        } catch {
          bestEffortCancelActiveReader();
          if (wasCancelled()) return;
          throw new ApiTransportError('protocol');
        } finally {
          safeReleaseReader(reader);
          activeReader = null;
        }

        if (wasCancelled()) return;

        if (totalBytes === 0) {
          throw new ApiTransportError('protocol');
        }

        const populated = buffer.subarray(0, totalBytes);
        if (isDocumentContent) {
          return {
            content_type: mediaType,
            bytes: new Uint8Array(populated),
          };
        }
        let text: string;
        try {
          const decoder = new TextDecoder('utf-8', { fatal: true });
          text = decoder.decode(populated);
        } catch {
          throw new ApiTransportError('protocol');
        }

        let parsed: unknown;
        try {
          parsed = JSON.parse(text);
        } catch {
          throw new ApiTransportError('protocol');
        }

        return parsed;
      };

      try {
        if (callerSignal) {
          callerListener = () => triggerCancellation('caller');
          try {
            callerSignal.addEventListener('abort', callerListener, { once: true });
          } catch {
            throw new ApiTransportError('configuration');
          }
          if (isCallerAborted(callerSignal)) triggerCancellation('caller');
          if (cancellationReason !== null) return await abortPromise;
        }
        deadline = performance.now() + timeoutMs;
        timerId = setTimeout(() => triggerCancellation('timeout'), timeoutMs);
        return await Promise.race([abortPromise, executeRequest()]);
      } finally {
        if (timerId !== null) {
          clearTimeout(timerId);
          timerId = null;
        }
        if (callerSignal && callerListener) {
          try {
            callerSignal.removeEventListener('abort', callerListener);
          } catch {
            // ignore
          }
        }
      }
    },
  };
}
