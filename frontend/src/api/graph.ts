import { ApiTransportError, type ApiTransport, type ApiRequestOptions } from './transport';
import type { paths } from './generated/v1';

type ListConceptsPath = '/api/v1/graph/concepts' & keyof paths;
type GetConceptPath = '/api/v1/graph/concepts/{concept_id}' & keyof paths;

const PATH_CONCEPTS: ListConceptsPath = '/api/v1/graph/concepts';

type ListConceptsMethod = 'get' & keyof paths[ListConceptsPath];
type GetConceptMethod = 'get' & keyof paths[GetConceptPath];

export type GraphConceptPage = paths[ListConceptsPath][ListConceptsMethod]['responses'][200]['content']['application/json'];
export type GraphConceptDetail = paths[GetConceptPath][GetConceptMethod]['responses'][200]['content']['application/json'];

export interface GraphConceptQuery {
  readonly limit?: number;
  readonly cursor?: string;
}

export interface GraphApi {
  listConcepts(query?: GraphConceptQuery, signal?: AbortSignal): Promise<GraphConceptPage>;
  getConcept(conceptId: string, signal?: AbortSignal): Promise<GraphConceptDetail>;
}

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const CURSOR_REGEX = /^v1\.[A-Za-z0-9_-]{22}$/;

interface ValidatedQuery {
  readonly limit?: number;
  readonly cursor?: string;
}

