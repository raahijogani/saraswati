import { ApiTransportError, type ApiTransport, type ApiRequestOptions } from './transport';
import type { paths, components } from './generated/v1';

type NeighborhoodGet = paths['/api/v1/graph/concepts/{concept_id}/neighborhood']['get'];

export type GraphNeighborhood = NeighborhoodGet['responses'][200]['content']['application/json'];
export type GraphNeighborhoodQuery = NonNullable<NeighborhoodGet['parameters']['query']>;

type AllowedEdgeType = components['schemas']['EdgeType'];

const ALLOWED_EDGE_TYPES: ReadonlySet<AllowedEdgeType> = new Set<AllowedEdgeType>([
  'prerequisite_of',
  'implies',
  'derived_from',
  'generalizes',
  'analogous_to',
  'applied_in',
]);

const ALLOWED_QUERY_KEYS: ReadonlySet<string> = new Set([
  'direction',
  'edge_types',
  'max_depth',
  'max_nodes',
  'max_edges',
]);

const ROOT_KEYS: ReadonlySet<string> = new Set(['nodes', 'edges', 'truncated']);
const NODE_KEYS: ReadonlySet<string> = new Set(['id', 'title']);
const EDGE_KEYS: ReadonlySet<string> = new Set(['id', 'source_concept_id', 'target_concept_id', 'edge_type']);

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

function isCanonicalUuid(value: unknown): value is string {
  return typeof value === 'string' && value.length === 36 && UUID_REGEX.test(value);
}

function isBoundedInteger(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max;
}

function readRecord(
  value: unknown,
  allowedKeys: ReadonlySet<string>,
  exact: boolean
): { record: object; keys: string[] } {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new Error('Not a plain record');
  }
  const proto = Object.getPrototypeOf(value);
  if (proto !== Object.prototype && proto !== null) {
    throw new Error('Invalid record prototype');
  }
  const ownKeys = Reflect.ownKeys(value);
  if (exact && ownKeys.length !== allowedKeys.size) {
    throw new Error('Record key count mismatch');
  }
  const keys: string[] = [];
  for (const key of ownKeys) {
    if (typeof key !== 'string' || !allowedKeys.has(key)) {
      throw new Error('Disallowed record key');
    }
    keys.push(key);
  }
  return { record: value, keys };
}

function readOwnDataProperty(target: object, key: string): unknown {
  const desc = Object.getOwnPropertyDescriptor(target, key);
  if (!desc || !Object.prototype.hasOwnProperty.call(desc, 'value')) {
    throw new Error('Not an own data descriptor');
  }
  return desc.value;
}

function validateDenseArray(
  value: unknown,
  min: number,
  max: number
): unknown[] {
  if (!Array.isArray(value) || Object.getPrototypeOf(value) !== Array.prototype) {
    throw new Error('Not an array');
  }
  const len = readOwnDataProperty(value, 'length');
  if (!isBoundedInteger(len, min, max)) {
    throw new Error('Array length out of bounds');
  }
  const ownKeys = new Set(Reflect.ownKeys(value));
  if (ownKeys.size !== len + 1 || !ownKeys.has('length')) {
    throw new Error('Array ownKeys length mismatch');
  }
  const items: unknown[] = [];
  for (let i = 0; i < len; i += 1) {
    const key = String(i);
    if (!ownKeys.has(key)) {
      throw new Error('Missing array index');
    }
    items.push(readOwnDataProperty(value, key));
  }
  return items;
}

export interface GraphNeighborhoodApi {
  getNeighborhood(
    conceptId: string,
    query?: GraphNeighborhoodQuery,
    signal?: AbortSignal
  ): Promise<GraphNeighborhood>;
}

interface ValidatedQueryConfig {
  path: string;
  allowedResponseEdgeTypes: ReadonlySet<AllowedEdgeType>;
  effectiveMaxNodes: number;
  effectiveMaxEdges: number;
}

