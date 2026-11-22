import {
  ApiTransportError,
  normalizeBackendOrigin,
  type ApiRequestOptions,
  type ApiTransport,
} from './transport';
import {
  mapNativeBackendRequest,
  type NativeOperation,
} from './nativeRequestMap';
import {
  decodeNativeBackendError,
  decodeNativeBackendReply,
} from './nativeReply';

export type NativeBackendAuth =
  | { kind: 'none' }
  | { kind: 'login'; username: string; password: string }
  | { kind: 'bearer'; token: string };

export interface NativeBackendInvokeArgs {
  origin: string;
  operation: NativeOperation;
  auth: NativeBackendAuth;
}

export interface NativeApiTransportOptions {
  baseUrl: string;
  getAccessToken?: () => Promise<string | null>;
  invoke: (
    command: 'backend_request',
    args: NativeBackendInvokeArgs
  ) => Promise<unknown>;
}

const TOKEN_REGEX = /^[A-Za-z0-9_-]{43,128}$/;

export function createNativeApiTransport(
  options: NativeApiTransportOptions
): ApiTransport {
  if (!options || typeof options !== 'object') {
    throw new ApiTransportError('configuration');
  }

  let baseUrl: string;
  let getAccessToken: (() => Promise<string | null>) | undefined;
  let invoke: (
    command: 'backend_request',
    args: NativeBackendInvokeArgs
  ) => Promise<unknown>;

  try {
    baseUrl = options.baseUrl;
    getAccessToken = options.getAccessToken;
    invoke = options.invoke;
  } catch {
    throw new ApiTransportError('configuration');
  }

  if (typeof baseUrl !== 'string' || typeof invoke !== 'function') {
    throw new ApiTransportError('configuration');
  }
  if (getAccessToken !== undefined && typeof getAccessToken !== 'function') {
    throw new ApiTransportError('configuration');
  }

  const pinnedOrigin = normalizeBackendOrigin(baseUrl);

  return {
    request(path: string, requestOptions?: ApiRequestOptions): Promise<unknown> {
      return new Promise<unknown>((resolve, reject) => {
        let settled = false;
        let signal: AbortSignal | undefined;
        let onAbort: (() => void) | null = null;

        const proto = AbortSignal.prototype;
        const abortedGetter = Object.getOwnPropertyDescriptor(proto, 'aborted')?.get;
        const addListener = proto.addEventListener;
        const removeListener = proto.removeEventListener;

        if (
          typeof abortedGetter !== 'function' ||
          typeof addListener !== 'function' ||
          typeof removeListener !== 'function'
        ) {
          throw new ApiTransportError('configuration');
        }

        const isAborted = (): boolean => {
          if (!signal) return false;
          try {
            return abortedGetter.call(signal) === true;
          } catch {
            return false;
          }
        };

        const cleanup = () => {
          if (signal && onAbort) {
            try {
              removeListener.call(signal, 'abort', onAbort);
            } catch {
              // ignore
            }
            onAbort = null;
          }
        };

        const settleReject = (err: unknown) => {
          if (settled) return;
          settled = true;
          cleanup();
          reject(isAborted() ? new ApiTransportError('aborted') : err);
        };

        const settleResolve = (val: unknown) => {
          if (settled) return;
          settled = true;
          cleanup();
          if (isAborted()) {
            reject(new ApiTransportError('aborted'));
          } else {
            resolve(val);
          }
        };

        let plan: ReturnType<typeof mapNativeBackendRequest>;
        try {
          plan = mapNativeBackendRequest(path, requestOptions);

          if (requestOptions !== undefined) {
            let desc: PropertyDescriptor | undefined;
            try {
              desc = Object.getOwnPropertyDescriptor(requestOptions, 'signal');
            } catch {
              throw new ApiTransportError('configuration');
            }
            if (desc !== undefined) {
              if (!Object.prototype.hasOwnProperty.call(desc, 'value')) {
                throw new ApiTransportError('configuration');
              }
              const rawSignal = desc.value;
              if (rawSignal !== undefined) {
                if (typeof rawSignal !== 'object' || rawSignal === null) {
                  throw new ApiTransportError('configuration');
                }
                try {
                  if (typeof abortedGetter.call(rawSignal) !== 'boolean') {
                    throw new ApiTransportError('configuration');
                  }
                } catch {
                  throw new ApiTransportError('configuration');
                }
                signal = rawSignal as AbortSignal;
              }
            }
          }

          if (isAborted()) throw new ApiTransportError('aborted');
          if (signal) {
            onAbort = () => {
              if (isAborted()) settleReject(new ApiTransportError('aborted'));
            };
            try {
              addListener.call(signal, 'abort', onAbort);
            } catch {
              throw new ApiTransportError('configuration');
            }
          }

          if (isAborted()) {
            throw new ApiTransportError('aborted');
          }
        } catch (syncErr) {
          settleReject(syncErr);
          return;
        }

        void (async () => {
          try {
            let auth: NativeBackendAuth;
            if (plan.auth === 'none') {
              auth = { kind: 'none' };
            } else if (plan.auth === 'login') {
              auth = { kind: 'login', username: plan.username, password: plan.password };
            } else {
              if (!getAccessToken) {
                settleReject(new ApiTransportError('unauthorized'));
                return;
              }
              let rawToken: string | null;
              try {
                rawToken = await getAccessToken();
              } catch {
                settleReject(new ApiTransportError('configuration'));
                return;
              }
              if (isAborted() || settled) {
                settleReject(new ApiTransportError('aborted'));
                return;
              }
              if (typeof rawToken !== 'string' || !TOKEN_REGEX.test(rawToken)) {
                settleReject(new ApiTransportError('unauthorized'));
                return;
              }
              auth = { kind: 'bearer', token: rawToken };
            }

            if (isAborted() || settled) {
              settleReject(new ApiTransportError('aborted'));
              return;
            }

            let rawReply: unknown;
            try {
              rawReply = await invoke('backend_request', {
                origin: pinnedOrigin,
                operation: plan.operation,
                auth,
              });
            } catch (invokeErr) {
              if (!settled) {
                settleReject(isAborted() ? new ApiTransportError('aborted') : decodeNativeBackendError(invokeErr));
              }
              return;
            }

            if (settled) return;
            if (isAborted()) {
              settleReject(new ApiTransportError('aborted'));
              return;
            }
            try {
              // Match the shared transport's null sentinel for HTTP 204.
              settleResolve(decodeNativeBackendReply(rawReply) ?? null);
            } catch (decodeErr) {
              settleReject(decodeErr);
            }
          } catch (unhandledErr) {
            settleReject(unhandledErr);
          }
        })();
      });
    },
  };
}
