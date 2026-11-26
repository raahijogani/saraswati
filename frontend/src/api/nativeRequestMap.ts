import { ApiTransportError, type ApiRequestOptions } from './transport';

export type NativeDirection = 'predecessors' | 'successors';

export type NativeEdgeType =
  | 'prerequisite_of'
  | 'implies'
  | 'derived_from'
  | 'generalizes'
  | 'analogous_to'
  | 'applied_in';

export type ProtectedNativeOperation =
  | {
      kind: 'me';
    }
  | {
      kind: 'logout';
    }
  | {
      kind: 'concept_catalog';
      limit?: number;
      cursor?: string;
    }
  | {
      kind: 'concept_detail';
      id: string;
    }
  | {
      kind: 'concept_neighborhood';
      id: string;
      direction?: NativeDirection;
      edge_types?: NativeEdgeType[];
      max_depth?: number;
      max_nodes?: number;
      max_edges?: number;
    }
  | {
      kind: 'learner_dimensions';
      id: string;
    }
  | {
      kind: 'lesson_plan_catalog';
      limit?: number;
      cursor?: string;
    }
  | {
      kind: 'lesson_plan_subgraph';
      id: string;
      max_nodes?: number;
      max_edges?: number;
    }
  | {
      kind: 'document_metadata';
      id: string;
    }
  | {
      kind: 'document_content';
      id: string;
    };

export type NativeOperation =
  | { kind: 'health' }
  | { kind: 'login' }
  | ProtectedNativeOperation;

export type NativeRequestPlan =
  | {
      operation: { kind: 'health' };
      auth: 'none';
    }
  | {
      operation: { kind: 'login' };
      auth: 'login';
      username: string;
      password: string;
    }
  | {
      operation: ProtectedNativeOperation;
      auth: 'required';
    };

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const CURSOR_REGEX = /^v1\.[A-Za-z0-9_-]{21}[AQgw]$/;
const DECIMAL_INT_REGEX = /^(?:0|[1-9][0-9]*)$/;

const ALLOWED_EDGE_TYPES: ReadonlySet<string> = new Set<string>([
  'prerequisite_of',
  'implies',
  'derived_from',
  'generalizes',
  'analogous_to',
  'applied_in',
]);

function parseUuid(id: string): string {
  if (id.length !== 36 || !UUID_REGEX.test(id)) {
    throw new ApiTransportError('configuration');
  }
  return id;
}

function parseCursor(cursor: string): string {
  if (cursor.length !== 25 || !CURSOR_REGEX.test(cursor)) {
    throw new ApiTransportError('configuration');
  }
  return cursor;
}

function parseBoundedInteger(val: string, min: number, max: number): number {
  if (!DECIMAL_INT_REGEX.test(val)) {
    throw new ApiTransportError('configuration');
  }
  const n = Number(val);
  if (!Number.isSafeInteger(n) || n < min || n > max) {
    throw new ApiTransportError('configuration');
  }
  return n;
}

function parseDirection(val: string): NativeDirection {
  if (val === 'predecessors' || val === 'successors') {
    return val;
  }
  throw new ApiTransportError('configuration');
}

function parseEdgeTypes(val: string): NativeEdgeType[] {
  const parts = val.split(',');
  if (parts.length < 1 || parts.length > 6) {
    throw new ApiTransportError('configuration');
  }
  const seen = new Set<string>();
  const result: NativeEdgeType[] = [];
  for (const part of parts) {
    if (!ALLOWED_EDGE_TYPES.has(part) || seen.has(part)) {
      throw new ApiTransportError('configuration');
    }
    seen.add(part);
    result.push(part as NativeEdgeType);
  }
  return result;
}

