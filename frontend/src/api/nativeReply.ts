import { ApiTransportError } from './transport';

function isPlainOrNullProto(val: unknown): val is Record<string | symbol, unknown> {
  if (typeof val !== 'object' || val === null || Array.isArray(val)) return false;
  const proto = Object.getPrototypeOf(val);
  return proto === Object.prototype || proto === null;
}

function getOwnDataDesc(obj: object, prop: string): PropertyDescriptor | null {
  const desc = Object.getOwnPropertyDescriptor(obj, prop);
  return desc && Object.prototype.hasOwnProperty.call(desc, 'value') ? desc : null;
}

export function decodeNativeBackendReply(reply: unknown): unknown {
  try {
    if (isPlainOrNullProto(reply)) {
      const keys = Reflect.ownKeys(reply);
      if (
        keys.length === 2 &&
        ((keys[0] === 'kind' && keys[1] === 'value') || (keys[0] === 'value' && keys[1] === 'kind'))
      ) {
        const k = getOwnDataDesc(reply, 'kind');
        const v = getOwnDataDesc(reply, 'value');
        if (k?.value === 'json' && v && v.value !== undefined) return v.value;
      } else if (keys.length === 1 && keys[0] === 'kind') {
        const k = getOwnDataDesc(reply, 'kind');
        if (k?.value === 'no_content') return undefined;
      }
    }
  } catch {
    // guarded proxy traps or unexpected access errors
  }
  throw new ApiTransportError('protocol');
}

export function decodeNativeBackendError(rejection: unknown): ApiTransportError {
  try {
    if (isPlainOrNullProto(rejection)) {
      const keys = Reflect.ownKeys(rejection);
      if (
        keys.length === 3 &&
        keys.includes('code') &&
        keys.includes('status') &&
        keys.includes('retry_after_seconds')
      ) {
        const codeDesc = getOwnDataDesc(rejection, 'code');
        const statusDesc = getOwnDataDesc(rejection, 'status');
        const retryDesc = getOwnDataDesc(rejection, 'retry_after_seconds');
        if (codeDesc && statusDesc && retryDesc) {
          const c = codeDesc.value;
          const s = statusDesc.value;
          const r = retryDesc.value;

          if (c === 'invalid_request' && s === null && r === null) {
            return new ApiTransportError('configuration');
          }
          if (c === 'client_unavailable' && s === null && r === null) {
            return new ApiTransportError('unavailable');
          }
          if (
            (c === 'network' || c === 'timeout' || c === 'protocol') &&
            s === null &&
            r === null
          ) {
            return new ApiTransportError(c);
          }
          if (c === 'unauthorized' && s === 401 && r === null) {
            return new ApiTransportError('unauthorized', 401);
          }
          if (c === 'rate_limited' && s === 429) {
            if (
              r === null ||
              (typeof r === 'number' && Number.isInteger(r) && r >= 1 && r <= 3600)
            ) {
              return new ApiTransportError('rate_limited', 429, r);
            }
          }
          if (c === 'unavailable' && s === 503 && r === null) {
            return new ApiTransportError('unavailable', 503);
          }
          if (
            c === 'http_status' &&
            r === null &&
            typeof s === 'number' &&
            Number.isInteger(s) &&
            s >= 100 &&
            s <= 599 &&
            (s < 200 || s >= 300) &&
            s !== 401 &&
            s !== 429 &&
            s !== 503
          ) {
            return new ApiTransportError('http', s);
          }
        }
      }
    }
  } catch {
    // guarded proxy traps or foreign exceptions
  }
  return new ApiTransportError('protocol');
}
