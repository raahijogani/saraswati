import { describe, it, expect, vi, beforeEach, assert } from 'vitest';
import {
  createGraphNeighborhoodApi,
  type GraphNeighborhoodApi,
  type GraphNeighborhoodQuery,
  type GraphNeighborhood,
} from './graphNeighborhood';

type AllowedEdgeType = GraphNeighborhood['edges'][number]['edge_type'];
import {
  ApiTransportError,
  type ApiTransport,
  ERROR_MESSAGES,
} from './transport';

describe('GraphNeighborhoodApi', () => {
  const ROOT_ID = '123e4567-e89b-12d3-a456-426614174000';
  const NODE_2_ID = '987fcdeb-51a2-43d7-b890-123456789abc';
  const NODE_3_ID = '6ba7b810-9dad-11d1-80b4-00c04fd430c8';
  const EDGE_1_ID = '00000000-0000-4000-8000-000000000001';
  const EDGE_2_ID = '00000000-0000-4000-8000-000000000002';

  let mockTransport: ApiTransport;
  let requestMock: ReturnType<typeof vi.fn<ApiTransport['request']>>;
  let api: GraphNeighborhoodApi;

  const createValidResponse = (overrides?: Partial<GraphNeighborhood>): GraphNeighborhood => ({
    nodes: [
      { id: ROOT_ID, title: 'Root Concept' },
      { id: NODE_2_ID, title: 'Prerequisite Concept' },
    ],
    edges: [
      {
        id: EDGE_1_ID,
        source_concept_id: NODE_2_ID,
        target_concept_id: ROOT_ID,
        edge_type: 'prerequisite_of',
      },
    ],
    truncated: false,
    ...overrides,
  });

  beforeEach(() => {
    vi.restoreAllMocks();
    requestMock = vi.fn<ApiTransport['request']>();
    mockTransport = {
      request: requestMock,
    };
    api = createGraphNeighborhoodApi(mockTransport);
  });

  // ---------------------------------------------------------------------------
  // 1. Factory Binding & Transport Validation
  // ---------------------------------------------------------------------------
  describe('Factory Binding & Transport Validation', () => {
    it('binds request method preserving transport receiver (this)', async () => {
      let boundSelf: unknown = null;
      const customTransport: ApiTransport = {
        async request(_path, _options) {
          boundSelf = this;
          return createValidResponse();
        },
      };
      const customApi = createGraphNeighborhoodApi(customTransport);
      await customApi.getNeighborhood(ROOT_ID);
      expect(boundSelf).toBe(customTransport);
    });

    it('rejects invalid or malformed transport with fresh configuration error', () => {
      const invalidTransports: unknown[] = [
        null,
        undefined,
        123,
        'not-a-transport',
        true,
        {},
        { request: 'not-a-function' },
        { request: 42 },
        { request: null },
      ];

      for (const bad of invalidTransports) {
        expect(() => createGraphNeighborhoodApi(bad as ApiTransport)).toThrow(ApiTransportError);
        try {
          createGraphNeighborhoodApi(bad as ApiTransport);
        } catch (err) {
          expect(err).toBeInstanceOf(ApiTransportError);
          const transportErr = err as ApiTransportError;
          expect(transportErr.code).toBe('configuration');
          expect(transportErr.message).toBe(ERROR_MESSAGES.configuration);
        }
      }
    });

    it('catches throwing transport.request getter and sanitizes configuration error without leaking canary', () => {
      const sensitiveTransport = {
        get request(): ApiTransport['request'] {
          throw new Error('SENSITIVE_SECRET_LEAK');
        },
      };

      let caught: unknown = null;
      try {
        createGraphNeighborhoodApi(sensitiveTransport as unknown as ApiTransport);
      } catch (err) {
        caught = err;
      }

      expect(caught).toBeInstanceOf(ApiTransportError);
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('configuration');
      expect(transportErr.message).toBe(ERROR_MESSAGES.configuration);
      expect(String(caught)).not.toContain('SENSITIVE_SECRET_LEAK');
    });
  });

  // ---------------------------------------------------------------------------
  // 2. Request Path, Ordering & Options Construction
  // ---------------------------------------------------------------------------
  describe('Request Path, Ordering & Options Construction', () => {
    it('requests default canonical path without ? when query is undefined or empty', async () => {
      requestMock.mockResolvedValueOnce(createValidResponse());

      const res = await api.getNeighborhood(ROOT_ID);
      expect(res.nodes).toHaveLength(2);
      expect(requestMock).toHaveBeenCalledTimes(1);
      expect(requestMock).toHaveBeenCalledWith(`/api/v1/graph/concepts/${ROOT_ID}/neighborhood`, {
        method: 'GET',
        auth: 'required',
      });
      const options = requestMock.mock.calls[0][1]!;
      expect('body' in options).toBe(false);
      expect('signal' in options).toBe(false);

      requestMock.mockResolvedValueOnce(createValidResponse());
      await api.getNeighborhood(ROOT_ID, {});
      expect(requestMock).toHaveBeenLastCalledWith(`/api/v1/graph/concepts/${ROOT_ID}/neighborhood`, {
        method: 'GET',
        auth: 'required',
      });

      requestMock.mockResolvedValueOnce(createValidResponse());
      await api.getNeighborhood(ROOT_ID, {
        direction: undefined,
        edge_types: undefined,
        max_depth: undefined,
        max_nodes: undefined,
        max_edges: undefined,
      });
      expect(requestMock).toHaveBeenLastCalledWith(`/api/v1/graph/concepts/${ROOT_ID}/neighborhood`, {
        method: 'GET',
        auth: 'required',
      });
    });

    it('constructs deterministic path with fixed keys in fixed order and literal commas', async () => {
      requestMock.mockResolvedValueOnce(createValidResponse());

      // Pass query in shuffled order
      const query: GraphNeighborhoodQuery = {
        max_edges: 500,
        direction: 'predecessors',
        max_nodes: 50,
        edge_types: 'prerequisite_of,implies',
        max_depth: 3,
      };

      await api.getNeighborhood(ROOT_ID, query);
      expect(requestMock).toHaveBeenCalledWith(
        `/api/v1/graph/concepts/${ROOT_ID}/neighborhood?direction=predecessors&edge_types=prerequisite_of,implies&max_depth=3&max_nodes=50&max_edges=500`,
        {
          method: 'GET',
          auth: 'required',
        }
      );
    });

    it('handles depth 0 query correctly as max_depth=0', async () => {
      requestMock.mockResolvedValueOnce(createValidResponse());

      await api.getNeighborhood(ROOT_ID, { max_depth: 0 });
      expect(requestMock).toHaveBeenCalledWith(
        `/api/v1/graph/concepts/${ROOT_ID}/neighborhood?max_depth=0`,
        {
          method: 'GET',
          auth: 'required',
        }
      );
    });

    it('canonical integer serialization converts -0 to 0', async () => {
      requestMock.mockResolvedValueOnce(createValidResponse());

      await api.getNeighborhood(ROOT_ID, { max_depth: -0 });
      expect(requestMock).toHaveBeenCalledWith(
        `/api/v1/graph/concepts/${ROOT_ID}/neighborhood?max_depth=0`,
        {
          method: 'GET',
          auth: 'required',
        }
      );
    });

    it('forwards AbortSignal identity to options only when supplied', async () => {
      const controller = new AbortController();
      requestMock.mockResolvedValueOnce(createValidResponse());

      await api.getNeighborhood(ROOT_ID, undefined, controller.signal);
      expect(requestMock).toHaveBeenCalledTimes(1);
      const options = requestMock.mock.calls[0][1]!;
      expect(options.signal).toBe(controller.signal);
    });

    it('omits signal from options when signal is undefined', async () => {
      requestMock.mockResolvedValueOnce(createValidResponse());

      await api.getNeighborhood(ROOT_ID, { direction: 'successors' }, undefined);
      const options = requestMock.mock.calls[0][1]!;
      expect('signal' in options).toBe(false);
    });

    it('never includes token, diagnostics, or credentials in path or options', async () => {
      requestMock.mockResolvedValueOnce(createValidResponse());

      await api.getNeighborhood(ROOT_ID, { direction: 'successors', max_depth: 2 });
      const [path, options] = requestMock.mock.calls[0];
      assert(options);
      expect(path).not.toContain('token');
      expect(path).not.toContain('auth');
      expect(path).not.toContain('bearer');
      expect('body' in options).toBe(false);
      expect('headers' in options).toBe(false);
    });
  });

  // ---------------------------------------------------------------------------
  // 3. Bounds & Enum Inputs
  // ---------------------------------------------------------------------------
  describe('Bounds & Enum Inputs', () => {
    it('accepts valid direction enums and rejects invalid directions', async () => {
      for (const dir of ['predecessors', 'successors'] as const) {
        requestMock.mockResolvedValueOnce(createValidResponse());
        await api.getNeighborhood(ROOT_ID, { direction: dir });
        expect(requestMock).toHaveBeenLastCalledWith(
          `/api/v1/graph/concepts/${ROOT_ID}/neighborhood?direction=${dir}`,
          expect.any(Object)
        );
      }

      for (const bad of ['incoming', 'outgoing', 'PREDECESSORS', ''] as const) {
        await expect(
          api.getNeighborhood(ROOT_ID, { direction: bad as unknown as 'predecessors' })
        ).rejects.toThrow(ApiTransportError);
      }
    });

    it('accepts each of the 6 backend edge types individually and preserves original order', async () => {
      const types: AllowedEdgeType[] = [
        'prerequisite_of',
        'implies',
        'derived_from',
        'generalizes',
        'analogous_to',
        'applied_in',
      ];

      for (const t of types) {
        requestMock.mockResolvedValueOnce(
          createValidResponse({
            edges: [
              {
                id: EDGE_1_ID,
                source_concept_id: NODE_2_ID,
                target_concept_id: ROOT_ID,
                edge_type: t,
              },
            ],
          })
        );
        await api.getNeighborhood(ROOT_ID, { edge_types: t });
        expect(requestMock).toHaveBeenLastCalledWith(
          `/api/v1/graph/concepts/${ROOT_ID}/neighborhood?edge_types=${t}`,
          expect.any(Object)
        );
      }

      // Preserves original order with literal commas
      const reversed = 'applied_in,generalizes,prerequisite_of';
      requestMock.mockResolvedValueOnce(
        createValidResponse({
          edges: [
            {
              id: EDGE_1_ID,
              source_concept_id: NODE_2_ID,
              target_concept_id: ROOT_ID,
              edge_type: 'applied_in',
            },
          ],
        })
      );
      await api.getNeighborhood(ROOT_ID, { edge_types: reversed });
      expect(requestMock).toHaveBeenLastCalledWith(
        `/api/v1/graph/concepts/${ROOT_ID}/neighborhood?edge_types=${reversed}`,
        expect.any(Object)
      );
    });

    it('rejects malformed edge_types (empty, duplicates, unknown, spaces, >6, >128 chars)', async () => {
      const badEdgeTypes = [
        '',
        ' ',
        'prerequisite_of,',
        ',prerequisite_of',
        'prerequisite_of,implies,prerequisite_of', // duplicate
        'implies,implies', // duplicate
        'unknown_edge_type',
        ' prerequisite_of',
        'prerequisite_of, implies',
        'prerequisite_of,implies,derived_from,generalizes,analogous_to,applied_in,extra', // > 6
        'a'.repeat(129), // > 128 chars
      ];

      for (const bad of badEdgeTypes) {
        await expect(
          api.getNeighborhood(ROOT_ID, { edge_types: bad as unknown as string })
        ).rejects.toThrow(ApiTransportError);
      }
    });

    it('enforces exact max_depth bounds (0..20) and rejects non-integers', async () => {
      requestMock.mockResolvedValueOnce(createValidResponse());
      await api.getNeighborhood(ROOT_ID, { max_depth: 0 });
      requestMock.mockResolvedValueOnce(createValidResponse());
      await api.getNeighborhood(ROOT_ID, { max_depth: 20 });

      const badDepths = [-1, 21, 1.5, NaN, Infinity, -Infinity];
      for (const bad of badDepths) {
        await expect(api.getNeighborhood(ROOT_ID, { max_depth: bad })).rejects.toThrow(
          ApiTransportError
        );
      }
    });

    it('enforces exact max_nodes bounds (1..500) and rejects non-integers', async () => {
      requestMock.mockResolvedValueOnce({
        nodes: [{ id: ROOT_ID, title: 'Root' }],
        edges: [],
        truncated: false,
      });
      await api.getNeighborhood(ROOT_ID, { max_nodes: 1 });

      requestMock.mockResolvedValueOnce(createValidResponse());
      await api.getNeighborhood(ROOT_ID, { max_nodes: 500 });

      const badNodes = [0, -1, 501, 10.5, NaN, Infinity];
      for (const bad of badNodes) {
        await expect(api.getNeighborhood(ROOT_ID, { max_nodes: bad })).rejects.toThrow(
          ApiTransportError
        );
      }
    });

    it('enforces exact max_edges bounds (1..2000) and rejects non-integers', async () => {
      requestMock.mockResolvedValueOnce(createValidResponse());
      await api.getNeighborhood(ROOT_ID, { max_edges: 1 });
      requestMock.mockResolvedValueOnce(createValidResponse());
      await api.getNeighborhood(ROOT_ID, { max_edges: 2000 });

      const badEdges = [0, -1, 2001, 5.5, NaN, Infinity];
      for (const bad of badEdges) {
        await expect(api.getNeighborhood(ROOT_ID, { max_edges: bad })).rejects.toThrow(
          ApiTransportError
        );
      }
    });
  });

  // ---------------------------------------------------------------------------
  // 4. Input Validation & Descriptor Isolation (Invalid input not sent)
  // ---------------------------------------------------------------------------
  describe('Input Validation & Descriptor Isolation', () => {
    it('rejects invalid conceptId without calling transport', async () => {
      const badIds = [
        null,
        undefined,
        123,
        '',
        'not-a-uuid',
        '123e4567-e89b-12d3-a456-42661417400', // 35 chars
        '123e4567-e89b-12d3-a456-4266141740000', // 37 chars
        '123E4567-E89B-12D3-A456-426614174000', // uppercase hex
        '123e4567-e89b-12d3-a456-42661417400g', // non-hex
        ' 123e4567-e89b-12d3-a456-426614174000 ',
      ];

      for (const bad of badIds) {
        let caught: unknown = null;
        try {
          await api.getNeighborhood(bad as unknown as string);
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        expect((caught as ApiTransportError).code).toBe('configuration');
      }
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('rejects prototype-polluted or non-plain query records', async () => {
      class CustomQuery {
        direction = 'successors';
      }
      const badQueries = [
        new CustomQuery(),
        Object.create({ direction: 'successors' }),
        ['not', 'an', 'object'],
        'query-string',
        123,
      ];

      for (const bad of badQueries) {
        await expect(
          api.getNeighborhood(ROOT_ID, bad as unknown as GraphNeighborhoodQuery)
        ).rejects.toThrow(ApiTransportError);
      }
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('rejects query with unknown keys or symbol properties', async () => {
      const badQueries: unknown[] = [
        { unknown_field: 'value' },
        { [Symbol('sym')]: 'value' },
        { max_depth: 2, extra: true },
      ];

      for (const bad of badQueries) {
        await expect(
          api.getNeighborhood(ROOT_ID, bad as unknown as GraphNeighborhoodQuery)
        ).rejects.toThrow(ApiTransportError);
      }
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('rejects query property accessors without invoking getters and redacting message', async () => {
      let getterCalled = false;
      const dangerousQuery = {};
      Object.defineProperty(dangerousQuery, 'max_depth', {
        get() {
          getterCalled = true;
          throw new Error('LEAKED_CANARY');
        },
        enumerable: true,
      });

      let caught: unknown = null;
      try {
        await api.getNeighborhood(ROOT_ID, dangerousQuery as GraphNeighborhoodQuery);
      } catch (err) {
        caught = err;
      }

      expect(getterCalled).toBe(false);
      expect(caught).toBeInstanceOf(ApiTransportError);
      expect((caught as ApiTransportError).code).toBe('configuration');
      expect(String(caught)).not.toContain('LEAKED_CANARY');
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('reads the validated query key snapshot and each descriptor only once', async () => {
      const ownKeys = vi.fn(Reflect.ownKeys);
      const getOwnPropertyDescriptor = vi.fn(Reflect.getOwnPropertyDescriptor);
      const target = { max_depth: 0 };
      const query = new Proxy(target, { ownKeys, getOwnPropertyDescriptor });
      requestMock.mockResolvedValueOnce(createValidResponse());

      await api.getNeighborhood(ROOT_ID, query);
      expect(ownKeys).toHaveBeenCalledTimes(1);
      expect(getOwnPropertyDescriptor.mock.calls).toEqual([[target, 'max_depth']]);
      expect(requestMock.mock.calls[0]?.[0]).toContain('?max_depth=0');
    });

    it('passes the signal through without inspecting it; transport owns cancellation', async () => {
      const signal = new Proxy(new AbortController().signal, {
        get: vi.fn(() => { throw new Error('Signal accessed before transport'); }),
      });
      const expected = createValidResponse();
      requestMock.mockResolvedValueOnce(expected);
      await expect(api.getNeighborhood(ROOT_ID, undefined, signal)).resolves.toEqual(expected);
      expect(requestMock.mock.calls[0]?.[1]?.signal).toBe(signal);
    });
  });

  // ---------------------------------------------------------------------------
  // 5. Transport Failure Preservation
  // ---------------------------------------------------------------------------
  describe('Transport Failure Preservation', () => {
    it('preserves transport rejection error instances unchanged', async () => {
      const customTransportError = new ApiTransportError('unauthorized', 401);
      requestMock.mockRejectedValueOnce(customTransportError);

      await expect(api.getNeighborhood(ROOT_ID)).rejects.toBe(customTransportError);

      const arbitraryError = new Error('Custom network dropped');
      requestMock.mockRejectedValueOnce(arbitraryError);

      await expect(api.getNeighborhood(ROOT_ID)).rejects.toBe(arbitraryError);
    });
  });

  // ---------------------------------------------------------------------------
  // 6. Response Projection & Fresh Copies
  // ---------------------------------------------------------------------------
  describe('Response Projection & Fresh Copies', () => {
    it('returns fresh root, arrays, and records without returning injected references', async () => {
      const raw = createValidResponse();
      requestMock.mockResolvedValueOnce(raw);

      const res = await api.getNeighborhood(ROOT_ID);
      expect(res).toEqual(raw);
      expect(res).not.toBe(raw);
      expect(res.nodes).not.toBe(raw.nodes);
      expect(res.edges).not.toBe(raw.edges);
      expect(res.nodes[0]).not.toBe(raw.nodes[0]);
      expect(res.edges[0]).not.toBe(raw.edges[0]);
    });

    it('accepts valid response with 0 edges', async () => {
      const validZeroEdges: GraphNeighborhood = {
        nodes: [{ id: ROOT_ID, title: 'Isolated Root' }],
        edges: [],
        truncated: false,
      };
      requestMock.mockResolvedValueOnce(validZeroEdges);

      const res = await api.getNeighborhood(ROOT_ID);
      expect(res.nodes).toHaveLength(1);
      expect(res.edges).toHaveLength(0);
      expect(res.truncated).toBe(false);
    });

    it('rejects non-object, non-plain prototype, missing keys, extra keys, or accessors on root', async () => {
      const badRoots: unknown[] = [
        null,
        undefined,
        'string-response',
        123,
        [],
        Object.create({ nodes: [], edges: [], truncated: false }),
        { nodes: [], edges: [] }, // missing truncated
        { edges: [], truncated: false }, // missing nodes
        { nodes: [], truncated: false }, // missing edges
        { ...createValidResponse(), extra_root_key: true },
        { ...createValidResponse(), [Symbol('extra')]: true },
      ];

      for (const bad of badRoots) {
        requestMock.mockResolvedValueOnce(bad);
        await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
      }

      // Root accessor
      const accessorRoot = {};
      Object.defineProperty(accessorRoot, 'nodes', {
        get() {
          throw new Error('CANARY');
        },
        enumerable: true,
      });
      Object.defineProperty(accessorRoot, 'edges', { value: [] });
      Object.defineProperty(accessorRoot, 'truncated', { value: false });
      requestMock.mockResolvedValueOnce(accessorRoot);

      let caught: unknown = null;
      try {
        await api.getNeighborhood(ROOT_ID);
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      expect((caught as ApiTransportError).code).toBe('protocol');
      expect(String(caught)).not.toContain('CANARY');
    });

    it('rejects non-boolean truncated property', async () => {
      const badTruncated = [0, 1, 'true', null, undefined];
      for (const val of badTruncated) {
        requestMock.mockResolvedValueOnce({
          ...createValidResponse(),
          truncated: val,
        });
        await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
      }
    });
  });

  // ---------------------------------------------------------------------------
  // 7. Array Shape, Density & Bounds
  // ---------------------------------------------------------------------------
  describe('Array Shape, Density & Bounds', () => {
    it('rejects empty nodes array (must be >= 1 node)', async () => {
      requestMock.mockResolvedValueOnce({
        nodes: [],
        edges: [],
        truncated: false,
      });
      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
    });

    it('rejects nodes exceeding effective max_nodes bound', async () => {
      // Default effective max_nodes is 100
      const nodes101 = Array.from({ length: 101 }, (_, i) => ({
        id: i === 0 ? ROOT_ID : `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`,
        title: `Node ${i}`,
      }));

      requestMock.mockResolvedValueOnce({
        nodes: nodes101,
        edges: [],
        truncated: true,
      });
      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);

      // Query with max_nodes: 2 rejects 3 nodes
      const nodes3 = [
        { id: ROOT_ID, title: 'Root' },
        { id: NODE_2_ID, title: 'Node 2' },
        { id: NODE_3_ID, title: 'Node 3' },
      ];
      requestMock.mockResolvedValueOnce({
        nodes: nodes3,
        edges: [],
        truncated: true,
      });
      await expect(api.getNeighborhood(ROOT_ID, { max_nodes: 2 })).rejects.toThrow(
        ApiTransportError
      );
    });

    it('hard bound before indices: bounds length before enumerating keys', async () => {
      // Create an array whose length is 101 (exceeds default 100)
      // and whose ownKeys or indexing would throw if accessed
      const targetArray = new Array(101);

      let ownKeysEnumerated = false;
      const proxyArray = new Proxy(targetArray, {
        ownKeys(t) {
          ownKeysEnumerated = true;
          return Reflect.ownKeys(t);
        },
      });

      requestMock.mockResolvedValueOnce({
        nodes: proxyArray,
        edges: [],
        truncated: true,
      });

      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
      expect(ownKeysEnumerated).toBe(false);
    });

    it('does not invoke Proxy Get trap when reading array length', async () => {
      let getTrapCalled = false;
      const validNodes = [
        { id: ROOT_ID, title: 'Root' },
        { id: NODE_2_ID, title: 'Node 2' },
      ];
      const proxyNodes = new Proxy(validNodes, {
        get(t, prop, receiver) {
          if (prop === 'length') {
            getTrapCalled = true;
          }
          return Reflect.get(t, prop, receiver);
        },
      });

      requestMock.mockResolvedValueOnce({
        nodes: proxyNodes,
        edges: [],
        truncated: false,
      });

      const res = await api.getNeighborhood(ROOT_ID);
      expect(res.nodes).toHaveLength(2);
      expect(getTrapCalled).toBe(false);
    });

    it('requires the exact indices in the array own-key snapshot', async () => {
      const raw = createValidResponse();
      const nodes = new Proxy(raw.nodes, {
        ownKeys: () => ['0', 'length', 'not-an-index'],
      });
      requestMock.mockResolvedValueOnce({ ...raw, nodes });
      await expect(api.getNeighborhood(ROOT_ID)).rejects.toMatchObject({ code: 'protocol' });
    });

    it('rejects sparse arrays (holes) and arrays with extra properties', async () => {
      // Sparse nodes
      const sparseNodes = new Array(2);
      sparseNodes[0] = { id: ROOT_ID, title: 'Root' };
      // sparseNodes[1] is empty hole
      requestMock.mockResolvedValueOnce({
        nodes: sparseNodes,
        edges: [],
        truncated: false,
      });
      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);

      // Node array with extra property
      const extraPropNodes = [{ id: ROOT_ID, title: 'Root' }];
      (extraPropNodes as unknown as { extra: string }).extra = 'forbidden';
      requestMock.mockResolvedValueOnce({
        nodes: extraPropNodes,
        edges: [],
        truncated: false,
      });
      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);

      // Sparse edges
      const sparseEdges = new Array(1);
      requestMock.mockResolvedValueOnce({
        nodes: [{ id: ROOT_ID, title: 'Root' }],
        edges: sparseEdges,
        truncated: false,
      });
      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
    });

    it('rejects edges exceeding effective max_edges bound', async () => {
      // Query with max_edges: 1 rejects 2 edges
      requestMock.mockResolvedValueOnce(createValidResponse({
        edges: [
          {
            id: EDGE_1_ID,
            source_concept_id: NODE_2_ID,
            target_concept_id: ROOT_ID,
            edge_type: 'prerequisite_of',
          },
          {
            id: EDGE_2_ID,
            source_concept_id: ROOT_ID,
            target_concept_id: NODE_2_ID,
            edge_type: 'prerequisite_of',
          },
        ],
      }));

      await expect(api.getNeighborhood(ROOT_ID, { max_edges: 1 })).rejects.toThrow(
        ApiTransportError
      );
    });
  });

  // ---------------------------------------------------------------------------
  // 8. Graph Projection Constraints (Nodes, Edges, Start Root, Endpoints)
  // ---------------------------------------------------------------------------
  describe('Graph Projection Constraints', () => {
    it('rejects node with invalid UUID, missing fields, extra keys, or non-string title', async () => {
      const badNodes = [
        { id: ROOT_ID }, // missing title
        { title: 'Title' }, // missing id
        { id: ROOT_ID, title: 123 }, // non-string title
        { id: ROOT_ID, title: 'Title', extra: true }, // extra key
        { id: '123E4567-E89B-12D3-A456-426614174000', title: 'Uppercase UUID' },
        { id: 'invalid-uuid', title: 'Invalid' },
      ];

      for (const bad of badNodes) {
        requestMock.mockResolvedValueOnce({
          nodes: [bad],
          edges: [],
          truncated: false,
        });
        await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
      }
    });

    it('rejects response if requested start concept is missing from nodes array', async () => {
      requestMock.mockResolvedValueOnce({
        nodes: [
          { id: NODE_2_ID, title: 'Other Concept' },
          { id: NODE_3_ID, title: 'Another Concept' },
        ],
        edges: [],
        truncated: false,
      });

      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
    });

    it('rejects duplicate node IDs', async () => {
      requestMock.mockResolvedValueOnce({
        nodes: [
          { id: ROOT_ID, title: 'Root Node' },
          { id: ROOT_ID, title: 'Duplicate Root Node' },
        ],
        edges: [],
        truncated: false,
      });

      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
    });

    it('rejects edge with invalid UUID, missing fields, or extra keys', async () => {
      const badEdges = [
        {
          id: EDGE_1_ID,
          source_concept_id: NODE_2_ID,
          target_concept_id: ROOT_ID,
          // missing edge_type
        },
        {
          id: EDGE_1_ID,
          source_concept_id: 'bad-uuid',
          target_concept_id: ROOT_ID,
          edge_type: 'prerequisite_of',
        },
        {
          id: EDGE_1_ID,
          source_concept_id: NODE_2_ID,
          target_concept_id: 'bad-uuid',
          edge_type: 'prerequisite_of',
        },
        {
          id: 'bad-uuid',
          source_concept_id: NODE_2_ID,
          target_concept_id: ROOT_ID,
          edge_type: 'prerequisite_of',
        },
        {
          id: EDGE_1_ID,
          source_concept_id: NODE_2_ID,
          target_concept_id: ROOT_ID,
          edge_type: 'prerequisite_of',
          extra: true,
        },
      ];

      for (const bad of badEdges) {
        requestMock.mockResolvedValueOnce({
          nodes: [
            { id: ROOT_ID, title: 'Root' },
            { id: NODE_2_ID, title: 'Node 2' },
          ],
          edges: [bad],
          truncated: false,
        });
        await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
      }
    });

    it('rejects duplicate edge IDs', async () => {
      requestMock.mockResolvedValueOnce({
        nodes: [
          { id: ROOT_ID, title: 'Root' },
          { id: NODE_2_ID, title: 'Node 2' },
          { id: NODE_3_ID, title: 'Node 3' },
        ],
        edges: [
          {
            id: EDGE_1_ID,
            source_concept_id: NODE_2_ID,
            target_concept_id: ROOT_ID,
            edge_type: 'prerequisite_of',
          },
          {
            id: EDGE_1_ID, // duplicate edge id
            source_concept_id: NODE_3_ID,
            target_concept_id: ROOT_ID,
            edge_type: 'prerequisite_of',
          },
        ],
        truncated: false,
      });

      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
    });

    it('rejects self edge (source_concept_id === target_concept_id)', async () => {
      requestMock.mockResolvedValueOnce({
        nodes: [{ id: ROOT_ID, title: 'Root' }],
        edges: [
          {
            id: EDGE_1_ID,
            source_concept_id: ROOT_ID,
            target_concept_id: ROOT_ID,
            edge_type: 'prerequisite_of',
          },
        ],
        truncated: false,
      });

      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
    });

    it('rejects stray endpoints where source or target is not in nodes array', async () => {
      // Source not in nodes
      requestMock.mockResolvedValueOnce({
        nodes: [{ id: ROOT_ID, title: 'Root' }],
        edges: [
          {
            id: EDGE_1_ID,
            source_concept_id: NODE_2_ID, // not in nodes
            target_concept_id: ROOT_ID,
            edge_type: 'prerequisite_of',
          },
        ],
        truncated: false,
      });
      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);

      // Target not in nodes
      requestMock.mockResolvedValueOnce({
        nodes: [{ id: ROOT_ID, title: 'Root' }],
        edges: [
          {
            id: EDGE_1_ID,
            source_concept_id: ROOT_ID,
            target_concept_id: NODE_3_ID, // not in nodes
            edge_type: 'prerequisite_of',
          },
        ],
        truncated: false,
      });
      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);
    });

    it('rejects filtered edges not in query selected edge types (or default prerequisite_of)', async () => {
      // 1. Default query expects prerequisite_of only; edge has implies -> rejected
      requestMock.mockResolvedValueOnce(
        createValidResponse({
          edges: [
            {
              id: EDGE_1_ID,
              source_concept_id: NODE_2_ID,
              target_concept_id: ROOT_ID,
              edge_type: 'implies',
            },
          ],
        })
      );
      await expect(api.getNeighborhood(ROOT_ID)).rejects.toThrow(ApiTransportError);

      // 2. Query selected 'implies'; edge has 'prerequisite_of' -> rejected
      requestMock.mockResolvedValueOnce(
        createValidResponse({
          edges: [
            {
              id: EDGE_1_ID,
              source_concept_id: NODE_2_ID,
              target_concept_id: ROOT_ID,
              edge_type: 'prerequisite_of',
            },
          ],
        })
      );
      await expect(
        api.getNeighborhood(ROOT_ID, { edge_types: 'implies' })
      ).rejects.toThrow(ApiTransportError);

      // 3. Query selected 'implies'; edge has 'implies' -> accepted
      requestMock.mockResolvedValueOnce(
        createValidResponse({
          edges: [
            {
              id: EDGE_1_ID,
              source_concept_id: NODE_2_ID,
              target_concept_id: ROOT_ID,
              edge_type: 'implies',
            },
          ],
        })
      );
      const res = await api.getNeighborhood(ROOT_ID, { edge_types: 'implies' });
      expect(res.edges[0].edge_type).toBe('implies');
    });

    it('sanitizes foreign descriptor or property getter exceptions into fresh protocol error', async () => {
      const throwingNode = {};
      Object.defineProperty(throwingNode, 'id', {
        get() {
          throw new Error('SENSITIVE_LEAK_IN_NODE_GETTER');
        },
        enumerable: true,
      });
      Object.defineProperty(throwingNode, 'title', { value: 'Title' });

      requestMock.mockResolvedValueOnce({
        nodes: [throwingNode],
        edges: [],
        truncated: false,
      });

      let caught: unknown = null;
      try {
        await api.getNeighborhood(ROOT_ID);
      } catch (err) {
        caught = err;
      }

      expect(caught).toBeInstanceOf(ApiTransportError);
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('protocol');
      expect(transportErr.message).toBe(ERROR_MESSAGES.protocol);
      expect(String(caught)).not.toContain('SENSITIVE_LEAK_IN_NODE_GETTER');
    });
  });
});
