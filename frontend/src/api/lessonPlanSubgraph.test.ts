import { describe, it, expect, vi } from 'vitest';
import {
  createLessonPlanSubgraphApi,
  type LessonPlanSubgraphQuery,
  type LessonPlanSubgraph,
} from './lessonPlanSubgraph';
import { ApiTransportError, ERROR_MESSAGES, type ApiTransport } from './transport';

const PLAN_ID = '123e4567-e89b-12d3-a456-426614174000';
const OTHER_PLAN_ID = '223e4567-e89b-12d3-a456-426614174000';
const TARGET_ID = '987fcdeb-51a2-43d7-b890-123456789abc';
const NODE_2_ID = '6ba7b810-9dad-11d1-80b4-00c04fd430c8';
const NODE_3_ID = '550e8400-e29b-41d4-a716-446655440000';
const EDGE_1_ID = '00000000-0000-4000-8000-000000000001';

const BASE_PATH = `/api/v1/lesson-plans/${PLAN_ID}/subgraph`;
const DEFAULT_OPTIONS = { method: 'GET', auth: 'required' } as const;

function createValidResponse(overrides?: Partial<LessonPlanSubgraph>): LessonPlanSubgraph {
  return {
    plan: {
      id: PLAN_ID,
      title: 'Valid Lesson Plan',
      target_concept_id: TARGET_ID,
    },
    nodes: [
      { id: TARGET_ID, title: 'Target Concept' },
      { id: NODE_2_ID, title: 'Prerequisite Concept' },
    ],
    edges: [
      {
        id: EDGE_1_ID,
        source_concept_id: NODE_2_ID,
        target_concept_id: TARGET_ID,
        edge_type: 'prerequisite_of',
      },
    ],
    truncated: false,
    ...overrides,
  };
}

function makeApi(...args: [unknown?]) {
  const raw = args.length > 0 ? args[0] : createValidResponse();
  const request = vi.fn<ApiTransport['request']>().mockResolvedValue(raw);
  return { request, api: createLessonPlanSubgraphApi({ request }) };
}

function errorMatches(code: 'configuration' | 'protocol') {
  return (error: unknown) =>
    error instanceof ApiTransportError &&
    error.code === code &&
    error.message === ERROR_MESSAGES[code] &&
    error.status === null &&
    !('cause' in (error as unknown as Record<string, unknown>));
}

function forbiddenRead(): never {
  throw new Error('PRIVATE_TEST_CANARY');
}

