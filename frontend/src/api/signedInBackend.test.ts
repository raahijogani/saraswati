import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { createSignedInBackend } from './signedInBackend';
import { ApiTransportError } from './transport';
import type { AuthSession } from './auth';

describe('createSignedInBackend', () => {
  const FIXED_NOW_MS = 1_700_000_000_000;
  const EXPIRES_AT_MS = FIXED_NOW_MS + 3_600_000;
  const VALID_EXPIRES_AT = new Date(EXPIRES_AT_MS).toISOString();
  const VALID_ORIGIN_A = 'http://127.0.0.1:8000';
  const VALID_ORIGIN_B = 'http://127.0.0.1:9000';
  const VALID_TOKEN_A = 'valid_test_access_token_with_length_greater_than_43_chars_A';
  const VALID_TOKEN_B = 'valid_test_access_token_with_length_greater_than_43_chars_B';
  const VALID_UUID = '123e4567-e89b-12d3-a456-426614174000';
  const VALID_USERNAME = 'valid_user-1';
  const VALID_LESSON_PLAN_PAGE = {
    items: [{ id: VALID_UUID, title: 'Plan 1', target_concept_id: VALID_UUID }],
    next_cursor: null,
  };
  const PLAN_ID = '123e4567-e89b-12d3-a456-426614174001';
  const SUBGRAPH_PATH = `/api/v1/lesson-plans/${PLAN_ID}/subgraph?max_nodes=50&max_edges=100`;
  const SUBGRAPH_QUERY = { max_nodes: 50, max_edges: 100 };
  const VALID_LESSON_PLAN_SUBGRAPH = {
    plan: { id: PLAN_ID, title: 'Plan 1', target_concept_id: VALID_UUID },
    nodes: [{ id: VALID_UUID, title: 'Concept 1' }],
    edges: [],
    truncated: false,
  };
  const VALID_DOCUMENT_METADATA = {
    id: VALID_UUID,
    display_name: 'notes.txt',
    media_type: 'text/plain',
    byte_size: 4,
    sha256_digest: 'a'.repeat(64),
    created_at: '2026-11-26T16:00:00Z',
    updated_at: '2026-11-26T16:00:00Z',
  };

  let nowSpy: ReturnType<typeof vi.spyOn>;

  beforeEach(() => { nowSpy = vi.spyOn(Date, 'now').mockReturnValue(FIXED_NOW_MS); });
  afterEach(() => { vi.restoreAllMocks(); });

  const expectUnauthorized = (promise: Promise<unknown>) =>
    expect(promise).rejects.toSatisfy((err) => err instanceof ApiTransportError && err.code === 'unauthorized');

  const createValidSession = (overrides?: Partial<AuthSession>): AuthSession => ({
    access_token: VALID_TOKEN_A,
    token_type: 'bearer',
    expires_at: VALID_EXPIRES_AT,
    user: { user_id: VALID_UUID, username: VALID_USERNAME },
    ...overrides,
  });

  function createMockFetch(origin: string = VALID_ORIGIN_A) {
    const dim = Object.fromEntries(
      ['conceptual_intuition', 'formal_derivation', 'problem_solving', 'recognition', 'retention'].map((k) => [k, { state: 'unknown', description: null }]),
    );
    return vi.fn<typeof globalThis.fetch>(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url === `${origin}/api/v1/graph/concepts` && method === 'GET')
        return Response.json({ items: [{ id: VALID_UUID, title: 'Concept 1' }], next_cursor: null });
      if (url === `${origin}/api/v1/graph/concepts/${VALID_UUID}` && method === 'GET')
        return Response.json({ id: VALID_UUID, title: 'Concept 1', description: 'Desc 1' });
      if (url === `${origin}/api/v1/graph/concepts/${VALID_UUID}/neighborhood` && method === 'GET')
        return Response.json({ nodes: [{ id: VALID_UUID, title: 'Concept 1' }], edges: [], truncated: false });
      if (url === `${origin}/api/v1/graph/concepts/${VALID_UUID}/learner` && method === 'GET')
        return Response.json({ concept_id: VALID_UUID, dimensions: dim });
      if ((url === `${origin}/api/v1/lesson-plans` || url === `${origin}/api/v1/lesson-plans?limit=50`) && method === 'GET')
        return Response.json(VALID_LESSON_PLAN_PAGE);
      if (url === `${origin}/api/v1/planning-jobs` && method === 'POST')
        return Response.json({ status: 'queued' }, { status: 201 });
      if (url === `${origin}${SUBGRAPH_PATH}` && method === 'GET')
        return Response.json(VALID_LESSON_PLAN_SUBGRAPH);
      if (url === `${origin}/api/v1/documents?display_name=notes.txt` && method === 'POST')
        return Response.json(VALID_DOCUMENT_METADATA, { status: 201 });
      if (url === `${origin}/api/v1/auth/me` && method === 'GET')
        return Response.json({ user_id: VALID_UUID, username: VALID_USERNAME });
      if (url === `${origin}/api/v1/auth/logout` && method === 'POST') return new Response(null, { status: 204 });
      return Response.json({ error: 'not found' }, { status: 404 });
    });
  }

  it('freezes metadata, normalizes origin, and clears access without network calls', () => {
    const mockFetch = createMockFetch();
    const backend = createSignedInBackend('http://127.0.0.1:8000/', createValidSession(), { fetch: mockFetch });
    expect(Object.isFrozen(backend) && Object.isFrozen(backend.principal) && Object.isFrozen(backend.auth)).toBe(true);
    expect(backend.origin).toBe(VALID_ORIGIN_A);
    expect(backend.expiresAtMs).toBe(EXPIRES_AT_MS);
    expect(backend.principal).toEqual({ user_id: VALID_UUID, username: VALID_USERNAME });
    expect(Object.keys(backend.auth).sort()).toEqual(['logout', 'me']);

    backend.clearAccess();
    backend.clearAccess();
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('rejects invalid or non-finite date with configuration error', () => {
    const session = createValidSession({ expires_at: 'not-a-date' });
    expect(() => createSignedInBackend(VALID_ORIGIN_A, session)).toThrow(
      expect.objectContaining({ code: 'configuration' }),
    );
  });

  it('protects handle snapshot against source session mutation', async () => {
    const mockFetch = createMockFetch();
    const session = createValidSession();
    const backend = createSignedInBackend(VALID_ORIGIN_A, session, { fetch: mockFetch });

    session.access_token = 'mutated-token-value-with-length-greater-than-43-chars';
    session.expires_at = '2099-01-01T00:00:00.000Z';
    session.user.username = 'mutated-user';

    expect(backend.principal.username).toBe(VALID_USERNAME);
    expect(backend.expiresAtMs).toBe(EXPIRES_AT_MS);
    await backend.auth.me();
    const call = mockFetch.mock.calls[0];
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(new Headers(call[1]?.headers).get('authorization')).toBe(`Bearer ${VALID_TOKEN_A}`);
  });

  it('traces protected methods with exact URL, method, Authorization, and request body', async () => {
    const mockFetch = createMockFetch();
    const backend = createSignedInBackend(VALID_ORIGIN_A, createValidSession(), { fetch: mockFetch });
    const signal = new AbortController().signal;

    const calls: [() => Promise<unknown>, string, string, unknown?][] = [
      [() => backend.conceptApi.listConcepts(), 'GET', `${VALID_ORIGIN_A}/api/v1/graph/concepts`],
      [() => backend.conceptApi.getConcept(VALID_UUID), 'GET', `${VALID_ORIGIN_A}/api/v1/graph/concepts/${VALID_UUID}`],
      [() => backend.neighborhoodApi.getNeighborhood(VALID_UUID), 'GET', `${VALID_ORIGIN_A}/api/v1/graph/concepts/${VALID_UUID}/neighborhood`],
      [() => backend.learnerApi.getQualitative(VALID_UUID), 'GET', `${VALID_ORIGIN_A}/api/v1/graph/concepts/${VALID_UUID}/learner`],
      [() => backend.lessonPlanApi.listLessonPlans({ limit: 50 }, signal), 'GET', `${VALID_ORIGIN_A}/api/v1/lesson-plans?limit=50`, VALID_LESSON_PLAN_PAGE],
      [() => backend.lessonPlanSubgraphApi.getSubgraph(PLAN_ID, SUBGRAPH_QUERY, signal), 'GET', `${VALID_ORIGIN_A}${SUBGRAPH_PATH}`, VALID_LESSON_PLAN_SUBGRAPH],
      [() => backend.planningJobApi!.createPlanningJob({ topic: 'Calculus' }, signal), 'POST', `${VALID_ORIGIN_A}/api/v1/planning-jobs`, { status: 'queued' }],
      [() => backend.documentApi!.uploadDocument({ displayName: 'notes.txt', mediaType: 'text/plain', bytes: new Uint8Array([1, 2, 3, 4]) }, signal), 'POST', `${VALID_ORIGIN_A}/api/v1/documents?display_name=notes.txt`, VALID_DOCUMENT_METADATA],
      // Server logout does not clear the local token. The lifecycle caller does that separately.
      [() => backend.auth.logout(), 'POST', `${VALID_ORIGIN_A}/api/v1/auth/logout`],
      [() => backend.auth.me(), 'GET', `${VALID_ORIGIN_A}/api/v1/auth/me`],
    ];

    for (let i = 0; i < calls.length; i++) {
      const [execute, expectedMethod, expectedUrl, expectedResult] = calls[i];
      const result = await execute();
      if (expectedResult !== undefined) {
        expect(result).toEqual(expectedResult);
      }
      const call = mockFetch.mock.calls[i];
      expect(mockFetch).toHaveBeenCalledTimes(i + 1);
      const [url, init] = call;
      expect(url).toBe(expectedUrl);
      expect(init?.method).toBe(expectedMethod);
      expect(new Headers(init?.headers).get('authorization')).toBe(`Bearer ${VALID_TOKEN_A}`);
      if (expectedMethod === 'POST' && expectedUrl.endsWith('/planning-jobs')) {
        expect(JSON.parse(String(init?.body))).toEqual({ topic: 'Calculus' });
      } else if (expectedMethod === 'POST' && expectedUrl.includes('/documents?')) {
        expect(new Headers(init?.headers).get('content-type')).toBe('text/plain');
        expect(Array.from(init?.body as Uint8Array)).toEqual([1, 2, 3, 4]);
      } else {
        expect(init?.body).toBeUndefined();
      }
    }
  });

  it('isolates tokens and clearAccess across distinct origins', async () => {
    const mockFetchA = createMockFetch(VALID_ORIGIN_A);
    const mockFetchB = createMockFetch(VALID_ORIGIN_B);
    const handleA = createSignedInBackend(VALID_ORIGIN_A, createValidSession({ access_token: VALID_TOKEN_A }), { fetch: mockFetchA });
    const handleB = createSignedInBackend(VALID_ORIGIN_B, createValidSession({ access_token: VALID_TOKEN_B }), { fetch: mockFetchB });

    await handleA.auth.me();
    await handleB.auth.me();

    const callA = mockFetchA.mock.calls[0];
    const callB = mockFetchB.mock.calls[0];
    expect(callA && new Headers(callA[1]?.headers).get('authorization')).toBe(`Bearer ${VALID_TOKEN_A}`);
    expect(callB && new Headers(callB[1]?.headers).get('authorization')).toBe(`Bearer ${VALID_TOKEN_B}`);

    handleA.clearAccess();
    await expectUnauthorized(handleA.auth.me());
    await expectUnauthorized(handleA.lessonPlanApi.listLessonPlans());
    await expectUnauthorized(handleA.planningJobApi!.createPlanningJob({ topic: 'Calculus' }));
    await expectUnauthorized(handleA.lessonPlanSubgraphApi.getSubgraph(PLAN_ID));
    expect(mockFetchA).toHaveBeenCalledTimes(1);
    await handleB.auth.me();
    await handleB.lessonPlanApi.listLessonPlans();
    await handleB.planningJobApi!.createPlanningJob({ topic: 'Calculus' });
    await handleB.lessonPlanSubgraphApi.getSubgraph(PLAN_ID, SUBGRAPH_QUERY);
    expect(mockFetchB).toHaveBeenCalledTimes(5);
    const [jobUrl, jobInit] = mockFetchB.mock.calls[3];
    expect(jobUrl).toBe(`${VALID_ORIGIN_B}/api/v1/planning-jobs`);
    expect(new Headers(jobInit?.headers).get('authorization')).toBe(`Bearer ${VALID_TOKEN_B}`);
    const [subgraphUrl, subgraphInit] = mockFetchB.mock.calls[4];
    expect(subgraphUrl).toBe(`${VALID_ORIGIN_B}${SUBGRAPH_PATH}`);
    expect(new Headers(subgraphInit?.headers).get('authorization')).toBe(`Bearer ${VALID_TOKEN_B}`);
  });

  it('operates at expiry minus one, latches at expiry equality, and prevents clock rollback resurrection', async () => {
    const mockFetch = createMockFetch();
    const backend = createSignedInBackend(VALID_ORIGIN_A, createValidSession(), { fetch: mockFetch });

    nowSpy.mockReturnValue(EXPIRES_AT_MS - 1);
    await backend.auth.me();
    expect(mockFetch).toHaveBeenCalledTimes(1);

    nowSpy.mockReturnValue(EXPIRES_AT_MS);
    await expectUnauthorized(backend.lessonPlanSubgraphApi.getSubgraph(PLAN_ID));
    await expectUnauthorized(backend.auth.me());
    await expectUnauthorized(backend.lessonPlanApi.listLessonPlans());
    expect(mockFetch).toHaveBeenCalledTimes(1);

    nowSpy.mockReturnValue(EXPIRES_AT_MS - 10_000);
    await expectUnauthorized(backend.auth.me());
    await expectUnauthorized(backend.lessonPlanApi.listLessonPlans());
    await expectUnauthorized(backend.lessonPlanSubgraphApi.getSubgraph(PLAN_ID));
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it('permanently clears token at construction when already expired even if clock rolls back before first request', async () => {
    const mockFetch = createMockFetch();
    nowSpy.mockReturnValue(EXPIRES_AT_MS);
    const backend = createSignedInBackend(VALID_ORIGIN_A, createValidSession(), { fetch: mockFetch });
    nowSpy.mockReturnValue(EXPIRES_AT_MS - 10_000);
    await expectUnauthorized(backend.lessonPlanSubgraphApi.getSubgraph(PLAN_ID));
    await expectUnauthorized(backend.conceptApi.listConcepts());
    await expectUnauthorized(backend.lessonPlanApi.listLessonPlans());
    await expectUnauthorized(backend.planningJobApi!.createPlanningJob({ topic: 'Calculus' }));
    expect(mockFetch).not.toHaveBeenCalled();
  });
});
