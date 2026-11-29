import { ApiTransportError, type ApiTransport, type ApiRequestOptions } from './transport';
import type { paths } from './generated/v1';

type DocumentsPath = '/api/v1/documents' & keyof paths;
type UploadDocumentPost = paths[DocumentsPath]['post'];

export type DocumentMediaType = 'application/pdf' | 'text/plain' | 'text/markdown';
export type DocumentMetadata =
  UploadDocumentPost['responses'][201]['content']['application/json'];

export interface UploadDocumentInput {
  readonly displayName: string;
  readonly mediaType: DocumentMediaType;
  readonly bytes: Uint8Array;
}

export interface DocumentApi {
  uploadDocument(input: UploadDocumentInput, signal?: AbortSignal): Promise<DocumentMetadata>;
  readDocumentContent(documentId: string, signal?: AbortSignal): Promise<{
    readonly contentType: DocumentMediaType;
    readonly bytes: Uint8Array;
  }>;
}

export const MAX_DOCUMENT_BYTES = 1_048_576;

const PATH_DOCUMENTS: DocumentsPath = '/api/v1/documents';
const MEDIA_TYPE_REGEX =
  /^[ \t]*(?:(application\/pdf)|(text\/plain|text\/markdown)(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:utf-8|"utf-8"))?)[ \t]*$/i;
const FORBIDDEN_ASCII_CHARS = new Set(['/', '\\', ':', '*', '?', '"', '<', '>', '|']);
const RESERVED_DEVICE_STEMS = new Set([
  'CON', 'PRN', 'AUX', 'NUL',
  'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
  'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9',
  'COM\u00b9', 'COM\u00b2', 'COM\u00b3', 'LPT\u00b9', 'LPT\u00b2', 'LPT\u00b3',
]);
const DISALLOWED_UNICODE_CHAR = /[\p{C}\p{Zl}\p{Zp}]/u;
const SHA256_HEX_REGEX = /^[0-9a-f]{64}$/;
const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const utf8Encoder = new TextEncoder();
const typedArrayPrototype = Object.getPrototypeOf(Uint8Array.prototype);
const typedArrayTag = Object.getOwnPropertyDescriptor(typedArrayPrototype, Symbol.toStringTag)!.get!;
const typedArrayByteLength = Object.getOwnPropertyDescriptor(typedArrayPrototype, 'byteLength')!.get!;
const hasOwnProp = Object.prototype.hasOwnProperty;
const METADATA_KEYS = new Set([
  'id', 'display_name', 'media_type', 'byte_size', 'sha256_digest', 'created_at', 'updated_at',
]);

function isUint8Array(value: unknown): value is Uint8Array {
  return ArrayBuffer.isView(value) && typedArrayTag.call(value) === 'Uint8Array';
}

function isRecord(value: unknown): value is Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

/** Validate display metadata using the backend's canonical document-name rules. */
export function validateDocumentDisplayName(value: unknown): string {
  if (typeof value !== 'string' || value.length === 0 || value.length > 255) {
    throw new ApiTransportError('configuration');
  }
  let encoded: Uint8Array;
  try {
    encoded = utf8Encoder.encode(value);
  } catch {
    throw new ApiTransportError('configuration');
  }
  if (
    encoded.byteLength > 255 ||
    value[0].trim() === '' ||
    value[value.length - 1].trim() === ''
  ) {
    throw new ApiTransportError('configuration');
  }
  if (value[0] === '.' || value[value.length - 1] === '.') {
    throw new ApiTransportError('configuration');
  }
  for (const character of value) {
    if (FORBIDDEN_ASCII_CHARS.has(character) || DISALLOWED_UNICODE_CHAR.test(character)) {
      throw new ApiTransportError('configuration');
    }
  }
  const stem = value.split('.', 1)[0].replace(/ +$/, '').toUpperCase();
  if (RESERVED_DEVICE_STEMS.has(stem)) {
    throw new ApiTransportError('configuration');
  }
  return value;
}

/** Normalize supported upload types to the canonical backend media type. */
export function normalizeDocumentMediaType(value: unknown): DocumentMediaType {
  if (typeof value !== 'string' || value.length === 0 || value.length > 128) {
    throw new ApiTransportError('configuration');
  }
  for (const character of value) {
    if (character.charCodeAt(0) > 0x7f) throw new ApiTransportError('configuration');
  }
  const match = MEDIA_TYPE_REGEX.exec(value);
  if (!match) throw new ApiTransportError('configuration');
  if (match[1] !== undefined) return 'application/pdf';
  return match[2].toLowerCase() === 'text/plain' ? 'text/plain' : 'text/markdown';
}