function parseQueryParams(search: string, allowedKeys: readonly string[]): Map<string, string> {
  const pairs = search.split('&');
  let lastIndex = -1;
  const map = new Map<string, string>();

  for (const pair of pairs) {
    const eqIdx = pair.indexOf('=');
    if (eqIdx <= 0 || eqIdx === pair.length - 1) {
      throw new ApiTransportError('configuration');
    }
    if (pair.indexOf('=', eqIdx + 1) !== -1) {
      throw new ApiTransportError('configuration');
    }
    const key = pair.slice(0, eqIdx);
    const val = pair.slice(eqIdx + 1);

    const keyIdx = allowedKeys.indexOf(key);
    if (keyIdx === -1 || keyIdx <= lastIndex) {
      throw new ApiTransportError('configuration');
    }
    lastIndex = keyIdx;
    map.set(key, val);
  }

  return map;
}

function requireRecord(value: unknown): asserts value is object {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new ApiTransportError('configuration');
  }
  const proto = Object.getPrototypeOf(value);
  if (proto !== Object.prototype && proto !== null) {
    throw new ApiTransportError('configuration');
  }
}

function readOwnData(record: object, key: string): unknown {
  const desc = Object.getOwnPropertyDescriptor(record, key);
  if (!desc || !Object.prototype.hasOwnProperty.call(desc, 'value')) {
    throw new ApiTransportError('configuration');
  }
  return desc.value;
}

function validateLoginBody(body: unknown): { username: string; password: string } {
  requireRecord(body);
  const keys = Reflect.ownKeys(body);
  if (keys.length !== 2 || !keys.includes('username') || !keys.includes('password')) {
    throw new ApiTransportError('configuration');
  }
  const username = readOwnData(body, 'username');
  const password = readOwnData(body, 'password');
  if (typeof username !== 'string' || typeof password !== 'string') {
    throw new ApiTransportError('configuration');
  }
  return { username, password };
}

export function mapNativeBackendRequest(
  path: string,
  options?: Pick<ApiRequestOptions, 'method' | 'auth' | 'body'>
): NativeRequestPlan {
  try {
    return mapRequest(path, options);
  } catch {
    // All validation and reflection failures cross the same redacted boundary.
    throw new ApiTransportError('configuration');
  }
}

