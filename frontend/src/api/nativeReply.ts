import { ApiTransportError } from './transport';

const MAX_DOCUMENT_CONTENT_BYTES = 1_048_576;
const DOCUMENT_CONTENT_TYPES = new Set([
  'application/pdf',
  'text/plain',
  'text/markdown',
]);

function isPlainOrNullProto(val: unknown): val is Record<string | symbol, unknown> {
  if (typeof val !== 'object' || val === null || Array.isArray(val)) return false;
  const proto = Object.getPrototypeOf(val);
  return proto === Object.prototype || proto === null;
}

function isPlainArray(val: unknown): val is unknown[] {
  return Array.isArray(val) && Object.getPrototypeOf(val) === Array.prototype;
}

function getOwnDataDesc(obj: object, prop: string): PropertyDescriptor | null {
  const desc = Object.getOwnPropertyDescriptor(obj, prop);
  return desc && Object.prototype.hasOwnProperty.call(desc, 'value') ? desc : null;
}

function decodeNativeBytes(value: unknown): Uint8Array {
  if (!isPlainArray(value)) throw new ApiTransportError('protocol');

  const lengthDesc = getOwnDataDesc(value, 'length');
  const length = lengthDesc?.value;
  if (
    typeof length !== 'number' ||
    !Number.isSafeInteger(length) ||
    length < 1 ||
    length > MAX_DOCUMENT_CONTENT_BYTES
  ) {
    throw new ApiTransportError('protocol');
  }

  const keys = Reflect.ownKeys(value);
  if (keys.length !== length + 1) throw new ApiTransportError('protocol');
  for (const key of keys) {
    if (key === 'length') continue;
    if (typeof key !== 'string') throw new ApiTransportError('protocol');
    const index = Number(key);
    if (
      !Number.isSafeInteger(index) ||
      index < 0 ||
      index >= length ||
      String(index) !== key
    ) {
      throw new ApiTransportError('protocol');
    }
  }

  const bytes = new Uint8Array(length);
  for (let index = 0; index < length; index += 1) {
    const descriptor = getOwnDataDesc(value, String(index));
    const byte = descriptor?.value;
    if (typeof byte !== 'number' || !Number.isInteger(byte) || byte < 0 || byte > 255) {
      throw new ApiTransportError('protocol');
    }
    bytes[index] = byte;
  }
  return bytes;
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
      } else if (
        keys.length === 3 &&
        keys.includes('kind') &&
        keys.includes('content_type') &&
        keys.includes('bytes')
      ) {
        const kind = getOwnDataDesc(reply, 'kind');
        const contentType = getOwnDataDesc(reply, 'content_type');
        const rawBytes = getOwnDataDesc(reply, 'bytes');
        if (
          kind?.value === 'bytes' &&
          contentType &&
          typeof contentType.value === 'string' &&
          DOCUMENT_CONTENT_TYPES.has(contentType.value) &&
          rawBytes
        ) {
          return {
            content_type: contentType.value,
            bytes: decodeNativeBytes(rawBytes.value),
          };
        }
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
