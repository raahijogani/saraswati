import { ApiTransportError, type ApiTransport, type ApiRequestOptions } from './transport';
import type { paths } from './generated/v1';

type ListLessonPlansPath = '/api/v1/lesson-plans' & keyof paths;
type ListLessonPlansGet = paths[ListLessonPlansPath]['get'];

export type LessonPlanPage = ListLessonPlansGet['responses'][200]['content']['application/json'];

export interface LessonPlanQuery {
  readonly limit?: number;
  readonly cursor?: string;
}

export interface LessonPlanApi {
  listLessonPlans(query?: LessonPlanQuery, signal?: AbortSignal): Promise<LessonPlanPage>;
}

const PATH_LESSON_PLANS: ListLessonPlansPath = '/api/v1/lesson-plans';
const CURSOR_REGEX = /^v1\.[A-Za-z0-9_-]{21}[AQgw]$/;
const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const hasOwnProp = Object.prototype.hasOwnProperty;

interface ValidatedQuery {
  readonly limit?: number;
  readonly cursor?: string;
  readonly effectiveLimit: number;
}

function isPlainOrNullRecord(val: unknown): val is Record<string, unknown> {
  if (typeof val !== 'object' || val === null || Array.isArray(val)) {
    return false;
  }
  const proto = Object.getPrototypeOf(val);
  return proto === Object.prototype || proto === null;
}

function readOwnDataValue(target: object, key: string | symbol): unknown {
  const desc = Object.getOwnPropertyDescriptor(target, key);
  if (
    !desc || !hasOwnProp.call(desc, 'value')
  ) {
    throw new Error('Not own data');
  }
  return desc.value;
}

function validateQuery(query: unknown): ValidatedQuery {
  try {
    if (query === undefined) {
      return { effectiveLimit: 100 };
    }
    if (!isPlainOrNullRecord(query)) {
      throw new ApiTransportError('configuration');
    }

    const ownKeys = Reflect.ownKeys(query);
    let validatedLimit: number | undefined;
    let validatedCursor: string | undefined;

    for (const key of ownKeys) {
      if (typeof key !== 'string' || (key !== 'limit' && key !== 'cursor')) {
        throw new ApiTransportError('configuration');
      }

      const val = readOwnDataValue(query, key);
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
      limit: validatedLimit,
      cursor: validatedCursor,
      effectiveLimit: validatedLimit ?? 100,
    };
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function buildRequestPath(limit?: number, cursor?: string): string {
  const params: string[] = [];
  if (limit !== undefined) {
    params.push(`limit=${limit}`);
  }
  if (cursor !== undefined) {
    params.push(`cursor=${cursor}`);
  }
  if (params.length === 0) {
    return PATH_LESSON_PLANS;
  }
  return `${PATH_LESSON_PLANS}?${params.join('&')}`;
}

function validateLessonPlanPage(raw: unknown, effectiveLimit: number): LessonPlanPage {
  try {
    if (!isPlainOrNullRecord(raw)) {
      throw new ApiTransportError('protocol');
    }

    const ownKeys = Reflect.ownKeys(raw);
    if (ownKeys.length !== 2 || !ownKeys.includes('items') || !ownKeys.includes('next_cursor')) {
      throw new ApiTransportError('protocol');
    }

    const rawNextCursor = readOwnDataValue(raw, 'next_cursor');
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

    const rawItems = readOwnDataValue(raw, 'items');
    if (!Array.isArray(rawItems) || Object.getPrototypeOf(rawItems) !== Array.prototype) {
      throw new ApiTransportError('protocol');
    }

    const len = readOwnDataValue(rawItems, 'length');
    if (typeof len !== 'number' || !Number.isInteger(len) || len < 0 || len > effectiveLimit) {
      throw new ApiTransportError('protocol');
    }

    const itemKeys = new Set(Reflect.ownKeys(rawItems));
    if (itemKeys.size !== len + 1 || !itemKeys.has('length')) {
      throw new ApiTransportError('protocol');
    }

    const projectedItems: LessonPlanPage['items'] = [];
    for (let i = 0; i < len; i += 1) {
      const key = String(i);
      if (!itemKeys.has(key)) throw new ApiTransportError('protocol');
      const itemRaw = readOwnDataValue(rawItems, key);
      if (!isPlainOrNullRecord(itemRaw)) {
        throw new ApiTransportError('protocol');
      }

      const itemOwnKeys = Reflect.ownKeys(itemRaw);
      if (
        itemOwnKeys.length !== 3 ||
        !itemOwnKeys.includes('id') ||
        !itemOwnKeys.includes('title') ||
        !itemOwnKeys.includes('target_concept_id')
      ) {
        throw new ApiTransportError('protocol');
      }

      const id = readOwnDataValue(itemRaw, 'id');
      const targetConceptId = readOwnDataValue(itemRaw, 'target_concept_id');
      const title = readOwnDataValue(itemRaw, 'title');

      if (typeof id !== 'string' || id.length !== 36 || !UUID_REGEX.test(id)) {
        throw new ApiTransportError('protocol');
      }
      if (
        typeof targetConceptId !== 'string' ||
        targetConceptId.length !== 36 ||
        !UUID_REGEX.test(targetConceptId)
      ) {
        throw new ApiTransportError('protocol');
      }
      if (typeof title !== 'string') {
        throw new ApiTransportError('protocol');
      }

      projectedItems.push({
        id,
        target_concept_id: targetConceptId,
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

export function createLessonPlanApi(transport: ApiTransport): LessonPlanApi {
  let request: ApiTransport['request'];
  try {
    if (transport === null || typeof transport !== 'object') {
      throw new ApiTransportError('configuration');
    }
    const method = transport.request;
    if (typeof method !== 'function') {
      throw new ApiTransportError('configuration');
    }
    request = Function.prototype.bind.call(method, transport);
  } catch {
    throw new ApiTransportError('configuration');
  }

  return {
    async listLessonPlans(
      query?: LessonPlanQuery,
      signal?: AbortSignal,
    ): Promise<LessonPlanPage> {
      const validated = validateQuery(query);
      const requestPath = buildRequestPath(validated.limit, validated.cursor);

      const options: ApiRequestOptions = {
        method: 'GET',
        auth: 'required',
      };
      if (signal !== undefined) {
        options.signal = signal;
      }

      const raw = await request(requestPath, options);
      return validateLessonPlanPage(raw, validated.effectiveLimit);
    },
  };
}
