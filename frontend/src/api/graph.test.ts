import { describe, it, expect, vi, beforeEach } from 'vitest';
import {
  createGraphApi,
  type GraphApi,
  type GraphConceptQuery,
  type GraphConceptPage,
  type GraphConceptDetail,
} from './graph';
import {
  ApiTransportError,
  type ApiTransport,
  ERROR_MESSAGES,
} from './transport';

describe('GraphApi', () => {
  const VALID_UUID_1 = '123e4567-e89b-12d3-a456-426614174000';
  const VALID_UUID_2 = '987fcdeb-51a2-43d7-b890-123456789abc';
  const VALID_UUID_V1 = '6ba7b810-9dad-11d1-80b4-00c04fd430c8';
  const VALID_UUID_NIL = '00000000-0000-0000-0000-000000000000';
  const VALID_UUID_MAX = 'ffffffff-ffff-ffff-ffff-ffffffffffff';
  const VALID_CURSOR_1 = 'v1.AAAAAAAAAAAAAAAAAAAAAA';
  const VALID_CURSOR_2 = 'v1.a-b_0123456789ABCDEF01';

  let mockTransport: ApiTransport;
  let requestMock: ReturnType<typeof vi.fn<ApiTransport['request']>>;
  let api: GraphApi;

  beforeEach(() => {
    vi.restoreAllMocks();
    requestMock = vi.fn<ApiTransport['request']>();
    mockTransport = {
      request: requestMock,
    };
    api = createGraphApi(mockTransport);
  });

  // ---------------------------------------------------------------------------
  // 1. Factory Binding & Transport Validation
  // ---------------------------------------------------------------------------
  describe('Factory Binding & Transport Validation', () => {
    it('binds request method preserving transport context', async () => {
      let boundSelf: unknown = null;
      const customTransport: ApiTransport = {
        async request(_path, _options) {
          boundSelf = this;
          return { items: [], next_cursor: null };
        },
      };
      const customApi = createGraphApi(customTransport);
      await customApi.listConcepts();
      expect(boundSelf).toBe(customTransport);
    });

    it('rejects invalid or malformed transport with configuration error', () => {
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
        expect(() => createGraphApi(bad as ApiTransport)).toThrow(ApiTransportError);
        try {
          createGraphApi(bad as ApiTransport);
        } catch (err) {
          expect(err).toBeInstanceOf(ApiTransportError);
          const transportErr = err as ApiTransportError;
          expect(transportErr.code).toBe('configuration');
          expect(transportErr.message).toBe(ERROR_MESSAGES.configuration);
        }
      }
    });

    it('sanitizes a throw while reading transport.request without leaking sensitive error', () => {
      const sensitiveTransport = {
        get request(): ApiTransport['request'] {
          throw new Error('SENSITIVE_DB_PASSWORD_LEAK');
        },
      };

      let caught: unknown = null;
      try {
        createGraphApi(sensitiveTransport as unknown as ApiTransport);
      } catch (err) {
        caught = err;
      }

      expect(caught).toBeInstanceOf(ApiTransportError);
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('configuration');
      expect(transportErr.message).toBe(ERROR_MESSAGES.configuration);
      expect(String(caught)).not.toContain('SENSITIVE_DB_PASSWORD_LEAK');
      expect((transportErr as unknown as { cause?: unknown }).cause).toBeUndefined();
    });
  });

  // ---------------------------------------------------------------------------
  // 2. listConcepts Request Options, Canonical Paths, and Query Parameter Encoding
  // ---------------------------------------------------------------------------
  describe('listConcepts Request Options and Path Encoding', () => {
    it('requests GET /api/v1/graph/concepts with auth:required and no body when query is omitted', async () => {
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });

      const res: GraphConceptPage = await api.listConcepts();
      expect(res).toEqual({ items: [], next_cursor: null });
      expect(requestMock).toHaveBeenCalledTimes(1);
      expect(requestMock).toHaveBeenCalledWith('/api/v1/graph/concepts', {
        method: 'GET',
        auth: 'required',
      });
      const options = requestMock.mock.calls[0][1]!;
      expect('body' in options).toBe(false);
      expect('signal' in options).toBe(false);
    });

    it('requests canonical path without ? when query is explicit undefined', async () => {
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });

      const res = await api.listConcepts(undefined);
      expect(res).toEqual({ items: [], next_cursor: null });
      expect(requestMock).toHaveBeenCalledWith('/api/v1/graph/concepts', {
        method: 'GET',
        auth: 'required',
      });
    });

    it('requests canonical path without ? for empty or explicit undefined query fields', async () => {
      const emptyQueries: (GraphConceptQuery | undefined)[] = [
        {},
        { limit: undefined },
        { cursor: undefined },
        { limit: undefined, cursor: undefined },
      ];

      for (const query of emptyQueries) {
        requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });
        await api.listConcepts(query);
        expect(requestMock).toHaveBeenLastCalledWith('/api/v1/graph/concepts', {
          method: 'GET',
          auth: 'required',
        });
      }
    });

    it('encodes explicit limit query as literal decimal without empty ?', async () => {
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });

      await api.listConcepts({ limit: 50 });
      expect(requestMock).toHaveBeenCalledWith('/api/v1/graph/concepts?limit=50', {
        method: 'GET',
        auth: 'required',
      });
    });

    it('encodes explicit cursor query', async () => {
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });

      await api.listConcepts({ cursor: VALID_CURSOR_1 });
      expect(requestMock).toHaveBeenCalledWith(`/api/v1/graph/concepts?cursor=${VALID_CURSOR_1}`, {
        method: 'GET',
        auth: 'required',
      });
    });

    it('encodes fixed order: limit then cursor, regardless of input property order', async () => {
      // Input object with cursor defined first
      const query1 = { cursor: VALID_CURSOR_1, limit: 10 };
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });

      await api.listConcepts(query1);
      expect(requestMock).toHaveBeenLastCalledWith(
        `/api/v1/graph/concepts?limit=10&cursor=${VALID_CURSOR_1}`,
        {
          method: 'GET',
          auth: 'required',
        }
      );

      // Input object with limit defined first
      const query2 = { limit: 25, cursor: VALID_CURSOR_2 };
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });

      await api.listConcepts(query2);
      expect(requestMock).toHaveBeenLastCalledWith(
        `/api/v1/graph/concepts?limit=25&cursor=${VALID_CURSOR_2}`,
        {
          method: 'GET',
          auth: 'required',
        }
      );
    });

    it('forwards AbortSignal identity only when supplied', async () => {
      const controller = new AbortController();
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });

      await api.listConcepts(undefined, controller.signal);
      expect(requestMock).toHaveBeenCalledTimes(1);
      const options = requestMock.mock.calls[0][1]!;
      expect(options.signal).toBe(controller.signal);
    });

    it('does not include signal in options when signal parameter is explicitly undefined', async () => {
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });

      await api.listConcepts({ limit: 5 }, undefined);
      const options = requestMock.mock.calls[0][1]!;
      expect('signal' in options).toBe(false);
    });

    it('never includes token or credentials in URL', async () => {
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });

      await api.listConcepts({ limit: 100, cursor: VALID_CURSOR_1 });
      const calledPath: string = requestMock.mock.calls[0][0];
      expect(calledPath).not.toContain('token');
      expect(calledPath).not.toContain('bearer');
      expect(calledPath).not.toContain('auth');
    });

    it('makes exactly one request per call (no retries or pagination)', async () => {
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: VALID_CURSOR_1 });

      const res = await api.listConcepts({ limit: 10 });
      expect(res.next_cursor).toBe(VALID_CURSOR_1);
      expect(requestMock).toHaveBeenCalledTimes(1);
    });
  });

  // ---------------------------------------------------------------------------
  // 3. listConcepts Input Validation (ApiTransportError configuration, no network)
  // ---------------------------------------------------------------------------
  describe('listConcepts Input Validation (No Network)', () => {
    it('rejects non-plain object or primitive queries with configuration error', async () => {
      const invalidQueries: unknown[] = [
        null,
        123,
        'limit=10',
        true,
        [],
        [1, 2],
        new Date(),
        Object.create({ limit: 10 }), // Inherited prototype
      ];

      for (const bad of invalidQueries) {
        let caught: unknown = null;
        try {
          await api.listConcepts(bad as GraphConceptQuery);
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        const transportErr = caught as ApiTransportError;
        expect(transportErr.code).toBe('configuration');
        expect(transportErr.message).toBe(ERROR_MESSAGES.configuration);
        expect((transportErr as unknown as { cause?: unknown }).cause).toBeUndefined();
      }
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('accepts null prototype query objects Object.create(null)', async () => {
      const nullProtoQuery = Object.assign(Object.create(null), {
        limit: 15,
        cursor: VALID_CURSOR_1,
      });

      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });
      const res = await api.listConcepts(nullProtoQuery);
      expect(res).toEqual({ items: [], next_cursor: null });
      expect(requestMock).toHaveBeenCalledWith(
        `/api/v1/graph/concepts?limit=15&cursor=${VALID_CURSOR_1}`,
        {
          method: 'GET',
          auth: 'required',
        }
      );
    });

    it('rejects query with extra own properties or symbol keys', async () => {
      const badQueries: unknown[] = [
        { limit: 10, extra: 'bad' },
        { extra: true },
        { [Symbol('sym')]: 10 },
        { limit: 10, [Symbol('cursor')]: VALID_CURSOR_1 },
        { cursor: VALID_CURSOR_1, offset: 0 },
      ];

      for (const bad of badQueries) {
        let caught: unknown = null;
        try {
          await api.listConcepts(bad as GraphConceptQuery);
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        expect((caught as ApiTransportError).code).toBe('configuration');
      }
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('rejects query with accessor properties (getter/setter)', async () => {
      const queryWithGetter = {};
      Object.defineProperty(queryWithGetter, 'limit', {
        get() {
          return 10;
        },
        enumerable: true,
      });

      await expect(api.listConcepts(queryWithGetter as GraphConceptQuery)).rejects.toThrow(
        ApiTransportError
      );

      const queryWithCursorGetter = {};
      Object.defineProperty(queryWithCursorGetter, 'cursor', {
        get() {
          return VALID_CURSOR_1;
        },
        enumerable: true,
      });

      await expect(api.listConcepts(queryWithCursorGetter as GraphConceptQuery)).rejects.toThrow(
        ApiTransportError
      );
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('rejects invalid limit values: non-integer, out of range, or type coerced', async () => {
      const invalidLimits: unknown[] = [
        0, // below 1
        -1, // negative
        -100,
        501, // above 500
        1000,
        1.5, // float
        NaN,
        Infinity,
        -Infinity,
        '50', // string coercion rejected
        '1',
        true, // boolean coercion rejected
        null,
        [],
        {},
      ];

      for (const badLimit of invalidLimits) {
        let caught: unknown = null;
        try {
          await api.listConcepts({ limit: badLimit as number });
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        expect((caught as ApiTransportError).code).toBe('configuration');
      }
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('accepts exact limit boundary values 1 and 500', async () => {
      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });
      await api.listConcepts({ limit: 1 });
      expect(requestMock).toHaveBeenLastCalledWith('/api/v1/graph/concepts?limit=1', {
        method: 'GET',
        auth: 'required',
      });

      requestMock.mockResolvedValueOnce({ items: [], next_cursor: null });
      await api.listConcepts({ limit: 500 });
      expect(requestMock).toHaveBeenLastCalledWith('/api/v1/graph/concepts?limit=500', {
        method: 'GET',
        auth: 'required',
      });
    });

    it('rejects invalid cursor formats: wrong prefix, length != 25, non-base64url characters', async () => {
      const invalidCursors: unknown[] = [
        '',
        'v1.',
        'v1.short',
        'v1.AAAAAAAAAAAAAAAAAAAAAAA', // 26 chars
        'v1.AAAAAAAAAAAAAAAAAAAAA', // 24 chars
        'v2.AAAAAAAAAAAAAAAAAAAAAA', // wrong prefix
        'v1.AAAAAAAAAAAAAAAAAAAAA+', // '+' not base64url
        'v1.AAAAAAAAAAAAAAAAAAAAA/', // '/' not base64url
        'v1.AAAAAAAAAAAAAAAAAAAAA=', // '=' padding not allowed
        'v1.AAAAAAAAAAAAAAAAAAAA A', // space
        12345,
        true,
        null,
        {},
        [],
      ];

      for (const badCursor of invalidCursors) {
        let caught: unknown = null;
        try {
          await api.listConcepts({ cursor: badCursor as string });
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        expect((caught as ApiTransportError).code).toBe('configuration');
      }
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('sanitizes throwing proxy traps in query without leaking diagnostic errors', async () => {
      const throwingProxy = new Proxy(
        { limit: 10 },
        {
          getOwnPropertyDescriptor() {
            throw new Error('SENSITIVE_PROXY_DESCRIPTOR_TRAP');
          },
        }
      );

      let caught: unknown = null;
      try {
        await api.listConcepts(throwingProxy as GraphConceptQuery);
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('configuration');
      expect(String(caught)).not.toContain('SENSITIVE_PROXY_DESCRIPTOR_TRAP');
      expect((transportErr as unknown as { cause?: unknown }).cause).toBeUndefined();
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('sanitizes getPrototypeOf throw in query reflection', async () => {
      const foreign = new ApiTransportError('rate_limited', 429, 15);
      const throwingProxy = new Proxy(
        { limit: 10 },
        {
          getPrototypeOf() {
            throw foreign;
          },
        }
      );

      let caught: unknown = null;
      try {
        await api.listConcepts(throwingProxy as GraphConceptQuery);
      } catch (err) {
        caught = err;
      }
      expect(caught).not.toBe(foreign);
      expect(caught).toBeInstanceOf(ApiTransportError);
      expect((caught as ApiTransportError).code).toBe('configuration');
      expect(requestMock).not.toHaveBeenCalled();
    });
  });

  // ---------------------------------------------------------------------------
  // 4. listConcepts Response Validation & Strict Projections
  // ---------------------------------------------------------------------------
  describe('listConcepts Response Validation & Strict Projections', () => {
    it('accepts valid concept page with items and null next_cursor', async () => {
      const wireData = {
        items: [
          { id: VALID_UUID_1, title: 'Concept One' },
          { id: VALID_UUID_2, title: 'Concept Two' },
        ],
        next_cursor: null,
      };
      requestMock.mockResolvedValueOnce(wireData);

      const res = await api.listConcepts();
      expect(res).toEqual({
        items: [
          { id: VALID_UUID_1, title: 'Concept One' },
          { id: VALID_UUID_2, title: 'Concept Two' },
        ],
        next_cursor: null,
      });
    });

    it('returns brand new projected objects and array, never exposing raw payload references', async () => {
      const rawItem = { id: VALID_UUID_1, title: 'Original Title' };
      const rawItems = [rawItem];
      const rawPage = { items: rawItems, next_cursor: VALID_CURSOR_1 };
      requestMock.mockResolvedValueOnce(rawPage);

      const res = await api.listConcepts();
      expect(res).not.toBe(rawPage);
      expect(res.items).not.toBe(rawItems);
      expect(res.items[0]).not.toBe(rawItem);
      expect(res.items[0]).toEqual({ id: VALID_UUID_1, title: 'Original Title' });
      expect(res.next_cursor).toBe(VALID_CURSOR_1);
    });

    it('preserves untrimmed strings in title without modification', async () => {
      const weirdTitle = '  Leading and trailing spaces \n\t <b>Bold</b> ';
      requestMock.mockResolvedValueOnce({
        items: [{ id: VALID_UUID_1, title: weirdTitle }],
        next_cursor: null,
      });

      const res = await api.listConcepts();
      expect(res.items[0].title).toBe(weirdTitle);
    });

    it('accepts null prototype objects for wire page and items', async () => {
      const nullProtoItem = Object.assign(Object.create(null), {
        id: VALID_UUID_1,
        title: 'Title',
      });
      const nullProtoPage = Object.assign(Object.create(null), {
        items: [nullProtoItem],
        next_cursor: null,
      });
      requestMock.mockResolvedValueOnce(nullProtoPage);

      const res = await api.listConcepts();
      expect(res).toEqual({
        items: [{ id: VALID_UUID_1, title: 'Title' }],
        next_cursor: null,
      });
    });

    it('bounds items array by default limit (100 items passes, 101 items rejected)', async () => {
      // 100 items passes
      const items100 = Array.from({ length: 100 }, (_, i) => ({
        id: `00000000-0000-0000-0000-${String(i).padStart(12, '0')}`,
        title: `Title ${i}`,
      }));
      requestMock.mockResolvedValueOnce({ items: items100, next_cursor: null });

      const res = await api.listConcepts();
      expect(res.items.length).toBe(100);

      // 101 items fails default bound 100
      const items101 = Array.from({ length: 101 }, (_, i) => ({
        id: `00000000-0000-0000-0000-${String(i).padStart(12, '0')}`,
        title: `Title ${i}`,
      }));
      requestMock.mockResolvedValueOnce({ items: items101, next_cursor: null });

      await expect(api.listConcepts()).rejects.toThrow(ApiTransportError);
      try {
        requestMock.mockResolvedValueOnce({ items: items101, next_cursor: null });
        await api.listConcepts();
      } catch (err) {
        expect((err as ApiTransportError).code).toBe('protocol');
      }
    });

    it('bounds items array by requested explicit limit (5 items passes, 6 items rejected)', async () => {
      const items5 = Array.from({ length: 5 }, (_, i) => ({
        id: `00000000-0000-0000-0000-${String(i).padStart(12, '0')}`,
        title: `Title ${i}`,
      }));
      requestMock.mockResolvedValueOnce({ items: items5, next_cursor: null });

      const res = await api.listConcepts({ limit: 5 });
      expect(res.items.length).toBe(5);

      const items6 = Array.from({ length: 6 }, (_, i) => ({
        id: `00000000-0000-0000-0000-${String(i).padStart(12, '0')}`,
        title: `Title ${i}`,
      }));
      requestMock.mockResolvedValueOnce({ items: items6, next_cursor: null });

      let caught: unknown = null;
      try {
        await api.listConcepts({ limit: 5 });
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      expect((caught as ApiTransportError).code).toBe('protocol');
    });

    it('rejects sparse items arrays with holes', async () => {
      // Array created with holes
      const sparseArray = new Array(2);
      sparseArray[0] = { id: VALID_UUID_1, title: 'Item 0' };
      // sparseArray[1] is a hole!

      requestMock.mockResolvedValueOnce({ items: sparseArray, next_cursor: null });
      await expect(api.listConcepts()).rejects.toThrow(ApiTransportError);

      const arrayHole = [{ id: VALID_UUID_1, title: 'Item 0' }, , { id: VALID_UUID_2, title: 'Item 2' }];
      requestMock.mockResolvedValueOnce({ items: arrayHole, next_cursor: null });
      await expect(api.listConcepts()).rejects.toThrow(ApiTransportError);
    });

    it('rejects items array with extra own properties or symbol properties', async () => {
      const customArray = [{ id: VALID_UUID_1, title: 'Item 0' }];
      (customArray as unknown as { extra: string }).extra = 'injected';

      requestMock.mockResolvedValueOnce({ items: customArray, next_cursor: null });
      await expect(api.listConcepts()).rejects.toThrow(ApiTransportError);
    });

    it('reads an items array through own descriptors without invoking property gets', async () => {
      const getProperty = vi.fn(() => {
        throw new Error('Unexpected response property get');
      });
      const items = [{ id: VALID_UUID_1, title: 'Descriptor-only item' }];
      requestMock.mockResolvedValueOnce({
        items: new Proxy(items, { get: getProperty }),
        next_cursor: null,
      });

      await expect(api.listConcepts()).resolves.toEqual({ items, next_cursor: null });
      expect(getProperty).not.toHaveBeenCalled();
    });

    it('rejects items array containing accessor getter elements', async () => {
      const accessorArray: unknown[] = [];
      Object.defineProperty(accessorArray, 0, {
        get() {
          return { id: VALID_UUID_1, title: 'Getter Item' };
        },
        enumerable: true,
        configurable: true,
      });

      requestMock.mockResolvedValueOnce({ items: accessorArray, next_cursor: null });
      await expect(api.listConcepts()).rejects.toThrow(ApiTransportError);
    });

    it('rejects item summaries with missing or extra keys', async () => {
      const badItems = [
        { id: VALID_UUID_1 }, // missing title
        { title: 'Only Title' }, // missing id
        { id: VALID_UUID_1, title: 'Title', description: 'Extra field' }, // extra description
        { id: VALID_UUID_1, title: 'Title', extra: true }, // extra field
        {},
        null,
        'string-item',
      ];

      for (const badItem of badItems) {
        requestMock.mockResolvedValueOnce({ items: [badItem], next_cursor: null });
        let caught: unknown = null;
        try {
          await api.listConcepts();
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        expect((caught as ApiTransportError).code).toBe('protocol');
      }
    });

    it('rejects item summary with non-canonical or non-UUID id', async () => {
      const badUuids = [
        '123E4567-E89B-12D3-A456-426614174000', // Uppercase hex rejected
        '123e4567-e89b-12d3-a456-42661417400', // Too short (35 chars)
        '123e4567-e89b-12d3-a456-4266141740000', // Too long (37 chars)
        'not-a-uuid-at-all-string-value-here',
        12345,
      ];

      for (const badId of badUuids) {
        requestMock.mockResolvedValueOnce({
          items: [{ id: badId, title: 'Valid Title' }],
          next_cursor: null,
        });
        await expect(api.listConcepts()).rejects.toThrow(ApiTransportError);
      }
    });

    it('rejects item summary with non-string title', async () => {
      const badTitles = [123, null, undefined, true, {}, []];

      for (const badTitle of badTitles) {
        requestMock.mockResolvedValueOnce({
          items: [{ id: VALID_UUID_1, title: badTitle }],
          next_cursor: null,
        });
        await expect(api.listConcepts()).rejects.toThrow(ApiTransportError);
      }
    });

    it('rejects page response with missing, extra, or invalid keys', async () => {
      const badPages = [
        { items: [] }, // missing next_cursor
        { next_cursor: null }, // missing items
        { items: [], next_cursor: null, total: 0 }, // extra total
        { items: [], next_cursor: null, extra: 'canary' },
        null,
        [],
        'not-an-object',
      ];

      for (const badPage of badPages) {
        requestMock.mockResolvedValueOnce(badPage);
        let caught: unknown = null;
        try {
          await api.listConcepts();
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        expect((caught as ApiTransportError).code).toBe('protocol');
      }
    });

    it('rejects page response with invalid next_cursor (not null and not valid opaque cursor)', async () => {
      const badCursors = [
        undefined, // undefined is not null
        123,
        true,
        '',
        'v1.short',
        'v2.AAAAAAAAAAAAAAAAAAAAAA',
        'v1.AAAAAAAAAAAAAAAAAAAAA+',
      ];

      for (const badCursor of badCursors) {
        requestMock.mockResolvedValueOnce({ items: [], next_cursor: badCursor });
        await expect(api.listConcepts()).rejects.toThrow(ApiTransportError);
      }
    });

    it('sanitizes throwing proxy in page or item response to safe protocol error', async () => {
      const sensitiveProxy = new Proxy(
        { items: [], next_cursor: null },
        {
          getOwnPropertyDescriptor() {
            throw new Error('SENSITIVE_RESPONSE_DESCRIPTOR_LEAK');
          },
        }
      );

      requestMock.mockResolvedValueOnce(sensitiveProxy);
      let caught: unknown = null;
      try {
        await api.listConcepts();
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('protocol');
      expect(String(caught)).not.toContain('SENSITIVE_RESPONSE_DESCRIPTOR_LEAK');
    });
  });

  // ---------------------------------------------------------------------------
  // 5. getConcept Request Options, Paths, and Concept ID Validation
  // ---------------------------------------------------------------------------
  describe('getConcept Request Options, Canonical Paths, and Concept ID Validation', () => {
    it('requests canonical path GET /api/v1/graph/concepts/{concept_id} with auth:required and no body', async () => {
      requestMock.mockResolvedValueOnce({
        id: VALID_UUID_1,
        title: 'Quantum Mechanics',
        description: 'An introductory guide.',
      });

      const res: GraphConceptDetail = await api.getConcept(VALID_UUID_1);
      expect(res).toEqual({
        id: VALID_UUID_1,
        title: 'Quantum Mechanics',
        description: 'An introductory guide.',
      });
      expect(requestMock).toHaveBeenCalledTimes(1);
      expect(requestMock).toHaveBeenCalledWith(`/api/v1/graph/concepts/${VALID_UUID_1}`, {
        method: 'GET',
        auth: 'required',
      });
      const options = requestMock.mock.calls[0][1]!;
      expect('body' in options).toBe(false);
      expect('signal' in options).toBe(false);
    });

    it('accepts UUIDs of any bits/version (v1, v4, nil, max)', async () => {
      const uuids = [VALID_UUID_1, VALID_UUID_2, VALID_UUID_V1, VALID_UUID_NIL, VALID_UUID_MAX];

      for (const uuid of uuids) {
        requestMock.mockResolvedValueOnce({
          id: uuid,
          title: 'Title',
          description: 'Desc',
        });
        const res = await api.getConcept(uuid);
        expect(res.id).toBe(uuid);
        expect(requestMock).toHaveBeenLastCalledWith(`/api/v1/graph/concepts/${uuid}`, {
          method: 'GET',
          auth: 'required',
        });
      }
    });

    it('forwards AbortSignal identity to options when supplied', async () => {
      const controller = new AbortController();
      requestMock.mockResolvedValueOnce({
        id: VALID_UUID_1,
        title: 'Title',
        description: 'Desc',
      });

      await api.getConcept(VALID_UUID_1, controller.signal);
      const options = requestMock.mock.calls[0][1]!;
      expect(options.signal).toBe(controller.signal);
    });

    it('omits signal from options when signal is undefined', async () => {
      requestMock.mockResolvedValueOnce({
        id: VALID_UUID_1,
        title: 'Title',
        description: 'Desc',
      });

      await api.getConcept(VALID_UUID_1, undefined);
      const options = requestMock.mock.calls[0][1]!;
      expect('signal' in options).toBe(false);
    });

    it('rejects invalid conceptId before calling transport (no network)', async () => {
      const invalidIds: unknown[] = [
        null,
        undefined,
        12345,
        true,
        [],
        {},
        '',
        '123E4567-E89B-12D3-A456-426614174000', // uppercase hex rejected
        '123e4567-e89b-12d3-a456-42661417400', // 35 chars
        '123e4567-e89b-12d3-a456-4266141740000', // 37 chars
        '../other/path', // path traversal
        '/api/v1/graph/concepts',
        '123e4567-e89b-12d3-a456-42661417400g', // 'g' is not hex
        ' 123e4567-e89b-12d3-a456-426614174000 ', // leading/trailing space
      ];

      for (const badId of invalidIds) {
        let caught: unknown = null;
        try {
          await api.getConcept(badId as string);
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        const transportErr = caught as ApiTransportError;
        expect(transportErr.code).toBe('configuration');
        expect(transportErr.message).toBe(ERROR_MESSAGES.configuration);
        expect((transportErr as unknown as { cause?: unknown }).cause).toBeUndefined();
      }
      expect(requestMock).not.toHaveBeenCalled();
    });

    it('sanitizes throwing getter or proxy for conceptId to configuration error without network', async () => {
      const throwingProxy = new Proxy(new String(VALID_UUID_1), {
        get() {
          throw new Error('SENSITIVE_ID_TRAP_LEAK');
        },
      });

      let caught: unknown = null;
      try {
        await api.getConcept(throwingProxy as unknown as string);
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      expect((caught as ApiTransportError).code).toBe('configuration');
      expect(String(caught)).not.toContain('SENSITIVE_ID_TRAP_LEAK');
      expect(requestMock).not.toHaveBeenCalled();
    });
  });

  // ---------------------------------------------------------------------------
  // 6. getConcept Response Validation & Strict Projections
  // ---------------------------------------------------------------------------
  describe('getConcept Response Validation & Strict Projections', () => {
    it('accepts valid detail payload and returns fresh explicit data projection', async () => {
      const rawPayload = {
        id: VALID_UUID_1,
        title: 'Title',
        description: 'Description',
      };
      requestMock.mockResolvedValueOnce(rawPayload);

      const res = await api.getConcept(VALID_UUID_1);
      expect(res).not.toBe(rawPayload);
      expect(res).toEqual({
        id: VALID_UUID_1,
        title: 'Title',
        description: 'Description',
      });
    });

    it('preserves untrimmed strings in title and description without modification', async () => {
      const rawPayload = {
        id: VALID_UUID_1,
        title: '  Padded Title  \t',
        description: '  \n Multi-line \n description with <html> ',
      };
      requestMock.mockResolvedValueOnce(rawPayload);

      const res = await api.getConcept(VALID_UUID_1);
      expect(res.title).toBe('  Padded Title  \t');
      expect(res.description).toBe('  \n Multi-line \n description with <html> ');
    });

    it('rejects detail response when response id does not match requested id', async () => {
      const rawPayload = {
        id: VALID_UUID_2, // Mismatched ID!
        title: 'Title',
        description: 'Description',
      };
      requestMock.mockResolvedValueOnce(rawPayload);

      let caught: unknown = null;
      try {
        await api.getConcept(VALID_UUID_1);
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      expect((caught as ApiTransportError).code).toBe('protocol');
    });

    it('rejects detail response with missing or extra keys', async () => {
      const badDetails = [
        { id: VALID_UUID_1, title: 'Title' }, // missing description
        { id: VALID_UUID_1, description: 'Desc' }, // missing title
        { title: 'Title', description: 'Desc' }, // missing id
        { id: VALID_UUID_1, title: 'Title', description: 'Desc', extra: 'bad' }, // extra key
        { id: VALID_UUID_1, title: 'Title', description: 'Desc', created_at: '2026-01-01' },
        {},
        null,
        [],
        'detail-string',
      ];

      for (const bad of badDetails) {
        requestMock.mockResolvedValueOnce(bad);
        let caught: unknown = null;
        try {
          await api.getConcept(VALID_UUID_1);
        } catch (err) {
          caught = err;
        }
        expect(caught).toBeInstanceOf(ApiTransportError);
        expect((caught as ApiTransportError).code).toBe('protocol');
      }
    });

    it('rejects detail response with non-string title or non-string description', async () => {
      const badFields = [
        { id: VALID_UUID_1, title: 123, description: 'Desc' },
        { id: VALID_UUID_1, title: 'Title', description: null },
        { id: VALID_UUID_1, title: null, description: 'Desc' },
        { id: VALID_UUID_1, title: 'Title', description: 456 },
        { id: VALID_UUID_1, title: {}, description: 'Desc' },
        { id: VALID_UUID_1, title: 'Title', description: [] },
      ];

      for (const bad of badFields) {
        requestMock.mockResolvedValueOnce(bad);
        await expect(api.getConcept(VALID_UUID_1)).rejects.toThrow(ApiTransportError);
      }
    });

    it('rejects detail response with accessor properties', async () => {
      const accessorDetail = {
        id: VALID_UUID_1,
        description: 'Desc',
      };
      Object.defineProperty(accessorDetail, 'title', {
        get() {
          return 'Getter Title';
        },
        enumerable: true,
      });

      requestMock.mockResolvedValueOnce(accessorDetail);
      await expect(api.getConcept(VALID_UUID_1)).rejects.toThrow(ApiTransportError);
    });

    it('accepts null prototype objects for wire detail payload', async () => {
      const nullProtoDetail = Object.assign(Object.create(null), {
        id: VALID_UUID_1,
        title: 'Title',
        description: 'Description',
      });
      requestMock.mockResolvedValueOnce(nullProtoDetail);

      const res: GraphConceptDetail = await api.getConcept(VALID_UUID_1);
      expect(res).toEqual({
        id: VALID_UUID_1,
        title: 'Title',
        description: 'Description',
      });
    });

    it('sanitizes throwing proxy in detail response to safe protocol error', async () => {
      const sensitiveProxy = new Proxy(
        { id: VALID_UUID_1, title: 'Title', description: 'Desc' },
        {
          getOwnPropertyDescriptor() {
            throw new Error('SENSITIVE_DETAIL_LEAK');
          },
        }
      );

      requestMock.mockResolvedValueOnce(sensitiveProxy);
      let caught: unknown = null;
      try {
        await api.getConcept(VALID_UUID_1);
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ApiTransportError);
      expect((caught as ApiTransportError).code).toBe('protocol');
      expect(String(caught)).not.toContain('SENSITIVE_DETAIL_LEAK');
    });
  });

  // ---------------------------------------------------------------------------
  // 7. Transport Error Identity Propagation
  // ---------------------------------------------------------------------------
  describe('Transport Error Identity Propagation', () => {
    it('propagates ApiTransportError unauthorized error identity unchanged', async () => {
      const unauthorizedError = new ApiTransportError('unauthorized', 401);
      requestMock.mockRejectedValueOnce(unauthorizedError);

      await expect(api.listConcepts()).rejects.toBe(unauthorizedError);

      requestMock.mockRejectedValueOnce(unauthorizedError);
      await expect(api.getConcept(VALID_UUID_1)).rejects.toBe(unauthorizedError);
    });

    it('propagates ApiTransportError rate_limited error identity and retry metadata unchanged', async () => {
      const rateLimitedError = new ApiTransportError('rate_limited', 429, 60);
      requestMock.mockRejectedValueOnce(rateLimitedError);

      let caught: unknown = null;
      try {
        await api.listConcepts();
      } catch (err) {
        caught = err;
      }
      expect(caught).toBe(rateLimitedError);
      const transportErr = caught as ApiTransportError;
      expect(transportErr.code).toBe('rate_limited');
      expect(transportErr.status).toBe(429);
      expect(transportErr.retryAfterSeconds).toBe(60);
    });

    it('propagates generic foreign errors unchanged without wrapping or consuming message', async () => {
      const foreignError = new Error('Custom transport connection dropped');
      requestMock.mockRejectedValueOnce(foreignError);

      await expect(api.listConcepts()).rejects.toBe(foreignError);

      requestMock.mockRejectedValueOnce(foreignError);
      await expect(api.getConcept(VALID_UUID_1)).rejects.toBe(foreignError);
    });
  });
});
