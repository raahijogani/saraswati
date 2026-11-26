import { describe, expect, it, vi } from 'vitest';
import { ApiTransportError, type ApiRequestOptions } from './transport';
import { mapNativeBackendRequest } from './nativeRequestMap';

const VALID_ID = 'a0000000-0000-4000-8000-000000000001';
const VALID_PLAN_ID = 'b0000000-0000-4000-8000-000000000002';
const VALID_CURSOR = 'v1.ABCDEFGHIJKLMNOPQRSTUA';

function expectConfigError(fn: () => unknown): void {
  try {
    fn();
    expect.unreachable('expected throw');
  } catch (err) {
    expect(err).toBeInstanceOf(ApiTransportError);
    expect((err as ApiTransportError).code).toBe('configuration');
    expect((err as ApiTransportError).status).toBeNull();
    expect((err as ApiTransportError).retryAfterSeconds).toBeNull();
    expect((err as Error).message).toBe('Configuration error');
    expect(err).not.toHaveProperty('cause');
  }
}

describe('mapNativeBackendRequest', () => {
  it('maps revoked options to a fixed configuration error', () => {
    const options = Proxy.revocable({}, {});
    options.revoke();
    expectConfigError(() => mapNativeBackendRequest('/health', options.proxy));
  });

  it('maps revoked login credentials to a fixed configuration error', () => {
    const body = Proxy.revocable({ username: 'fake', password: 'fake-password' }, {});
    body.revoke();
    expectConfigError(() => mapNativeBackendRequest('/api/v1/auth/login', {
      method: 'POST', auth: 'none', body: body.proxy,
    }));
  });
  it('snapshots credential descriptors without reading inherited fields or invoking getters', () => {
    const get = vi.fn(() => { throw new Error('unexpected property access'); });
    const ownKeys = vi.fn(Reflect.ownKeys);
    const getOwnPropertyDescriptor = vi.fn(Reflect.getOwnPropertyDescriptor);
    const body = new Proxy({ username: 'fake', password: 'fake-password' }, {
      get, ownKeys, getOwnPropertyDescriptor,
    });
    const options = { method: 'POST', auth: 'none', body } as const;
    expect(mapNativeBackendRequest('/api/v1/auth/login', options)).toEqual({
      operation: { kind: 'login' }, auth: 'login', username: 'fake', password: 'fake-password',
    });
    expect(get).not.toHaveBeenCalled();
    expect(ownKeys).toHaveBeenCalledTimes(1);
    expect(getOwnPropertyDescriptor.mock.calls.map(([, key]) => key)).toEqual(['username', 'password']);
    expectConfigError(() => mapNativeBackendRequest('/api/v1/auth/login', {
      ...options, body: Object.assign(Object.create({ username: 'inherited' }), { password: 'fake-password' }),
    }));
  });

  it('maps all twelve supported operations with canonical paths and options', () => {
    // 1. Health (GET default, explicit auth 'none')
    expect(mapNativeBackendRequest('/health', { auth: 'none' })).toEqual({
      operation: { kind: 'health' },
      auth: 'none',
    });

    // 2. Login (POST, explicit auth 'none', body required)
    expect(mapNativeBackendRequest('/api/v1/auth/login', {
      method: 'POST',
      auth: 'none',
      body: { username: 'alice', password: 'secretpassword' },
    })).toEqual({
      operation: { kind: 'login' },
      auth: 'login',
      username: 'alice',
      password: 'secretpassword',
    });

    // 3. Me (GET default, required auth default)
    expect(mapNativeBackendRequest('/api/v1/auth/me')).toEqual({ operation: { kind: 'me' }, auth: 'required' });

    // 4. Logout (POST, required auth default)
    expect(mapNativeBackendRequest('/api/v1/auth/logout', { method: 'POST' })).toEqual({ operation: { kind: 'logout' }, auth: 'required' });

    // 5. Concept Catalog
    expect(mapNativeBackendRequest('/api/v1/graph/concepts')).toEqual({ operation: { kind: 'concept_catalog' }, auth: 'required' });

    // 6. Concept Detail
    expect(mapNativeBackendRequest(`/api/v1/graph/concepts/${VALID_ID}`)).toEqual({ operation: { kind: 'concept_detail', id: VALID_ID }, auth: 'required' });

    // 7. Concept Neighborhood
    expect(mapNativeBackendRequest(`/api/v1/graph/concepts/${VALID_ID}/neighborhood`)).toEqual({ operation: { kind: 'concept_neighborhood', id: VALID_ID }, auth: 'required' });

    // 8. Learner Dimensions
    expect(mapNativeBackendRequest(`/api/v1/graph/concepts/${VALID_ID}/learner`)).toEqual({ operation: { kind: 'learner_dimensions', id: VALID_ID }, auth: 'required' });

    // 9. Lesson Plan Catalog
    expect(mapNativeBackendRequest('/api/v1/lesson-plans')).toEqual({ operation: { kind: 'lesson_plan_catalog' }, auth: 'required' });

    // 10. Lesson Plan Subgraph
    expect(mapNativeBackendRequest(`/api/v1/lesson-plans/${VALID_PLAN_ID}/subgraph`)).toEqual({ operation: { kind: 'lesson_plan_subgraph', id: VALID_PLAN_ID }, auth: 'required' });

    // 11-12. Document metadata and content
    expect(mapNativeBackendRequest(`/api/v1/documents/${VALID_ID}`)).toEqual({
      operation: { kind: 'document_metadata', id: VALID_ID },
      auth: 'required',
    });
    expect(mapNativeBackendRequest(`/api/v1/documents/${VALID_ID}/content`)).toEqual({
      operation: { kind: 'document_content', id: VALID_ID },
      auth: 'required',
    });
  });

  it('requires canonical document routes, GET, and bearer authentication', () => {
    for (const [path, options] of [
      [`/api/v1/documents/${VALID_ID}`, { method: 'POST' }],
      [`/api/v1/documents/${VALID_ID}`, { auth: 'none' }],
      [`/api/v1/documents/${VALID_ID}`, { body: {} }],
      [`/api/v1/documents/${VALID_ID}?unexpected=1`, undefined],
      [`/api/v1/documents/${VALID_ID}/content?unexpected=1`, undefined],
      [`/api/v1/documents/${VALID_ID.toUpperCase()}`, undefined],
      [`/api/v1/documents/${VALID_ID.toUpperCase()}/content`, undefined],
      [`/api/v1/documents/${VALID_ID}/content/extra`, undefined],
      [`/api/v1/documents/${VALID_ID}/`, undefined],
      ['/api/v1/documents/not-a-uuid', undefined],
    ] as const) {
      expectConfigError(() => mapNativeBackendRequest(path, options));
    }
  });

  it('handles query parameters, omissions, strictly enforces wire order, and bounds limits', () => {
    // Both query params present in catalog
    expect(
      mapNativeBackendRequest(`/api/v1/graph/concepts?limit=50&cursor=${VALID_CURSOR}`).operation
    ).toEqual({ kind: 'concept_catalog', limit: 50, cursor: VALID_CURSOR });

    // Omissions leave keys absent (not defaulted)
    const planLimitOnly = mapNativeBackendRequest('/api/v1/graph/concepts?limit=1');
    expect(planLimitOnly.operation).toEqual({ kind: 'concept_catalog', limit: 1 });
    expect('cursor' in planLimitOnly.operation).toBe(false);

    const planCursorOnly = mapNativeBackendRequest(`/api/v1/lesson-plans?cursor=${VALID_CURSOR}`);
    expect(planCursorOnly.operation).toEqual({ kind: 'lesson_plan_catalog', cursor: VALID_CURSOR });
    expect('limit' in planCursorOnly.operation).toBe(false);

    // Subgraph query params in order
    expect(
      mapNativeBackendRequest(
        `/api/v1/lesson-plans/${VALID_PLAN_ID}/subgraph?max_nodes=10&max_edges=20`
      ).operation
    ).toEqual({ kind: 'lesson_plan_subgraph', id: VALID_PLAN_ID, max_nodes: 10, max_edges: 20 });

    // Wire order, duplicate, extraneous, out-of-bounds, nondecimal/signed integer violations
    for (const p of [
      `/api/v1/graph/concepts?cursor=${VALID_CURSOR}&limit=50`,
      `/api/v1/lesson-plans/${VALID_PLAN_ID}/subgraph?max_edges=20&max_nodes=10`,
      '/api/v1/graph/concepts?limit=10&limit=20',
      '/api/v1/graph/concepts?limit=10&extra=1',
      '/api/v1/graph/concepts?limit=0',
      '/api/v1/graph/concepts?limit=501',
      `/api/v1/lesson-plans/${VALID_PLAN_ID}/subgraph?max_nodes=501`,
      `/api/v1/lesson-plans/${VALID_PLAN_ID}/subgraph?max_edges=2001`,
      '/api/v1/graph/concepts?limit=01',
      '/api/v1/graph/concepts?limit=+10',
      '/api/v1/graph/concepts?limit=-5',
      '/api/v1/graph/concepts?limit=1.5',
    ]) {
      expectConfigError(() => mapNativeBackendRequest(p));
    }
  });

  it('parses all valid edge types and directions in original order and rejects invalid/duplicate edge types', () => {
    const fullNbr = mapNativeBackendRequest(
      `/api/v1/graph/concepts/${VALID_ID}/neighborhood?direction=successors&edge_types=prerequisite_of,implies,derived_from,generalizes,analogous_to,applied_in&max_depth=20&max_nodes=500&max_edges=2000`
    );
    expect(fullNbr.operation).toEqual({
      kind: 'concept_neighborhood',
      id: VALID_ID,
      direction: 'successors',
      edge_types: [
        'prerequisite_of',
        'implies',
        'derived_from',
        'generalizes',
        'analogous_to',
        'applied_in',
      ],
      max_depth: 20,
      max_nodes: 500,
      max_edges: 2000,
    });

    const predNbr = mapNativeBackendRequest(
      `/api/v1/graph/concepts/${VALID_ID}/neighborhood?direction=predecessors&max_depth=0`
    );
    expect(predNbr.operation).toEqual({
      kind: 'concept_neighborhood',
      id: VALID_ID,
      direction: 'predecessors',
      max_depth: 0,
    });

    for (const p of [
      `/api/v1/graph/concepts/${VALID_ID}/neighborhood?edge_types=implies,implies`,
      `/api/v1/graph/concepts/${VALID_ID}/neighborhood?edge_types=unknown_type`,
      `/api/v1/graph/concepts/${VALID_ID}/neighborhood?edge_types=implies,`,
      `/api/v1/graph/concepts/${VALID_ID}/neighborhood?max_depth=5&direction=successors`,
      `/api/v1/graph/concepts/${VALID_ID}/neighborhood?max_depth=21`,
    ]) {
      expectConfigError(() => mapNativeBackendRequest(p));
    }
  });

  it('rejects unsupported endpoints including bootstrap, empty queries, fragments, and malformed paths', () => {
    for (const p of [
      '/api/v1/auth/bootstrap',
      '/api/v1/unknown',
      '/health?',
      '/api/v1/graph/concepts#fragment',
      '/api/v1/graph/concepts%20',
      '//health',
      '/api/v1/graph/concepts/',
      '/api/v1/documents',
      '/api/v1/documents/',
      `/api/v1/graph/concepts/${VALID_ID}/`,
      `/api/v1/lesson-plans/${VALID_PLAN_ID}`,
      '/api/v1/graph/concepts/NOT-A-UUID',
      `/api/v1/graph/concepts/${VALID_ID.toUpperCase()}`,
      '/api/v1/graph/concepts?cursor=invalid_cursor',
      '/health with space',
      `/${'a'.repeat(513)}`,
    ]) {
      const opts = p.startsWith('/health') || p === '/api/v1/auth/bootstrap' ? { auth: 'none' as const } : undefined;
      expectConfigError(() => mapNativeBackendRequest(p, opts));
    }
  });

  it('enforces options, method, auth, and body rules and protects against accessor/proxy tampering', () => {
    // Health / login / me / logout method & auth mismatches
    expectConfigError(() => mapNativeBackendRequest('/health'));
    expectConfigError(() => mapNativeBackendRequest('/health', { auth: 'required' }));
    expectConfigError(() => mapNativeBackendRequest('/health', { auth: 'none', body: {} }));
    expectConfigError(() => mapNativeBackendRequest('/api/v1/auth/login', { auth: 'none' }));
    expectConfigError(() => mapNativeBackendRequest('/api/v1/auth/login', { method: 'GET', auth: 'none', body: { username: 'u', password: 'p' } }));
    expectConfigError(() => mapNativeBackendRequest('/api/v1/auth/login', { method: 'POST', auth: 'required', body: { username: 'u', password: 'p' } }));
    expectConfigError(() => mapNativeBackendRequest('/api/v1/auth/me', { body: { foo: 'bar' } }));

    // Login body validation (missing key, extra key, wrong type)
    expectConfigError(() => mapNativeBackendRequest('/api/v1/auth/login', { method: 'POST', auth: 'none', body: { username: 'u' } }));
    expectConfigError(() => mapNativeBackendRequest('/api/v1/auth/login', { method: 'POST', auth: 'none', body: { username: 'u', password: 'p', extra: 1 } }));
    expectConfigError(() => mapNativeBackendRequest('/api/v1/auth/login', { method: 'POST', auth: 'none', body: { username: 123, password: 'p' } }));

    // Getters on options or body rejected without calling getter
    expectConfigError(() =>
      mapNativeBackendRequest('/health', { auth: 'none', get method(): 'GET' { throw new Error('called'); } })
    );
    expectConfigError(() =>
      mapNativeBackendRequest('/api/v1/auth/login', {
        method: 'POST', auth: 'none', body: { get username(): string { throw new Error('called'); }, password: 'p' },
      })
    );

    // Foreign throwing proxy rejected cleanly
    expectConfigError(() =>
      mapNativeBackendRequest('/health', new Proxy({}, { ownKeys() { throw new Error('proxy failure'); } }))
    );

    // Signal getter is never inspected or called
    let signalGetterCalled = false;
    const optionsWithSignal = {
      auth: 'none' as const,
      get signal(): AbortSignal {
        signalGetterCalled = true;
        throw new Error('signal inspected');
      },
    };
    const plan = mapNativeBackendRequest('/health', optionsWithSignal as unknown as Pick<ApiRequestOptions, 'method' | 'auth' | 'body'>);
    expect(signalGetterCalled).toBe(false);
    expect(plan).toEqual({ operation: { kind: 'health' }, auth: 'none' });
  });
});
