import { ApiTransportError, type ApiTransport, type ApiRequestOptions } from './transport';
import type { paths, components } from './generated/v1';

type SubgraphGet = paths['/api/v1/lesson-plans/{plan_id}/subgraph']['get'];

export type LessonPlanSubgraph = SubgraphGet['responses'][200]['content']['application/json'];
export type LessonPlanSubgraphQuery = NonNullable<SubgraphGet['parameters']['query']>;

export interface LessonPlanSubgraphApi {
  getSubgraph(
    planId: string,
    query?: LessonPlanSubgraphQuery,
    signal?: AbortSignal
  ): Promise<LessonPlanSubgraph>;
}

type AllowedEdgeType = components['schemas']['EdgeType'];

const ALLOWED_EDGE_TYPES: ReadonlySet<AllowedEdgeType> = new Set<AllowedEdgeType>([
  'prerequisite_of',
  'implies',
  'derived_from',
  'generalizes',
  'analogous_to',
  'applied_in',
]);

const ROOT_KEYS: ReadonlySet<string> = new Set(['plan', 'nodes', 'edges', 'truncated']);
const PLAN_KEYS: ReadonlySet<string> = new Set(['id', 'title', 'target_concept_id']);
const NODE_KEYS: ReadonlySet<string> = new Set(['id', 'title']);
const EDGE_KEYS: ReadonlySet<string> = new Set(['id', 'source_concept_id', 'target_concept_id', 'edge_type']);

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const hasOwnProp = Object.prototype.hasOwnProperty;

function isCanonicalUuid(val: unknown): val is string {
  return typeof val === 'string' && val.length === 36 && UUID_REGEX.test(val);
}

function isPlainOrNullRecord(val: unknown): val is Record<string, unknown> {
  if (typeof val !== 'object' || val === null || Array.isArray(val)) {
    return false;
  }
  const proto = Object.getPrototypeOf(val);
  return proto === Object.prototype || proto === null;
}

function readOwnDataProperty(target: object, key: string): unknown {
  const desc = Object.getOwnPropertyDescriptor(target, key);
  if (!desc || !hasOwnProp.call(desc, 'value')) {
    throw new Error('Not an own data descriptor');
  }
  return desc.value;
}

function validateExactRecord(val: unknown, expectedKeys: ReadonlySet<string>): object {
  if (!isPlainOrNullRecord(val)) {
    throw new Error('Not a plain or null-prototype record');
  }
  const ownKeys = Reflect.ownKeys(val);
  if (ownKeys.length !== expectedKeys.size) {
    throw new Error('Record key count mismatch');
  }
  for (const key of ownKeys) {
    if (typeof key !== 'string' || !expectedKeys.has(key)) {
      throw new Error('Disallowed record key');
    }
  }
  return val;
}

function validateDenseArray(val: unknown, min: number, max: number): unknown[] {
  if (!Array.isArray(val) || Object.getPrototypeOf(val) !== Array.prototype) {
    throw new Error('Not a standard array');
  }
  const len = readOwnDataProperty(val, 'length');
  if (typeof len !== 'number' || !Number.isInteger(len) || len < min || len > max) {
    throw new Error('Array length out of bounds');
  }
  const ownKeys = Reflect.ownKeys(val);
  if (ownKeys.length !== len + 1) {
    throw new Error('Array ownKeys length mismatch');
  }
  const keySet = new Set(ownKeys);
  if (!keySet.has('length')) {
    throw new Error('Missing length key');
  }
  const items: unknown[] = [];
  for (let i = 0; i < len; i += 1) {
    const key = String(i);
    if (!keySet.has(key)) {
      throw new Error('Missing array index');
    }
    items.push(readOwnDataProperty(val, key));
  }
  return items;
}

interface ValidatedQuery {
  readonly maxNodes?: number;
  readonly maxEdges?: number;
  readonly effectiveMaxNodes: number;
  readonly effectiveMaxEdges: number;
}

function validateQuery(query: unknown): ValidatedQuery {
  if (query === undefined) {
    return {
      effectiveMaxNodes: 100,
      effectiveMaxEdges: 200,
    };
  }

  if (!isPlainOrNullRecord(query)) {
    throw new ApiTransportError('configuration');
  }

  const ownKeys = Reflect.ownKeys(query);
  let validatedMaxNodes: number | undefined;
  let validatedMaxEdges: number | undefined;

  for (const key of ownKeys) {
    if (key !== 'max_nodes' && key !== 'max_edges') {
      throw new ApiTransportError('configuration');
    }
    const val = readOwnDataProperty(query, key);
    if (val === undefined) continue;
    const cap = key === 'max_nodes' ? 500 : 2000;
    if (typeof val !== 'number' || !Number.isInteger(val) || val < 1 || val > cap) {
      throw new ApiTransportError('configuration');
    }
    if (key === 'max_nodes') validatedMaxNodes = val;
    else validatedMaxEdges = val;
  }

  return {
    maxNodes: validatedMaxNodes,
    maxEdges: validatedMaxEdges,
    effectiveMaxNodes: validatedMaxNodes ?? 100,
    effectiveMaxEdges: validatedMaxEdges ?? 200,
  };
}