function validateAndProjectQuery(rawQuery: unknown): ValidatedQuery {
  try {
    if (rawQuery === undefined) {
      return {};
    }
    if (typeof rawQuery !== 'object' || rawQuery === null || Array.isArray(rawQuery)) {
      throw new ApiTransportError('configuration');
    }
    const proto = Object.getPrototypeOf(rawQuery);
    if (proto !== Object.prototype && proto !== null) {
      throw new ApiTransportError('configuration');
    }

    const ownKeys = Reflect.ownKeys(rawQuery);
    for (const key of ownKeys) {
      if (typeof key !== 'string' || (key !== 'limit' && key !== 'cursor')) {
        throw new ApiTransportError('configuration');
      }
    }

    let validatedLimit: number | undefined;
    let validatedCursor: string | undefined;

    for (const key of ownKeys as ('limit' | 'cursor')[]) {
      const desc = Object.getOwnPropertyDescriptor(rawQuery, key);
      if (!desc || desc.get !== undefined || desc.set !== undefined || !('value' in desc)) {
        throw new ApiTransportError('configuration');
      }

      const val = desc.value;
      if (val === undefined) {
        continue;
      }

      if (key === 'limit') {
        if (typeof val !== 'number' || !Number.isInteger(val) || val < 1 || val > 500) {
          throw new ApiTransportError('configuration');
        }
        validatedLimit = val;
      } else if (key === 'cursor') {
        if (typeof val !== 'string' || val.length !== 25 || !CURSOR_REGEX.test(val)) {
          throw new ApiTransportError('configuration');
        }
        validatedCursor = val;
      }
    }

    return {
      ...(validatedLimit !== undefined ? { limit: validatedLimit } : {}),
      ...(validatedCursor !== undefined ? { cursor: validatedCursor } : {}),
    };
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function buildListConceptsPath(query: ValidatedQuery): string {
  const params: string[] = [];
  if (query.limit !== undefined) {
    params.push(`limit=${query.limit}`);
  }
  if (query.cursor !== undefined) {
    params.push(`cursor=${query.cursor}`);
  }
  if (params.length === 0) {
    return PATH_CONCEPTS;
  }
  return `${PATH_CONCEPTS}?${params.join('&')}`;
}

function validateConceptId(conceptId: unknown): string {
  try {
    if (typeof conceptId !== 'string' || conceptId.length !== 36 || !UUID_REGEX.test(conceptId)) {
      throw new ApiTransportError('configuration');
    }
    return conceptId;
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function validateConceptDetail(raw: unknown, requestedId: string): GraphConceptDetail {
  try {
    if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
      throw new ApiTransportError('protocol');
    }
    const proto = Object.getPrototypeOf(raw);
    if (proto !== Object.prototype && proto !== null) {
      throw new ApiTransportError('protocol');
    }

    const ownKeys = Reflect.ownKeys(raw);
    if (ownKeys.length !== 3) {
      throw new ApiTransportError('protocol');
    }

    const expectedKeys = new Set<string | symbol>(['description', 'id', 'title']);
    for (const key of ownKeys) {
      if (typeof key !== 'string' || !expectedKeys.has(key)) {
        throw new ApiTransportError('protocol');
      }
    }

    const idDesc = Object.getOwnPropertyDescriptor(raw, 'id');
    const titleDesc = Object.getOwnPropertyDescriptor(raw, 'title');
    const descDesc = Object.getOwnPropertyDescriptor(raw, 'description');

    if (!idDesc || idDesc.get !== undefined || idDesc.set !== undefined || !('value' in idDesc)) {
      throw new ApiTransportError('protocol');
    }
    if (!titleDesc || titleDesc.get !== undefined || titleDesc.set !== undefined || !('value' in titleDesc)) {
      throw new ApiTransportError('protocol');
    }
    if (!descDesc || descDesc.get !== undefined || descDesc.set !== undefined || !('value' in descDesc)) {
      throw new ApiTransportError('protocol');
    }

    const id = idDesc.value;
    const title = titleDesc.value;
    const description = descDesc.value;

    if (typeof id !== 'string' || id.length !== 36 || !UUID_REGEX.test(id)) {
      throw new ApiTransportError('protocol');
    }
    if (id !== requestedId) {
      throw new ApiTransportError('protocol');
    }
    if (typeof title !== 'string') {
      throw new ApiTransportError('protocol');
    }
    if (typeof description !== 'string') {
      throw new ApiTransportError('protocol');
    }

    return {
      description,
      id,
      title,
    };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

function validateConceptPage(raw: unknown, effectiveLimit: number): GraphConceptPage {
  try {
    if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
      throw new ApiTransportError('protocol');
    }
    const proto = Object.getPrototypeOf(raw);
    if (proto !== Object.prototype && proto !== null) {
      throw new ApiTransportError('protocol');
    }

    const ownKeys = Reflect.ownKeys(raw);
    if (ownKeys.length !== 2) {
      throw new ApiTransportError('protocol');
    }

    const expectedKeys = new Set<string | symbol>(['items', 'next_cursor']);
    for (const key of ownKeys) {
      if (typeof key !== 'string' || !expectedKeys.has(key)) {
        throw new ApiTransportError('protocol');
      }
    }

    const itemsDesc = Object.getOwnPropertyDescriptor(raw, 'items');
    const nextCursorDesc = Object.getOwnPropertyDescriptor(raw, 'next_cursor');

    if (!itemsDesc || itemsDesc.get !== undefined || itemsDesc.set !== undefined || !('value' in itemsDesc)) {
      throw new ApiTransportError('protocol');
    }
    if (!nextCursorDesc || nextCursorDesc.get !== undefined || nextCursorDesc.set !== undefined || !('value' in nextCursorDesc)) {
      throw new ApiTransportError('protocol');
    }

    const rawNextCursor = nextCursorDesc.value;
    let nextCursor: string | null;
    if (rawNextCursor === null) {
      nextCursor = null;
    } else if (
      typeof rawNextCursor === 'string' &&
      rawNextCursor.length === 25 &&
      CURSOR_REGEX.test(rawNextCursor)
    ) {
      nextCursor = rawNextCursor;
    } else {
      throw new ApiTransportError('protocol');
    }

    const rawItems = itemsDesc.value;
    if (!Array.isArray(rawItems)) {
      throw new ApiTransportError('protocol');
    }
    const itemsProto = Object.getPrototypeOf(rawItems);
    if (itemsProto !== Array.prototype) {
      throw new ApiTransportError('protocol');
    }

    const lengthDescriptor = Object.getOwnPropertyDescriptor(rawItems, 'length');
    const len: unknown = lengthDescriptor && 'value' in lengthDescriptor
      ? lengthDescriptor.value
      : undefined;
    if (typeof len !== 'number' || !Number.isInteger(len) || len < 0 || len > effectiveLimit) {
      throw new ApiTransportError('protocol');
    }

    const itemKeys = Reflect.ownKeys(rawItems);
    if (itemKeys.length !== len + 1) {
      throw new ApiTransportError('protocol');
    }

    const projectedItems: { id: string; title: string }[] = [];
    for (let i = 0; i < len; i += 1) {
      const indexKey = String(i);
      const elemDesc = Object.getOwnPropertyDescriptor(rawItems, indexKey);
      if (!elemDesc || elemDesc.get !== undefined || elemDesc.set !== undefined || !('value' in elemDesc)) {
        throw new ApiTransportError('protocol');
      }

      const itemRaw = elemDesc.value;
      if (typeof itemRaw !== 'object' || itemRaw === null || Array.isArray(itemRaw)) {
        throw new ApiTransportError('protocol');
      }
      const itemProto = Object.getPrototypeOf(itemRaw);
      if (itemProto !== Object.prototype && itemProto !== null) {
        throw new ApiTransportError('protocol');
      }

      const itemOwnKeys = Reflect.ownKeys(itemRaw);
      if (itemOwnKeys.length !== 2) {
        throw new ApiTransportError('protocol');
      }
      const expectedSummaryKeys = new Set<string | symbol>(['id', 'title']);
      for (const k of itemOwnKeys) {
        if (typeof k !== 'string' || !expectedSummaryKeys.has(k)) {
          throw new ApiTransportError('protocol');
        }
      }

      const itemIdDesc = Object.getOwnPropertyDescriptor(itemRaw, 'id');
      const itemTitleDesc = Object.getOwnPropertyDescriptor(itemRaw, 'title');

      if (!itemIdDesc || itemIdDesc.get !== undefined || itemIdDesc.set !== undefined || !('value' in itemIdDesc)) {
        throw new ApiTransportError('protocol');
      }
      if (!itemTitleDesc || itemTitleDesc.get !== undefined || itemTitleDesc.set !== undefined || !('value' in itemTitleDesc)) {
        throw new ApiTransportError('protocol');
      }

      const id = itemIdDesc.value;
      const title = itemTitleDesc.value;

      if (typeof id !== 'string' || id.length !== 36 || !UUID_REGEX.test(id)) {
        throw new ApiTransportError('protocol');
      }
      if (typeof title !== 'string') {
        throw new ApiTransportError('protocol');
      }

      projectedItems.push({
        id,
        title,
      });
    }

    return {
      items: projectedItems,
      next_cursor: nextCursor,
    };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

export function createGraphApi(transport: ApiTransport): GraphApi {
  let request: ApiTransport['request'];
  try {
    if (transport === null || typeof transport !== 'object') {
      throw new ApiTransportError('configuration');
    }
    const method = transport.request;
    if (typeof method !== 'function') {
      throw new ApiTransportError('configuration');
    }
    request = method.bind(transport);
  } catch {
    throw new ApiTransportError('configuration');
  }

  return {
    async listConcepts(query?: GraphConceptQuery, signal?: AbortSignal): Promise<GraphConceptPage> {
      const validatedQuery = validateAndProjectQuery(query);
      const requestPath = buildListConceptsPath(validatedQuery);
      const effectiveLimit = validatedQuery.limit ?? 100;

      const options: ApiRequestOptions = {
        method: 'GET',
        auth: 'required',
      };
      if (signal !== undefined) {
        options.signal = signal;
      }

      const raw = await request(requestPath, options);
      return validateConceptPage(raw, effectiveLimit);
    },

    async getConcept(conceptId: string, signal?: AbortSignal): Promise<GraphConceptDetail> {
      const validId = validateConceptId(conceptId);
      const requestPath = `${PATH_CONCEPTS}/${validId}`;

      const options: ApiRequestOptions = {
        method: 'GET',
        auth: 'required',
      };
      if (signal !== undefined) {
        options.signal = signal;
      }

      const raw = await request(requestPath, options);
      return validateConceptDetail(raw, validId);
    },
  };
}