function validateAndBuildQueryConfig(conceptId: string, rawQuery: unknown): ValidatedQueryConfig {
  const basePath = `/api/v1/graph/concepts/${conceptId}/neighborhood`;

  if (rawQuery === undefined) {
    return {
      path: basePath,
      allowedResponseEdgeTypes: new Set<AllowedEdgeType>(['prerequisite_of']),
      effectiveMaxNodes: 100,
      effectiveMaxEdges: 1000,
    };
  }

  const { record: queryRecord, keys } = readRecord(rawQuery, ALLOWED_QUERY_KEYS, false);

  let validatedDirection: 'predecessors' | 'successors' | undefined;
  let validatedEdgeTypes: string | undefined;
  let allowedResponseEdgeTypes: Set<AllowedEdgeType> = new Set<AllowedEdgeType>(['prerequisite_of']);
  let validatedMaxDepth: number | undefined;
  let validatedMaxNodes: number | undefined;
  let validatedMaxEdges: number | undefined;

  for (const key of keys) {
    const val = readOwnDataProperty(queryRecord, key);
    if (val === undefined) {
      continue;
    }

    if (key === 'direction') {
      if (val !== 'predecessors' && val !== 'successors') {
        throw new Error('Invalid direction');
      }
      validatedDirection = val;
    } else if (key === 'edge_types') {
      if (typeof val !== 'string' || val.length < 1 || val.length > 128) {
        throw new Error('Invalid edge_types');
      }
      const parts = val.split(',');
      if (parts.length < 1 || parts.length > 6) {
        throw new Error('Invalid edge_types count');
      }
      const seen = new Set<AllowedEdgeType>();
      for (const part of parts) {
        if (!ALLOWED_EDGE_TYPES.has(part as AllowedEdgeType) || seen.has(part as AllowedEdgeType)) {
          throw new Error('Invalid or duplicate edge_type');
        }
        seen.add(part as AllowedEdgeType);
      }
      validatedEdgeTypes = parts.join(',');
      allowedResponseEdgeTypes = seen;
    } else if (key === 'max_depth') {
      if (!isBoundedInteger(val, 0, 20)) {
        throw new Error('Invalid max_depth');
      }
      validatedMaxDepth = val;
    } else if (key === 'max_nodes') {
      if (!isBoundedInteger(val, 1, 500)) {
        throw new Error('Invalid max_nodes');
      }
      validatedMaxNodes = val;
    } else if (key === 'max_edges') {
      if (!isBoundedInteger(val, 1, 2000)) {
        throw new Error('Invalid max_edges');
      }
      validatedMaxEdges = val;
    }
  }

  const queryParts: string[] = [];
  if (validatedDirection !== undefined) {
    queryParts.push(`direction=${validatedDirection}`);
  }
  if (validatedEdgeTypes !== undefined) {
    queryParts.push(`edge_types=${validatedEdgeTypes}`);
  }
  if (validatedMaxDepth !== undefined) {
    queryParts.push(`max_depth=${validatedMaxDepth}`);
  }
  if (validatedMaxNodes !== undefined) {
    queryParts.push(`max_nodes=${validatedMaxNodes}`);
  }
  if (validatedMaxEdges !== undefined) {
    queryParts.push(`max_edges=${validatedMaxEdges}`);
  }

  const path = queryParts.length > 0 ? `${basePath}?${queryParts.join('&')}` : basePath;

  return {
    path,
    allowedResponseEdgeTypes,
    effectiveMaxNodes: validatedMaxNodes ?? 100,
    effectiveMaxEdges: validatedMaxEdges ?? 1000,
  };
}

