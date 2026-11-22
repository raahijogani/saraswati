import {
  normalizeBackendOrigin,
  ApiTransportError,
  type CreateApiTransportOptions,
} from './transport';
import { createBackendTransport } from './backendTransport';
import { createAuthApi } from './auth';

export type BackendProbeOptions = {
  readonly fetch?: typeof globalThis.fetch;
  readonly timeoutMs?: number;
  readonly signal?: AbortSignal;
};

export type BackendProbeResult =
  | { readonly state: 'live'; readonly origin: string }
  | {
      readonly state: 'failed';
      readonly code: 'configuration' | 'aborted' | 'unreachable' | 'unexpected_response';
    };

/** Check public API liveness once, without credentials. Not an auth or DB readiness check. */
export async function probeBackendConnection(
  baseUrl: string,
  options?: BackendProbeOptions,
): Promise<BackendProbeResult> {
  let fetchFn: typeof globalThis.fetch | undefined;
  let timeoutMs: number | undefined;
  let callerSignal: AbortSignal | undefined;

  try {
    if (options !== undefined) {
      if (typeof options !== 'object' || options === null || Array.isArray(options)) {
        return { state: 'failed', code: 'configuration' };
      }
      fetchFn = options.fetch;
      timeoutMs = options.timeoutMs;
      callerSignal = options.signal;
    }
  } catch {
    return { state: 'failed', code: 'configuration' };
  }

  let canonicalOrigin: string;
  let authApi: ReturnType<typeof createAuthApi>;

  try {
    canonicalOrigin = normalizeBackendOrigin(baseUrl);

    const transportOptions: CreateApiTransportOptions = {
      baseUrl: canonicalOrigin,
    };
    if (fetchFn !== undefined) {
      transportOptions.fetch = fetchFn;
    }
    if (timeoutMs !== undefined) {
      transportOptions.timeoutMs = timeoutMs;
    }

    const transport = createBackendTransport(transportOptions);
    authApi = createAuthApi(transport);
  } catch {
    return { state: 'failed', code: 'configuration' };
  }

  try {
    await authApi.health(callerSignal);
    return { state: 'live', origin: canonicalOrigin };
  } catch (err: unknown) {
    if (err instanceof ApiTransportError) {
      switch (err.code) {
        case 'configuration':
          return { state: 'failed', code: 'configuration' };
        case 'aborted':
          return { state: 'failed', code: 'aborted' };
        case 'network':
        case 'timeout':
        case 'unavailable':
          return { state: 'failed', code: 'unreachable' };
        default:
          return { state: 'failed', code: 'unexpected_response' };
      }
    }
    return { state: 'failed', code: 'unexpected_response' };
  }
}