function mapRequest(path: string, options: unknown): NativeRequestPlan {
  if (typeof path !== 'string' || path.length === 0 || path.length > 512) {
    throw new ApiTransportError('configuration');
  }

  for (let i = 0; i < path.length; i += 1) {
    const code = path.charCodeAt(i);
    if (code < 0x21 || code > 0x7e) {
      throw new ApiTransportError('configuration');
    }
  }

  if (path.includes('%') || path.includes('#') || path.includes('\\') || path.includes('//')) {
    throw new ApiTransportError('configuration');
  }

  if (!path.startsWith('/')) {
    throw new ApiTransportError('configuration');
  }

  let parsedMethod: unknown;
  let parsedAuth: unknown;
  let parsedBody: unknown;

  if (options !== undefined) {
    requireRecord(options);
    for (const key of Reflect.ownKeys(options)) {
      switch (key) {
        case 'method': parsedMethod = readOwnData(options, key); break;
        case 'auth': parsedAuth = readOwnData(options, key); break;
        case 'body': parsedBody = readOwnData(options, key); break;
        case 'signal': break; // The transport owns cancellation.
        default: throw new ApiTransportError('configuration');
      }
    }
  }

  if (parsedMethod !== undefined && parsedMethod !== 'GET' && parsedMethod !== 'POST') {
    throw new ApiTransportError('configuration');
  }
  if (parsedAuth !== undefined && parsedAuth !== 'required' && parsedAuth !== 'none') {
    throw new ApiTransportError('configuration');
  }

  const effectiveMethod = parsedMethod ?? 'GET';
  const effectiveAuth = parsedAuth ?? 'required';

  const qIdx = path.indexOf('?');
  let pathname: string;
  let search: string | undefined;

  if (qIdx !== -1) {
    pathname = path.slice(0, qIdx);
    search = path.slice(qIdx + 1);
    if (search.length === 0 || search.includes('?')) {
      throw new ApiTransportError('configuration');
    }
  } else {
    pathname = path;
  }

  if (pathname === '/health') {
    if (search !== undefined || effectiveMethod !== 'GET' || parsedAuth !== 'none' || parsedBody !== undefined) {
      throw new ApiTransportError('configuration');
    }
    return {
      operation: { kind: 'health' },
      auth: 'none',
    };
  }

  if (pathname === '/api/v1/auth/login') {
    if (search !== undefined || effectiveMethod !== 'POST' || parsedAuth !== 'none' || parsedBody === undefined) {
      throw new ApiTransportError('configuration');
    }
    const credentials = validateLoginBody(parsedBody);
    return {
      operation: { kind: 'login' },
      auth: 'login',
      username: credentials.username,
      password: credentials.password,
    };
  }

  if (pathname === '/api/v1/auth/me') {
    if (search !== undefined || effectiveMethod !== 'GET' || effectiveAuth !== 'required' || parsedBody !== undefined) {
      throw new ApiTransportError('configuration');
    }
    return {
      operation: { kind: 'me' },
      auth: 'required',
    };
  }

  if (pathname === '/api/v1/auth/logout') {
    if (search !== undefined || effectiveMethod !== 'POST' || effectiveAuth !== 'required' || parsedBody !== undefined) {
      throw new ApiTransportError('configuration');
    }
    return {
      operation: { kind: 'logout' },
      auth: 'required',
    };
  }

  if (pathname === '/api/v1/graph/concepts') {
    if (effectiveMethod !== 'GET' || effectiveAuth !== 'required' || parsedBody !== undefined) {
      throw new ApiTransportError('configuration');
    }
    const params = search !== undefined ? parseQueryParams(search, ['limit', 'cursor']) : null;
    const limitStr = params?.get('limit');
    const cursorStr = params?.get('cursor');
    const limit = limitStr !== undefined ? parseBoundedInteger(limitStr, 1, 500) : undefined;
    const cursor = cursorStr !== undefined ? parseCursor(cursorStr) : undefined;
    return {
      operation: {
        kind: 'concept_catalog',
        ...(limit !== undefined ? { limit } : {}),
        ...(cursor !== undefined ? { cursor } : {}),
      },
      auth: 'required',
    };
  }

  if (pathname.startsWith('/api/v1/graph/concepts/')) {
    if (effectiveMethod !== 'GET' || effectiveAuth !== 'required' || parsedBody !== undefined) {
      throw new ApiTransportError('configuration');
    }
    const remainder = pathname.slice('/api/v1/graph/concepts/'.length);
    const slashIdx = remainder.indexOf('/');

    if (slashIdx === -1) {
      if (search !== undefined) {
        throw new ApiTransportError('configuration');
      }
      const id = parseUuid(remainder);
      return {
        operation: { kind: 'concept_detail', id },
        auth: 'required',
      };
    }

    const id = parseUuid(remainder.slice(0, slashIdx));
    const sub = remainder.slice(slashIdx + 1);

    if (sub === 'neighborhood') {
      const params = search !== undefined
        ? parseQueryParams(search, ['direction', 'edge_types', 'max_depth', 'max_nodes', 'max_edges'])
        : null;
      const directionStr = params?.get('direction');
      const edgeTypesStr = params?.get('edge_types');
      const maxDepthStr = params?.get('max_depth');
      const maxNodesStr = params?.get('max_nodes');
      const maxEdgesStr = params?.get('max_edges');

      const direction = directionStr !== undefined ? parseDirection(directionStr) : undefined;
      const edge_types = edgeTypesStr !== undefined ? parseEdgeTypes(edgeTypesStr) : undefined;
      const max_depth = maxDepthStr !== undefined ? parseBoundedInteger(maxDepthStr, 0, 20) : undefined;
      const max_nodes = maxNodesStr !== undefined ? parseBoundedInteger(maxNodesStr, 1, 500) : undefined;
      const max_edges = maxEdgesStr !== undefined ? parseBoundedInteger(maxEdgesStr, 1, 2000) : undefined;

      return {
        operation: {
          kind: 'concept_neighborhood',
          id,
          ...(direction !== undefined ? { direction } : {}),
          ...(edge_types !== undefined ? { edge_types } : {}),
          ...(max_depth !== undefined ? { max_depth } : {}),
          ...(max_nodes !== undefined ? { max_nodes } : {}),
          ...(max_edges !== undefined ? { max_edges } : {}),
        },
        auth: 'required',
      };
    }

    if (sub === 'learner') {
      if (search !== undefined) {
        throw new ApiTransportError('configuration');
      }
      return {
        operation: { kind: 'learner_dimensions', id },
        auth: 'required',
      };
    }

    throw new ApiTransportError('configuration');
  }

  if (pathname === '/api/v1/lesson-plans') {
    if (effectiveMethod !== 'GET' || effectiveAuth !== 'required' || parsedBody !== undefined) {
      throw new ApiTransportError('configuration');
    }
    const params = search !== undefined ? parseQueryParams(search, ['limit', 'cursor']) : null;
    const limitStr = params?.get('limit');
    const cursorStr = params?.get('cursor');
    const limit = limitStr !== undefined ? parseBoundedInteger(limitStr, 1, 500) : undefined;
    const cursor = cursorStr !== undefined ? parseCursor(cursorStr) : undefined;
    return {
      operation: {
        kind: 'lesson_plan_catalog',
        ...(limit !== undefined ? { limit } : {}),
        ...(cursor !== undefined ? { cursor } : {}),
      },
      auth: 'required',
    };
  }

  if (pathname.startsWith('/api/v1/lesson-plans/')) {
    if (effectiveMethod !== 'GET' || effectiveAuth !== 'required' || parsedBody !== undefined) {
      throw new ApiTransportError('configuration');
    }
    const remainder = pathname.slice('/api/v1/lesson-plans/'.length);
    const slashIdx = remainder.indexOf('/');
    if (slashIdx === -1) {
      throw new ApiTransportError('configuration');
    }
    const id = parseUuid(remainder.slice(0, slashIdx));
    const sub = remainder.slice(slashIdx + 1);

    if (sub === 'subgraph') {
      const params = search !== undefined ? parseQueryParams(search, ['max_nodes', 'max_edges']) : null;
      const maxNodesStr = params?.get('max_nodes');
      const maxEdgesStr = params?.get('max_edges');
      const max_nodes = maxNodesStr !== undefined ? parseBoundedInteger(maxNodesStr, 1, 500) : undefined;
      const max_edges = maxEdgesStr !== undefined ? parseBoundedInteger(maxEdgesStr, 1, 2000) : undefined;
      return {
        operation: {
          kind: 'lesson_plan_subgraph',
          id,
          ...(max_nodes !== undefined ? { max_nodes } : {}),
          ...(max_edges !== undefined ? { max_edges } : {}),
        },
        auth: 'required',
      };
    }

    throw new ApiTransportError('configuration');
  }

  if (pathname.startsWith('/api/v1/documents/')) {
    if (effectiveMethod !== 'GET' || effectiveAuth !== 'required' || parsedBody !== undefined) {
      throw new ApiTransportError('configuration');
    }
    const remainder = pathname.slice('/api/v1/documents/'.length);
    const slashIdx = remainder.indexOf('/');
    if (slashIdx === -1) {
      if (search !== undefined) {
        throw new ApiTransportError('configuration');
      }
      const id = parseUuid(remainder);
      return {
        operation: { kind: 'document_metadata', id },
        auth: 'required',
      };
    }

    const id = parseUuid(remainder.slice(0, slashIdx));
    if (remainder.slice(slashIdx + 1) !== 'content' || search !== undefined) {
      throw new ApiTransportError('configuration');
    }
    return {
      operation: { kind: 'document_content', id },
      auth: 'required',
    };
  }

  throw new ApiTransportError('configuration');
}
