import { ApiTransportError, type ApiRequestOptions, type ApiTransport } from './transport';
import type { paths } from './generated/v1';
import type { ArtifactReference, ArtifactReferenceKind } from '../artifacts/ArtifactReferencePanel';

type ArtifactsPath = '/api/v1/artifacts' & keyof paths;
type ListArtifactsGet = paths[ArtifactsPath]['get'];

export type ArtifactMetadataPage =
  ListArtifactsGet['responses'][200]['content']['application/json'];
export type ArtifactMetadata = ArtifactMetadataPage['items'][number];

export interface ArtifactQuery {
  readonly limit?: number;
  readonly lessonPlanId?: string;
  readonly artifactId?: string;
  readonly conceptId?: string;
  readonly sessionId?: string;
  readonly kind?: string;
  readonly mediaType?: string;
  readonly sourceType?: string;
}

export interface ArtifactApi {
  listArtifacts(query?: ArtifactQuery, signal?: AbortSignal): Promise<ArtifactMetadataPage>;
}

export function mapArtifactMetadataToReference(
  item: ArtifactMetadata,
  generation: symbol,
  index: number,
): ArtifactReference | null {
  const id = `safe-reference-${index + 1}`;
  if (item.kind === 'document') {
    if (
      item.media_type !== 'text/plain' &&
      item.media_type !== 'text/markdown' &&
      item.media_type !== 'application/pdf'
    ) {
      return null;
    }
    return {
      id,
      kind: 'document',
      title: 'Document reference',
      generation,
      documentMediaType: item.media_type,
    };
  }
  if (
    item.kind !== 'plot' &&
    item.kind !== 'diagram' &&
    item.kind !== 'widget' &&
    item.kind !== 'video'
  ) {
    return null;
  }
  const kind = item.kind as ArtifactReferenceKind;
  return {
    id,
    kind,
    title: `${kind.charAt(0).toUpperCase()}${kind.slice(1)} reference`,
    generation,
  };
}

const PATH_ARTIFACTS: ArtifactsPath = '/api/v1/artifacts';
const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

function readOwn(record: object, key: string): unknown {
  const descriptor = Object.getOwnPropertyDescriptor(record, key);
  if (!descriptor || !Object.prototype.hasOwnProperty.call(descriptor, 'value')) {
    throw new Error('Missing own data');
  }
  return descriptor.value;
}

function validateUuid(value: unknown): string {
  if (typeof value !== 'string' || !UUID_REGEX.test(value)) {
    throw new ApiTransportError('protocol');
  }
  return value;
}

function validateOptionalUuid(value: unknown): string | null {
  if (value === null) return null;
  return validateUuid(value);
}

interface ValidatedArtifactQuery {
  limit: number;
  lessonPlanId?: string;
  artifactId?: string;
  conceptId?: string;
  sessionId?: string;
  kind?: string;
  mediaType?: string;
  sourceType?: string;
}

function validateQuery(query: unknown): ValidatedArtifactQuery {
  if (query === undefined) return { limit: 24 };
  if (!isPlainRecord(query)) throw new ApiTransportError('configuration');

  const keys = Reflect.ownKeys(query);
  const allowed = new Set(['limit', 'lessonPlanId', 'artifactId', 'conceptId', 'sessionId', 'kind', 'mediaType', 'sourceType']);
  let limit = 24;
  let lessonPlanId: string | undefined;
  const params: ValidatedArtifactQuery = { limit };

  for (const key of keys) {
    if (typeof key !== 'string' || !allowed.has(key)) throw new ApiTransportError('configuration');
    const value = readOwn(query, key);
    if (value === undefined) continue;
    if (key === 'limit') {
      if (typeof value !== 'number' || !Number.isInteger(value) || value < 1 || value > 24) {
        throw new ApiTransportError('configuration');
      }
      limit = value;
      params.limit = value;
    } else {
      if (typeof value !== 'string' || value.length < 1 || value.length > 128) {
        throw new ApiTransportError('configuration');
      }
      if (key.endsWith('Id')) validateUuid(value);
      if (key === 'lessonPlanId') {
        lessonPlanId = value;
        params.lessonPlanId = value;
      } else if (key === 'artifactId') params.artifactId = value;
      else if (key === 'conceptId') params.conceptId = value;
      else if (key === 'sessionId') params.sessionId = value;
      else if (key === 'kind') params.kind = value;
      else if (key === 'mediaType') params.mediaType = value;
      else if (key === 'sourceType') params.sourceType = value;
    }
  }
  return { ...params, limit, lessonPlanId };
}