describe('LessonPlanSubgraphApi', () => {
  // ---------------------------------------------------------------------------
  // 1. Factory Binding & Transport Validation
  // ---------------------------------------------------------------------------
  describe('Factory Binding & Transport Validation', () => {
    it('captures the original callable once with its receiver, without trusting its bind property', async () => {
      const original = vi.fn<ApiTransport['request']>().mockResolvedValue(createValidResponse());
      const transport = { request: Object.defineProperty(original, 'bind', { get: forbiddenRead }) };
      const api = createLessonPlanSubgraphApi(transport);
      transport.request = vi.fn<ApiTransport['request']>();

      const result = await api.getSubgraph(PLAN_ID);
      expect(result.plan.id).toBe(PLAN_ID);
      expect(original.mock.calls).toEqual([[BASE_PATH, DEFAULT_OPTIONS]]);
      expect(original.mock.contexts[0]).toBe(transport);
      expect(transport.request).not.toHaveBeenCalled();
    });

    it('sanitizes transport setup failures', () => {
      const invalidTransports = [
        null,
        undefined,
        123,
        'not-a-transport',
        true,
        {},
        { request: 'not-a-function' },
        { request: 42 },
        { request: null },
        {
          get request(): ApiTransport['request'] {
            return forbiddenRead();
          },
        },
      ];

      for (const bad of invalidTransports) {
        expect(() => createLessonPlanSubgraphApi(bad as unknown as ApiTransport)).toThrow(
          expect.toSatisfy(errorMatches('configuration'))
        );
      }
    });

    it('does not leak canary secret when transport.request getter throws', () => {
      const sensitiveTransport = {
        get request(): ApiTransport['request'] {
          throw new Error('SENSITIVE_SECRET_LEAK');
        },
      };

      let caught: unknown = null;
      try {
        createLessonPlanSubgraphApi(sensitiveTransport as unknown as ApiTransport);
      } catch (err) {
        caught = err;
      }

      expect(caught).toSatisfy(errorMatches('configuration'));
      expect(String(caught)).not.toContain('SENSITIVE_SECRET_LEAK');
    });
  });

  // ---------------------------------------------------------------------------
  // 2. Request Path, Ordering, Query Serialization & Signal
  // ---------------------------------------------------------------------------
  describe('Request Path, Ordering, Query Serialization & Signal', () => {
    it('requests default canonical path without ? when query is undefined or empty', async () => {
      const { request, api } = makeApi();

      await api.getSubgraph(PLAN_ID);
      await api.getSubgraph(PLAN_ID, {});
      await api.getSubgraph(PLAN_ID, { max_nodes: undefined, max_edges: undefined });
      await api.getSubgraph(PLAN_ID, Object.setPrototypeOf({}, null));

      expect(request).toHaveBeenCalledTimes(4);
      for (const call of request.mock.calls) {
        expect(call).toEqual([BASE_PATH, DEFAULT_OPTIONS]);
      }
    });

    it('omits signal property when signal is undefined and passes signal untouched when supplied', async () => {
      const { request, api } = makeApi();
      const get = vi.fn(forbiddenRead);
      const signal = new Proxy(new AbortController().signal, { get });

      await api.getSubgraph(PLAN_ID);
      const firstOptions = request.mock.calls[0][1]!;
      expect('signal' in firstOptions).toBe(false);
      expect(Object.keys(firstOptions).sort()).toEqual(['auth', 'method']);

      await api.getSubgraph(PLAN_ID, undefined, signal);
      expect(get).not.toHaveBeenCalled();
      const secondOptions = request.mock.calls[1][1]!;
      expect(Object.keys(secondOptions).sort()).toEqual(['auth', 'method', 'signal']);
      expect(secondOptions.auth).toBe('required');
      expect(secondOptions.method).toBe('GET');
      expect(secondOptions.signal).toBe(signal);
    });

    it('serializes only supplied query parameters in canonical order: max_nodes then max_edges', async () => {
      const { request, api } = makeApi();

      await api.getSubgraph(PLAN_ID, { max_nodes: 50 });
      expect(request).toHaveBeenLastCalledWith(`${BASE_PATH}?max_nodes=50`, DEFAULT_OPTIONS);

      await api.getSubgraph(PLAN_ID, { max_edges: 300 });
      expect(request).toHaveBeenLastCalledWith(`${BASE_PATH}?max_edges=300`, DEFAULT_OPTIONS);

      // Query has max_edges defined first; output path must place max_nodes first
      await api.getSubgraph(PLAN_ID, { max_edges: 500, max_nodes: 25 });
      expect(request).toHaveBeenLastCalledWith(`${BASE_PATH}?max_nodes=25&max_edges=500`, DEFAULT_OPTIONS);

      // Null prototype record with max_nodes = 2
      await api.getSubgraph(PLAN_ID, Object.setPrototypeOf({ max_nodes: 2 }, null));
      expect(request).toHaveBeenLastCalledWith(`${BASE_PATH}?max_nodes=2`, DEFAULT_OPTIONS);

      const get = vi.fn(forbiddenRead);
      const ownKeys = vi.fn(() => ['max_edges', 'max_nodes']);
      const query = new Proxy({ max_edges: 2000, max_nodes: 500 }, { get, ownKeys });
      await api.getSubgraph(PLAN_ID, query);
      expect(request).toHaveBeenLastCalledWith(`${BASE_PATH}?max_nodes=500&max_edges=2000`, DEFAULT_OPTIONS);
      expect(ownKeys).toHaveBeenCalledTimes(1);
      expect(get).not.toHaveBeenCalled();
    });
  });

  // ---------------------------------------------------------------------------
  // 3. Invalid Request & Configuration Errors
  // ---------------------------------------------------------------------------
  describe('Invalid Request & Configuration Errors', () => {
    it('rejects invalid planId before transport and does not call request', async () => {
      const { request, api } = makeApi();
      const invalidIds: unknown[] = [
        null,
        undefined,
        123,
        '',
        'not-a-uuid',
        '123E4567-E89B-12D3-A456-426614174000', // Uppercase
        '123e4567-e89b-12d3-a456-42661417400', // Too short
        '123e4567-e89b-12d3-a456-4266141740000', // Too long
        ' 123e4567-e89b-12d3-a456-426614174000 ', // Whitespace
        '123e4567-e89b-12d3-a456-42661417400g', // Non-hex char
        { id: PLAN_ID },
      ];

      for (const badId of invalidIds) {
        await expect(api.getSubgraph(badId as string)).rejects.toSatisfy(
          errorMatches('configuration')
        );
      }
      expect(request).not.toHaveBeenCalled();
    });

    it('rejects invalid queries before transport without calling accessors', async () => {
      const { request, api } = makeApi();
      const get = vi.fn(forbiddenRead);

      const invalidQueries = [
        null,
        [],
        'max_nodes=10',
        123,
        true,
        { extra: 1 },
        { max_nodes: 10, unknown_param: true },
        { [Symbol('sym')]: 1 },
        Object.create({ max_nodes: 10 }),
        Object.defineProperty({}, 'max_nodes', { get }),
        Object.defineProperty({}, 'max_edges', { get }),
        new Proxy({}, { ownKeys: forbiddenRead }),
        // max_nodes bounds & coercion
        { max_nodes: 0 },
        { max_nodes: -1 },
        { max_nodes: 501 },
        { max_nodes: 1.5 },
        { max_nodes: '50' },
        { max_nodes: true },
        { max_nodes: NaN },
        { max_nodes: Infinity },
        // max_edges bounds & coercion
        { max_edges: 0 },
        { max_edges: -1 },
        { max_edges: 2001 },
        { max_edges: 2.5 },
        { max_edges: '200' },
        { max_edges: false },
        { max_edges: NaN },
        { max_edges: Infinity },
      ];

      for (const badQuery of invalidQueries) {
        await expect(api.getSubgraph(PLAN_ID, badQuery as LessonPlanSubgraphQuery)).rejects.toSatisfy(
          errorMatches('configuration')
        );
      }
      expect(get).not.toHaveBeenCalled();
      expect(request).not.toHaveBeenCalled();
    });
  });

  // ---------------------------------------------------------------------------
  // 4. Transport Rejection Preservation
  // ---------------------------------------------------------------------------
  describe('Transport Rejection Preservation', () => {
    it('preserves transport rejection identity for typed and general errors', async () => {
      const { request, api } = makeApi();

      const customError = new ApiTransportError('unauthorized', 401);
      request.mockRejectedValueOnce(customError);
      await expect(api.getSubgraph(PLAN_ID)).rejects.toBe(customError);

      const timeoutError = new ApiTransportError('timeout');
      request.mockRejectedValueOnce(timeoutError);
      await expect(api.getSubgraph(PLAN_ID)).rejects.toBe(timeoutError);

      const generalError = new Error('Raw network socket closed');
      request.mockRejectedValueOnce(generalError);
      await expect(api.getSubgraph(PLAN_ID)).rejects.toBe(generalError);
    });
  });

  // ---------------------------------------------------------------------------
  // 5. Fresh Projections & Ownership Shape
  // ---------------------------------------------------------------------------
  describe('Fresh Projections & Ownership Shape', () => {
    it('projects fresh objects without mutating or retaining references to wire objects', async () => {
      const raw = createValidResponse();
      const { api } = makeApi(raw);

      const result = await api.getSubgraph(PLAN_ID);
      expect(result).toEqual(raw);
      expect(result).not.toBe(raw);
      expect(result.plan).not.toBe(raw.plan);
      expect(result.nodes).not.toBe(raw.nodes);
      expect(result.nodes[0]).not.toBe(raw.nodes[0]);
      expect(result.nodes[1]).not.toBe(raw.nodes[1]);
      expect(result.edges).not.toBe(raw.edges);
      expect(result.edges[0]).not.toBe(raw.edges[0]);
    });

    it('accepts null-prototype records across root, plan, nodes and edges', async () => {
      const rawEdge = Object.setPrototypeOf(
        {
          id: EDGE_1_ID,
          source_concept_id: NODE_2_ID,
          target_concept_id: TARGET_ID,
          edge_type: 'prerequisite_of',
        },
        null
      );
      const rawNode1 = Object.setPrototypeOf({ id: TARGET_ID, title: 'Target' }, null);
      const rawNode2 = Object.setPrototypeOf({ id: NODE_2_ID, title: 'Prereq' }, null);
      const rawPlan = Object.setPrototypeOf(
        { id: PLAN_ID, title: 'Plan Title', target_concept_id: TARGET_ID },
        null
      );
      const rawRoot = Object.setPrototypeOf(
        {
          plan: rawPlan,
          nodes: [rawNode1, rawNode2],
          edges: [rawEdge],
          truncated: true,
        },
        null
      );

      const { api } = makeApi(rawRoot);
      const result = await api.getSubgraph(PLAN_ID);
      expect(result.truncated).toBe(true);
      expect(result.plan.title).toBe('Plan Title');
      expect(result.nodes).toHaveLength(2);
      expect(result.edges).toHaveLength(1);
    });

    it('projects nested data descriptors without ordinary array or item reads', async () => {
      const get = vi.fn(forbiddenRead);
      const raw = createValidResponse();

      const rawPlan = new Proxy(raw.plan, { get });
      const rawNode0 = new Proxy(raw.nodes[0], { get });
      const rawNode1 = new Proxy(raw.nodes[1], { get });
      const rawNodes = new Proxy([rawNode0, rawNode1], { get });
      const rawEdge0 = new Proxy(raw.edges[0], { get });
      const rawEdges = new Proxy([rawEdge0], { get });
      const rawRoot = {
        plan: rawPlan,
        nodes: rawNodes,
        edges: rawEdges,
        truncated: false,
      };

      const { api } = makeApi(rawRoot);
      const result = await api.getSubgraph(PLAN_ID);
      expect(get).not.toHaveBeenCalled();
      expect(result.plan.id).toBe(PLAN_ID);
      expect(result.nodes).toHaveLength(2);
      expect(result.edges).toHaveLength(1);
    });

    it('preserves HTML, special characters and empty strings in titles without modification', async () => {
      const raw = createValidResponse();
      raw.plan.title = '<b>Lesson Plan & Summary</b>';
      raw.nodes[0].title = '<script>alert(1)</script>';
      raw.nodes[1].title = '';

      const { api } = makeApi(raw);
      const result = await api.getSubgraph(PLAN_ID);
      expect(result.plan.title).toBe('<b>Lesson Plan & Summary</b>');
      expect(result.nodes[0].title).toBe('<script>alert(1)</script>');
      expect(result.nodes[1].title).toBe('');
    });

    it('accepts empty edges array with nonempty nodes', async () => {
      const raw: LessonPlanSubgraph = {
        plan: {
          id: PLAN_ID,
          title: 'Isolated Target Plan',
          target_concept_id: TARGET_ID,
        },
        nodes: [{ id: TARGET_ID, title: 'Isolated Target' }],
        edges: [],
        truncated: false,
      };

      const { api } = makeApi(raw);
      const result = await api.getSubgraph(PLAN_ID);
      expect(result.edges).toEqual([]);
      expect(result.nodes).toHaveLength(1);
      expect(result.plan.id).toBe(PLAN_ID);
    });

    it('accepts all six valid edge types', async () => {
      const edgeTypes = [
        'prerequisite_of',
        'implies',
        'derived_from',
        'generalizes',
        'analogous_to',
        'applied_in',
      ] as const;

      for (let i = 0; i < edgeTypes.length; i += 1) {
        const edgeType = edgeTypes[i];
        const raw = createValidResponse({
          edges: [
            {
              id: `00000000-0000-4000-8000-${String(i + 1).padStart(12, '0')}`,
              source_concept_id: NODE_2_ID,
              target_concept_id: TARGET_ID,
              edge_type: edgeType,
            },
          ],
        });
        const { api } = makeApi(raw);
        const result = await api.getSubgraph(PLAN_ID);
        expect(result.edges[0].edge_type).toBe(edgeType);
      }
    });
  });

  // ---------------------------------------------------------------------------
  // 6. Topology, Caps & Protocol Error Validation
  // ---------------------------------------------------------------------------
  describe('Topology, Caps & Protocol Error Validation', () => {
    it('rejects malformed root responses', async () => {
      const badRoots = [
        null,
        undefined,
        [],
        'string',
        123,
        {},
        { ...createValidResponse(), extra_field: true },
        Object.create(createValidResponse()),
        Object.defineProperty(createValidResponse(), 'plan', { get: forbiddenRead }),
        { ...createValidResponse(), truncated: 'true' },
        { ...createValidResponse(), truncated: 1 },
        { ...createValidResponse(), truncated: null },
      ];

      for (const bad of badRoots) {
        await expect(makeApi(bad).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
          errorMatches('protocol')
        );
      }
    });

    it('rejects malformed or mismatched plan object', async () => {
      const valid = createValidResponse();
      const badPlans = [
        null,
        [],
        'not-a-plan',
        { ...valid.plan, extra: 1 },
        { id: PLAN_ID, title: 'Title' }, // missing target_concept_id
        { id: OTHER_PLAN_ID, title: valid.plan.title, target_concept_id: TARGET_ID }, // mismatched plan id!
        { id: PLAN_ID.toUpperCase(), title: valid.plan.title, target_concept_id: TARGET_ID }, // uppercase UUID
        { id: 'not-a-uuid', title: valid.plan.title, target_concept_id: TARGET_ID },
        { id: PLAN_ID, title: 123, target_concept_id: TARGET_ID }, // non-string title
        { id: PLAN_ID, title: valid.plan.title, target_concept_id: 'bad-target' },
        { id: PLAN_ID, title: valid.plan.title, target_concept_id: TARGET_ID.toUpperCase() },
        Object.defineProperty({ ...valid.plan }, 'id', { get: forbiddenRead }),
      ];

      for (const badPlan of badPlans) {
        const raw = { ...valid, plan: badPlan };
        await expect(makeApi(raw).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
          errorMatches('protocol')
        );
      }
    });

    it('enforces that target concept is present and first in nodes', async () => {
      const valid = createValidResponse();

      // Target concept is at index 1 instead of index 0
      const targetSecond = {
        ...valid,
        nodes: [
          { id: NODE_2_ID, title: 'Prereq First' },
          { id: TARGET_ID, title: 'Target Second' },
        ],
      };
      await expect(makeApi(targetSecond).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
        errorMatches('protocol')
      );

      // Target concept is not in nodes at all
      const targetMissing = {
        ...valid,
        nodes: [
          { id: NODE_2_ID, title: 'Node 2' },
          { id: NODE_3_ID, title: 'Node 3' },
        ],
        edges: [
          {
            id: EDGE_1_ID,
            source_concept_id: NODE_2_ID,
            target_concept_id: NODE_3_ID,
            edge_type: 'prerequisite_of' as const,
          },
        ],
      };
      await expect(makeApi(targetMissing).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
        errorMatches('protocol')
      );
    });

    it('rejects empty or duplicate nodes', async () => {
      const valid = createValidResponse();

      // Empty nodes array
      const emptyNodes = { ...valid, nodes: [] };
      await expect(makeApi(emptyNodes).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
        errorMatches('protocol')
      );

      // Duplicate node ID
      const duplicateNodes = {
        ...valid,
        nodes: [
          { id: TARGET_ID, title: 'Target' },
          { id: TARGET_ID, title: 'Duplicate Target' },
        ],
      };
      await expect(makeApi(duplicateNodes).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
        errorMatches('protocol')
      );
    });

    it('rejects malformed nodes array or node objects', async () => {
      const valid = createValidResponse();
      const get = vi.fn(forbiddenRead);

      const badNodes = [
        null,
        'not-an-array',
        new Array(2), // sparse array
        Object.assign([{ id: TARGET_ID, title: 'Target' }], { extra: 1 }), // extra array key
        Object.defineProperty([{ id: TARGET_ID, title: 'Target' }], '0', { get }), // array index accessor
        new Proxy([{ id: TARGET_ID, title: 'Target' }], { ownKeys: () => ['length', 'substituted'] }),
        Object.setPrototypeOf([{ id: TARGET_ID, title: 'Target' }], null), // altered prototype
        [null],
        [{ id: TARGET_ID }], // missing title
        [{ id: TARGET_ID, title: 'Target', extra: 1 }], // extra key
        [{ id: 'bad-uuid', title: 'Target' }],
        [{ id: TARGET_ID, title: 123 }], // non-string title
      ];

      for (const nodes of badNodes) {
        const raw = { ...valid, nodes, edges: [] };
        await expect(makeApi(raw).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
          errorMatches('protocol')
        );
      }
      expect(get).not.toHaveBeenCalled();
    });

    it('checks default (100) and explicit max_nodes before visiting array keys', async () => {
      const valid = createValidResponse();
      const ownKeys = vi.fn(forbiddenRead);

      // Oversized against default cap of 100
      const oversizedDefault = {
        ...valid,
        nodes: new Proxy(new Array(101), { ownKeys }),
      };
      await expect(makeApi(oversizedDefault).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
        errorMatches('protocol')
      );
      expect(ownKeys).not.toHaveBeenCalled();

      // Oversized against explicit cap of 5
      const oversizedExplicit = {
        ...valid,
        nodes: new Proxy(new Array(6), { ownKeys }),
      };
      await expect(
        makeApi(oversizedExplicit).api.getSubgraph(PLAN_ID, { max_nodes: 5 })
      ).rejects.toSatisfy(errorMatches('protocol'));
      expect(ownKeys).not.toHaveBeenCalled();
    });

    it('rejects duplicate or malformed edges', async () => {
      const valid = createValidResponse();

      // Duplicate edge ID
      const duplicateEdges = {
        ...valid,
        edges: [
          valid.edges[0],
          { ...valid.edges[0] },
        ],
      };
      await expect(makeApi(duplicateEdges).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
        errorMatches('protocol')
      );

      // Self edge
      const selfEdge = {
        ...valid,
        edges: [
          {
            id: EDGE_1_ID,
            source_concept_id: TARGET_ID,
            target_concept_id: TARGET_ID,
            edge_type: 'prerequisite_of' as const,
          },
        ],
      };
      await expect(makeApi(selfEdge).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
        errorMatches('protocol')
      );

      // Endpoint not in nodes
      const missingEndpoint = {
        ...valid,
        edges: [
          {
            id: EDGE_1_ID,
            source_concept_id: NODE_3_ID, // NODE_3_ID not in valid.nodes
            target_concept_id: TARGET_ID,
            edge_type: 'prerequisite_of' as const,
          },
        ],
      };
      await expect(makeApi(missingEndpoint).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
        errorMatches('protocol')
      );

      // Invalid edge type
      const invalidEdgeType = {
        ...valid,
        edges: [
          {
            ...valid.edges[0],
            edge_type: 'unknown_type' as unknown as 'prerequisite_of',
          },
        ],
      };
      await expect(makeApi(invalidEdgeType).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
        errorMatches('protocol')
      );
    });

    it('rejects malformed edges array or edge objects', async () => {
      const valid = createValidResponse();
      const get = vi.fn(forbiddenRead);

      const badEdges = [
        null,
        'not-an-array',
        new Array(1), // sparse
        Object.assign([valid.edges[0]], { extra: 1 }),
        Object.defineProperty([valid.edges[0]], '0', { get }),
        new Proxy([valid.edges[0]], { ownKeys: () => ['length', 'sub'] }),
        Object.setPrototypeOf([valid.edges[0]], null),
        [null],
        [{ ...valid.edges[0], extra: 1 }],
        [{ id: EDGE_1_ID, source_concept_id: NODE_2_ID, target_concept_id: TARGET_ID }], // missing edge_type
        [{ ...valid.edges[0], id: 'bad-uuid' }],
        [{ ...valid.edges[0], source_concept_id: 'bad-uuid' }],
        [{ ...valid.edges[0], target_concept_id: 'bad-uuid' }],
      ];

      for (const edges of badEdges) {
        const raw = { ...valid, edges };
        await expect(makeApi(raw).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
          errorMatches('protocol')
        );
      }
      expect(get).not.toHaveBeenCalled();
    });

    it('accepts dense projections at both explicit upper bounds', async () => {
      const uuid = (sequence: number): string =>
        `00000000-0000-4000-8000-${sequence.toString(16).padStart(12, '0')}`;
      const nodes = Array.from({ length: 500 }, (_, i) => ({ id: uuid(i + 1), title: 'Concept' }));
      const edges: LessonPlanSubgraph['edges'] = Array.from({ length: 2000 }, (_, i) => ({
        id: uuid(501 + i),
        source_concept_id: nodes[i % 500].id,
        target_concept_id: nodes[(i % 500 + 1 + Math.floor(i / 500)) % 500].id,
        edge_type: 'prerequisite_of',
      }));
      const raw = createValidResponse({
        plan: { id: PLAN_ID, title: 'At capacity', target_concept_id: nodes[0].id },
        nodes,
        edges,
      });
      await expect(makeApi(raw).api.getSubgraph(PLAN_ID, { max_nodes: 500, max_edges: 2000 }))
        .resolves.toEqual(raw);
    });

    it('checks default (200) and explicit max_edges before visiting array keys', async () => {
      const valid = createValidResponse();
      const ownKeys = vi.fn(forbiddenRead);

      // Oversized against default cap of 200
      const oversizedDefault = {
        ...valid,
        edges: new Proxy(new Array(201), { ownKeys }),
      };
      await expect(makeApi(oversizedDefault).api.getSubgraph(PLAN_ID)).rejects.toSatisfy(
        errorMatches('protocol')
      );
      expect(ownKeys).not.toHaveBeenCalled();

      // Oversized against explicit cap of 10
      const oversizedExplicit = {
        ...valid,
        edges: new Proxy(new Array(11), { ownKeys }),
      };
      await expect(
        makeApi(oversizedExplicit).api.getSubgraph(PLAN_ID, { max_edges: 10 })
      ).rejects.toSatisfy(errorMatches('protocol'));
      expect(ownKeys).not.toHaveBeenCalled();
    });
  });
});