function validateNeighborhoodResponse(
  raw: unknown,
  requestedConceptId: string,
  allowedResponseEdgeTypes: ReadonlySet<AllowedEdgeType>,
  effectiveMaxNodes: number,
  effectiveMaxEdges: number
): GraphNeighborhood {
  const { record: rootRecord } = readRecord(raw, ROOT_KEYS, true);

  const rawTruncated = readOwnDataProperty(rootRecord, 'truncated');
  if (typeof rawTruncated !== 'boolean') {
    throw new Error('Invalid truncated');
  }

  const rawNodes = readOwnDataProperty(rootRecord, 'nodes');
  const rawEdges = readOwnDataProperty(rootRecord, 'edges');

  const nodesList = validateDenseArray(rawNodes, 1, effectiveMaxNodes);
  const edgesList = validateDenseArray(rawEdges, 0, effectiveMaxEdges);

  const seenNodeIds = new Set<string>();
  const projectedNodes: { id: string; title: string }[] = [];

  for (const rawNode of nodesList) {
    const { record: nodeRecord } = readRecord(rawNode, NODE_KEYS, true);
    const id = readOwnDataProperty(nodeRecord, 'id');
    const title = readOwnDataProperty(nodeRecord, 'title');

    if (!isCanonicalUuid(id) || typeof title !== 'string') {
      throw new Error('Invalid node');
    }
    if (seenNodeIds.has(id)) {
      throw new Error('Duplicate node id');
    }
    seenNodeIds.add(id);
    projectedNodes.push({ id, title });
  }

  if (!seenNodeIds.has(requestedConceptId)) {
    throw new Error('Missing requested conceptId in nodes');
  }

  const seenEdgeIds = new Set<string>();
  const projectedEdges: {
    edge_type: AllowedEdgeType;
    id: string;
    source_concept_id: string;
    target_concept_id: string;
  }[] = [];

  for (const rawEdge of edgesList) {
    const { record: edgeRecord } = readRecord(rawEdge, EDGE_KEYS, true);
    const id = readOwnDataProperty(edgeRecord, 'id');
    const source_concept_id = readOwnDataProperty(edgeRecord, 'source_concept_id');
    const target_concept_id = readOwnDataProperty(edgeRecord, 'target_concept_id');
    const edge_type = readOwnDataProperty(edgeRecord, 'edge_type');

    if (
      !isCanonicalUuid(id) ||
      !isCanonicalUuid(source_concept_id) ||
      !isCanonicalUuid(target_concept_id) ||
      typeof edge_type !== 'string' ||
      !allowedResponseEdgeTypes.has(edge_type as AllowedEdgeType)
    ) {
      throw new Error('Invalid edge fields');
    }

    if (seenEdgeIds.has(id)) {
      throw new Error('Duplicate edge id');
    }
    seenEdgeIds.add(id);

    if (source_concept_id === target_concept_id) {
      throw new Error('Self edge');
    }

    if (!seenNodeIds.has(source_concept_id) || !seenNodeIds.has(target_concept_id)) {
      throw new Error('Edge endpoint not in nodes');
    }

    projectedEdges.push({
      edge_type: edge_type as AllowedEdgeType,
      id,
      source_concept_id,
      target_concept_id,
    });
  }

  return {
    edges: projectedEdges,
    nodes: projectedNodes,
    truncated: rawTruncated,
  };
}

export function createGraphNeighborhoodApi(transport: ApiTransport): GraphNeighborhoodApi {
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
    async getNeighborhood(
      conceptId: string,
      query?: GraphNeighborhoodQuery,
      signal?: AbortSignal
    ): Promise<GraphNeighborhood> {
      let config: ValidatedQueryConfig;
      let options: ApiRequestOptions;

      try {
        if (!isCanonicalUuid(conceptId)) {
          throw new Error('Invalid conceptId');
        }
        config = validateAndBuildQueryConfig(conceptId, query);

        options = {
          method: 'GET',
          auth: 'required',
        };
        if (signal !== undefined) {
          options.signal = signal;
        }
      } catch {
        throw new ApiTransportError('configuration');
      }

      const raw = await request(config.path, options);

      try {
        return validateNeighborhoodResponse(
          raw,
          conceptId,
          config.allowedResponseEdgeTypes,
          config.effectiveMaxNodes,
          config.effectiveMaxEdges
        );
      } catch {
        throw new ApiTransportError('protocol');
      }
    },
  };
}