function validatePage(raw: unknown, effectiveLimit: number): ArtifactMetadataPage {
  try {
    if (!isPlainRecord(raw)) throw new ApiTransportError('protocol');
    const keys = Reflect.ownKeys(raw);
    if (keys.length !== 2 || !keys.includes('items') || !keys.includes('next_cursor')) {
      throw new ApiTransportError('protocol');
    }

    const nextCursor = readOwn(raw, 'next_cursor');
    if (nextCursor !== null && (typeof nextCursor !== 'string' || nextCursor.length > 128)) {
      throw new ApiTransportError('protocol');
    }

    const rawItems = readOwn(raw, 'items');
    if (!Array.isArray(rawItems) || Object.getPrototypeOf(rawItems) !== Array.prototype) {
      throw new ApiTransportError('protocol');
    }
    const length = readOwn(rawItems, 'length');
    if (typeof length !== 'number' || !Number.isInteger(length) || length < 0 || length > effectiveLimit) {
      throw new ApiTransportError('protocol');
    }
    const itemKeys = new Set(Reflect.ownKeys(rawItems));
    if (itemKeys.size !== length + 1 || !itemKeys.has('length')) throw new ApiTransportError('protocol');

    const items: ArtifactMetadata[] = [];
    for (let index = 0; index < length; index += 1) {
      if (!itemKeys.has(String(index))) throw new ApiTransportError('protocol');
      const item = readOwn(rawItems, String(index));
      if (!isPlainRecord(item)) throw new ApiTransportError('protocol');
      const ownKeys = Reflect.ownKeys(item);
      if (
        ownKeys.length !== 12 ||
        !ownKeys.includes('artifact_id') ||
        !ownKeys.includes('byte_size') ||
        !ownKeys.includes('created_at') ||
        !ownKeys.includes('id') ||
        !ownKeys.includes('kind') ||
        !ownKeys.includes('media_type') ||
        !ownKeys.includes('source_type') ||
        !ownKeys.includes('updated_at') ||
        !ownKeys.includes('version')
      ) {
        throw new ApiTransportError('protocol');
      }

      const artifactId = validateUuid(readOwn(item, 'artifact_id'));
      const id = validateUuid(readOwn(item, 'id'));
      const byteSize = readOwn(item, 'byte_size');
      const kind = readOwn(item, 'kind');
      const mediaType = readOwn(item, 'media_type');
      const sourceType = readOwn(item, 'source_type');
      const version = readOwn(item, 'version');
      const createdAt = readOwn(item, 'created_at');
      const updatedAt = readOwn(item, 'updated_at');
      const conceptId = validateOptionalUuid(readOwn(item, 'concept_id'));
      const lessonPlanId = validateOptionalUuid(readOwn(item, 'lesson_plan_id'));
      const sessionId = validateOptionalUuid(readOwn(item, 'session_id'));

      if (
        typeof byteSize !== 'number' || !Number.isSafeInteger(byteSize) || byteSize < 0 ||
        typeof kind !== 'string' || kind.length < 1 || kind.length > 64 ||
        typeof mediaType !== 'string' || mediaType.length < 1 || mediaType.length > 128 ||
        typeof sourceType !== 'string' || sourceType.length < 1 || sourceType.length > 64 ||
        typeof version !== 'number' || !Number.isSafeInteger(version) || version < 1 ||
        typeof createdAt !== 'string' || !Number.isFinite(Date.parse(createdAt)) ||
        typeof updatedAt !== 'string' || !Number.isFinite(Date.parse(updatedAt))
      ) {
        throw new ApiTransportError('protocol');
      }

      items.push({
        artifact_id: artifactId,
        byte_size: byteSize,
        concept_id: conceptId,
        created_at: createdAt,
        id,
        kind,
        lesson_plan_id: lessonPlanId,
        media_type: mediaType,
        session_id: sessionId,
        source_type: sourceType,
        updated_at: updatedAt,
        version,
      });
    }
    return {
      items,
      next_cursor: nextCursor as string | null,
    };
  } catch (error) {
    if (error instanceof ApiTransportError) throw error;
    throw new ApiTransportError('protocol');
  }
}

export function createArtifactApi(transport: ApiTransport): ArtifactApi {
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
    async listArtifacts(query, signal): Promise<ArtifactMetadataPage> {
      const validated = validateQuery(query);
      const limit = validated.limit ?? 24;
      const params: string[] = [`limit=${limit}`];
      if (validated.lessonPlanId !== undefined) params.push(`lesson_plan_id=${encodeURIComponent(validated.lessonPlanId)}`);
      if (validated.artifactId !== undefined) params.push(`artifact_id=${encodeURIComponent(validated.artifactId)}`);
      if (validated.conceptId !== undefined) params.push(`concept_id=${encodeURIComponent(validated.conceptId)}`);
      if (validated.sessionId !== undefined) params.push(`session_id=${encodeURIComponent(validated.sessionId)}`);
      if (validated.kind !== undefined) params.push(`kind=${encodeURIComponent(validated.kind)}`);
      if (validated.mediaType !== undefined) params.push(`media_type=${encodeURIComponent(validated.mediaType)}`);
      if (validated.sourceType !== undefined) params.push(`source_type=${encodeURIComponent(validated.sourceType)}`);

      const requestOptions: ApiRequestOptions = { method: 'GET', auth: 'required' };
      if (signal !== undefined) requestOptions.signal = signal;
      const raw = await request(`${PATH_ARTIFACTS}?${params.join('&')}`, requestOptions);
      return validatePage(raw, limit);
    },
  };
}