function validateInput(input: unknown): UploadDocumentInput {
  try {
    if (!isRecord(input)) throw new Error();
    const keys = Reflect.ownKeys(input);
    if (
      keys.length !== 3 ||
      keys.some((key) => key !== 'displayName' && key !== 'mediaType' && key !== 'bytes')
    ) {
      throw new Error();
    }
    for (const key of keys) {
      const descriptor = Object.getOwnPropertyDescriptor(input, key);
      if (!descriptor || !hasOwnProp.call(descriptor, 'value')) throw new Error();
    }
    const displayName = validateDocumentDisplayName(input.displayName);
    const mediaType = normalizeDocumentMediaType(input.mediaType);
    if (!isUint8Array(input.bytes)) throw new Error();
    const byteLength = typedArrayByteLength.call(input.bytes);
    if (!Number.isSafeInteger(byteLength) || byteLength < 1 || byteLength > MAX_DOCUMENT_BYTES) {
      throw new Error();
    }
    return {
      displayName,
      mediaType,
      bytes: new Uint8Array(input.bytes),
    };
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function validateMetadata(raw: unknown, expected: UploadDocumentInput): DocumentMetadata {
  try {
    if (!isRecord(raw)) throw new Error();
    const keys = Reflect.ownKeys(raw);
    if (
      keys.length !== METADATA_KEYS.size ||
      keys.some((key) => typeof key !== 'string' || !METADATA_KEYS.has(key))
    ) {
      throw new Error();
    }
    const { id, display_name: rawDisplayName, media_type: mediaType, byte_size: byteSize,
      sha256_digest: digest, created_at: createdAt, updated_at: updatedAt } = raw;
    if (typeof id !== 'string' || !UUID_REGEX.test(id)) throw new Error();
    const displayName = validateDocumentDisplayName(rawDisplayName);
    const normalizedMediaType = normalizeDocumentMediaType(mediaType);
    if (
      typeof byteSize !== 'number' ||
      !Number.isSafeInteger(byteSize) ||
      byteSize < 1 ||
      byteSize > MAX_DOCUMENT_BYTES ||
      displayName !== expected.displayName ||
      normalizedMediaType !== expected.mediaType ||
      byteSize !== expected.bytes.byteLength ||
      typeof digest !== 'string' ||
      !SHA256_HEX_REGEX.test(digest) ||
      typeof createdAt !== 'string' ||
      typeof updatedAt !== 'string' ||
      !Number.isFinite(Date.parse(createdAt)) ||
      !Number.isFinite(Date.parse(updatedAt))
    ) {
      throw new Error();
    }
    return {
      id,
      display_name: displayName,
      media_type: normalizedMediaType,
      byte_size: byteSize,
      sha256_digest: digest,
      created_at: createdAt,
      updated_at: updatedAt,
    };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

export function createDocumentApi(transport: ApiTransport): DocumentApi {
  let request: ApiTransport['request'];
  try {
    if (transport === null || typeof transport !== 'object' || typeof transport.request !== 'function') {
      throw new ApiTransportError('configuration');
    }
    request = Function.prototype.bind.call(transport.request, transport);
  } catch {
    throw new ApiTransportError('configuration');
  }

  return {
    async uploadDocument(input, signal): Promise<DocumentMetadata> {
      const { displayName, mediaType, bytes } = validateInput(input);
      const requestOptions: ApiRequestOptions = {
        method: 'POST',
        auth: 'required',
        contentType: mediaType,
        body: bytes,
      };
      if (signal !== undefined) requestOptions.signal = signal;
      const raw = await request(
        `${PATH_DOCUMENTS}?display_name=${encodeURIComponent(displayName)}`,
        requestOptions,
      );
      return validateMetadata(raw, { displayName, mediaType, bytes });
    },
    async readDocumentContent(documentId, signal) {
      if (typeof documentId !== 'string' || !UUID_REGEX.test(documentId)) {
        throw new ApiTransportError('configuration');
      }
      const requestOptions: ApiRequestOptions = {
        method: 'GET',
        auth: 'required',
      };
      if (signal !== undefined) requestOptions.signal = signal;
      const raw = await request(`/api/v1/documents/${documentId}/content`, requestOptions);
      if (!isRecord(raw)) throw new ApiTransportError('protocol');
      const keys = Reflect.ownKeys(raw);
      if (
        keys.length !== 2 ||
        !keys.includes('content_type') ||
        !keys.includes('bytes')
      ) {
        throw new ApiTransportError('protocol');
      }
      const contentType = raw.content_type;
      const bytes = raw.bytes;
      if (
        (contentType !== 'application/pdf' &&
          contentType !== 'text/plain' &&
          contentType !== 'text/markdown') ||
        !isUint8Array(bytes)
      ) {
        throw new ApiTransportError('protocol');
      }
      const byteLength = typedArrayByteLength.call(bytes);
      if (!Number.isSafeInteger(byteLength) || byteLength < 1 || byteLength > MAX_DOCUMENT_BYTES) {
        throw new ApiTransportError('protocol');
      }
      return {
        contentType,
        bytes: new Uint8Array(bytes),
      };
    },
  };
}
