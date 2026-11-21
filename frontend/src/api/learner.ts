import { ApiTransportError, type ApiTransport, type ApiRequestOptions } from './transport';
import type { paths } from './generated/v1';

type LearnerGet = paths['/api/v1/graph/concepts/{concept_id}/learner']['get'];

export type LearnerQualitative = LearnerGet['responses'][200]['content']['application/json'];

export interface LearnerApi {
  getQualitative(conceptId: string, signal?: AbortSignal): Promise<LearnerQualitative>;
}

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

// Match the backend's str.strip(): NEL and ASCII separators are whitespace, BOM is not.
const PYTHON_NON_WHITESPACE_REGEX =
  /[^\t-\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]/;

const ROOT_KEYS = ['concept_id', 'dimensions'] as const;

const DIMENSION_KEYS = [
  'conceptual_intuition',
  'formal_derivation',
  'problem_solving',
  'recognition',
  'retention',
] as const;

const DIMENSION_RECORD_KEYS = ['description', 'state'] as const;

function readShape<K extends string>(raw: unknown, expectedKeys: readonly K[]): Record<K, unknown> {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
    throw new ApiTransportError('protocol');
  }
  const proto = Object.getPrototypeOf(raw);
  if (proto !== Object.prototype && proto !== null) {
    throw new ApiTransportError('protocol');
  }
  const ownKeys = Reflect.ownKeys(raw);
  if (ownKeys.length !== expectedKeys.length || !expectedKeys.every((key) => ownKeys.includes(key))) {
    throw new ApiTransportError('protocol');
  }

  const record = {} as Record<K, unknown>;
  for (const key of expectedKeys) {
    const desc = Object.getOwnPropertyDescriptor(raw, key);
    if (!desc || !Object.prototype.hasOwnProperty.call(desc, 'value')) {
      throw new ApiTransportError('protocol');
    }
    record[key] = desc.value;
  }
  return record;
}

function validateLearnerQualitative(raw: unknown, requestedId: string): LearnerQualitative {
  try {
    const root = readShape(raw, ROOT_KEYS);

    const conceptId = root.concept_id;
    if (conceptId !== requestedId) {
      throw new ApiTransportError('protocol');
    }

    const dimsRecord = readShape(root.dimensions, DIMENSION_KEYS);

    const projectedDimensions = {} as LearnerQualitative['dimensions'];

    for (const dimKey of DIMENSION_KEYS) {
      const { state, description } = readShape(dimsRecord[dimKey], DIMENSION_RECORD_KEYS);
      if (state !== 'unknown' && state !== 'not_applicable' && state !== 'assessed') {
        throw new ApiTransportError('protocol');
      }

      if (typeof description !== 'string' && description !== null) {
        throw new ApiTransportError('protocol');
      }

      if (state === 'assessed' && (description === null || !PYTHON_NON_WHITESPACE_REGEX.test(description))) {
        throw new ApiTransportError('protocol');
      }
      projectedDimensions[dimKey] = { description, state };
    }

    return {
      concept_id: conceptId,
      dimensions: projectedDimensions,
    };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

export function createLearnerApi(transport: ApiTransport): LearnerApi {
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
    async getQualitative(conceptId: string, signal?: AbortSignal): Promise<LearnerQualitative> {
      if (typeof conceptId !== 'string' || conceptId.length !== 36 || !UUID_REGEX.test(conceptId)) {
        throw new ApiTransportError('configuration');
      }
      const requestPath = `/api/v1/graph/concepts/${conceptId}/learner`;

      const options: ApiRequestOptions = {
        method: 'GET',
        auth: 'required',
      };
      if (signal !== undefined) {
        options.signal = signal;
      }

      const raw = await request(requestPath, options);
      return validateLearnerQualitative(raw, conceptId);
    },
  };
}