function buildRequestPath(planId: string, maxNodes?: number, maxEdges?: number): string {
  const basePath = `/api/v1/lesson-plans/${planId}/subgraph`;
  const params: string[] = [];
  if (maxNodes !== undefined) {
    params.push(`max_nodes=${maxNodes}`);
  }
  if (maxEdges !== undefined) {
    params.push(`max_edges=${maxEdges}`);
  }
  if (params.length === 0) {
    return basePath;
  }
  return `${basePath}?${params.join('&')}`;
}

function validateAndProjectSubgraphResponse(
  raw: unknown,
  requestedPlanId: string,
  effectiveMaxNodes: number,
  effectiveMaxEdges: number
): LessonPlanSubgraph {
  const rawObj = validateExactRecord(raw, ROOT_KEYS);

  const rawTruncated = readOwnDataProperty(rawObj, 'truncated');
  if (typeof rawTruncated !== 'boolean') {
    throw new Error('Invalid truncated');
  }

  const planObj = validateExactRecord(readOwnDataProperty(rawObj, 'plan'), PLAN_KEYS);
  const rawNodes = readOwnDataProperty(rawObj, 'nodes');
  const rawEdges = readOwnDataProperty(rawObj, 'edges');
  const planId = readOwnDataProperty(planObj, 'id');
  const planTitle = readOwnDataProperty(planObj, 'title');
  const planTargetConceptId = readOwnDataProperty(planObj, 'target_concept_id');

  if (!isCanonicalUuid(planId) || planId !== requestedPlanId) {
    throw new Error('Invalid or mismatched plan id');
  }
  if (typeof planTitle !== 'string') {
    throw new Error('Invalid plan title');
  }
  if (!isCanonicalUuid(planTargetConceptId)) {
    throw new Error('Invalid plan target_concept_id');
  }

  const nodesList = validateDenseArray(rawNodes, 1, effectiveMaxNodes);
  const seenNodeIds = new Set<string>();
  const projectedNodes: LessonPlanSubgraph['nodes'] = [];

  for (const rawNode of nodesList) {
    const nodeObj = validateExactRecord(rawNode, NODE_KEYS);
    const id = readOwnDataProperty(nodeObj, 'id');
    const title = readOwnDataProperty(nodeObj, 'title');

    if (!isCanonicalUuid(id) || typeof title !== 'string') {
      throw new Error('Invalid node');
    }
    if (seenNodeIds.has(id)) {
      throw new Error('Duplicate node id');
    }
    seenNodeIds.add(id);
    projectedNodes.push({ id, title });
  }

  if (projectedNodes[0].id !== planTargetConceptId) {
    throw new Error('Target concept not first node');
  }

  const edgesList = validateDenseArray(rawEdges, 0, effectiveMaxEdges);
  const seenEdgeIds = new Set<string>();
  const projectedEdges: LessonPlanSubgraph['edges'] = [];

  for (const rawEdge of edgesList) {
    const edgeObj = validateExactRecord(rawEdge, EDGE_KEYS);
    const id = readOwnDataProperty(edgeObj, 'id');
    const source_concept_id = readOwnDataProperty(edgeObj, 'source_concept_id');
    const target_concept_id = readOwnDataProperty(edgeObj, 'target_concept_id');
    const edge_type = readOwnDataProperty(edgeObj, 'edge_type');

    if (
      !isCanonicalUuid(id) ||
      !isCanonicalUuid(source_concept_id) ||
      !isCanonicalUuid(target_concept_id) ||
      typeof edge_type !== 'string' ||
      !ALLOWED_EDGE_TYPES.has(edge_type as AllowedEdgeType)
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
    plan: {
      id: planId,
      target_concept_id: planTargetConceptId,
      title: planTitle,
    },
    nodes: projectedNodes,
    edges: projectedEdges,
    truncated: rawTruncated,
  };
}

export function createLessonPlanSubgraphApi(transport: ApiTransport): LessonPlanSubgraphApi {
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
    async getSubgraph(
      planId: string,
      query?: LessonPlanSubgraphQuery,
      signal?: AbortSignal
    ): Promise<LessonPlanSubgraph> {
      let requestPath: string;
      let effectiveMaxNodes: number;
      let effectiveMaxEdges: number;
      let options: ApiRequestOptions;

      try {
        if (!isCanonicalUuid(planId)) {
          throw new ApiTransportError('configuration');
        }

        const validatedQuery = validateQuery(query);
        requestPath = buildRequestPath(planId, validatedQuery.maxNodes, validatedQuery.maxEdges);
        effectiveMaxNodes = validatedQuery.effectiveMaxNodes;
        effectiveMaxEdges = validatedQuery.effectiveMaxEdges;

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

      const raw = await request(requestPath, options);

      try {
        return validateAndProjectSubgraphResponse(
          raw,
          planId,
          effectiveMaxNodes,
          effectiveMaxEdges
        );
      } catch {
        throw new ApiTransportError('protocol');
      }
    },
  };
}
