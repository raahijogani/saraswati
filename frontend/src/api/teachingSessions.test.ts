import { describe, expect, it, vi } from 'vitest';
import { ApiTransportError, type ApiTransport } from './transport';
import { createTeachingSessionApi } from './teachingSessions';

const PLAN_ID = '11111111-2222-4333-8444-555555555555';
const SESSION_ID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';
const NODE_ID = 'ffffffff-1111-4222-8333-444444444444';
const SESSION = {
  session_id: SESSION_ID,
  version: 1,
  plan_id: PLAN_ID,
  status: 'active',
  current_node_id: NODE_ID,
  planned_node_sequence: [NODE_ID],
  turns: [],
  last_outcome: null,
};
const OUTCOME = {
  status: 'sources_needed',
  sources_needed: true,
  grounding_paused: false,
  contradiction_detected: false,
  is_resumable: true,
  error_code: null,
  error_message: null,
};
const TURN_ID = '99999999-8888-4777-8666-555555555555';
const ARTIFACT_ID = 'eeeeeeee-dddd-4ccc-8bbb-aaaaaaaaaaaa';
const ARTIFACT_ROW_ID = 'dddddddd-cccc-4bbb-8aaa-999999999999';

function artifactResponse() {
  return {
    status: 'completed',
    reason: 'none',
    render_status: 'not_requested',
    artifact: {
      id: ARTIFACT_ROW_ID,
      artifact_id: ARTIFACT_ID,
      version: 1,
      kind: 'visualization',
      media_type: 'application/json',
      byte_size: 128,
      source_type: 'generated',
      concept_id: NODE_ID,
      session_id: SESSION_ID,
      lesson_plan_id: PLAN_ID,
      created_at: '2026-11-29T00:00:00Z',
      updated_at: '2026-11-29T00:00:00Z',
    },
    plot: {
      type: 'line',
      title: 'Grounded plot',
      series: [{ points: [{ x: 0, y: 1 }, { x: 1, y: 2 }] }],
      provenance: [{ id: 'chunk-1', label: 'chunk-1' }],
    },
    provenance: ['chunk-1'],
  };
}

describe('teaching-session API', () => {
  it('uses authenticated owner-scoped session paths and validates the returned session', async () => {
    const request = vi.fn<ApiTransport['request']>().mockResolvedValue(SESSION);
    const api = createTeachingSessionApi({ request });
    await expect(api.create(PLAN_ID)).resolves.toEqual(SESSION);
    await expect(api.read(SESSION_ID)).resolves.toEqual(SESSION);
    expect(request.mock.calls).toEqual([
      ['/api/v1/teaching-sessions', { method: 'POST', auth: 'required', body: { plan_id: PLAN_ID } }],
      [`/api/v1/teaching-sessions/${SESSION_ID}`, { method: 'GET', auth: 'required' }],
    ]);
  });

  it('projects truthful source-needed outcomes and validates safe session identifiers', async () => {
    const request = vi.fn<ApiTransport['request']>().mockResolvedValue({
      session: SESSION,
      outcome: OUTCOME,
    });
    const api = createTeachingSessionApi({ request });
    await expect(api.next(SESSION_ID, 'teaching')).resolves.toEqual({
      session: SESSION,
      outcome: OUTCOME,
    });
    await expect(api.cancel('not-a-uuid')).rejects.toMatchObject({
      code: 'configuration',
      message: 'Configuration error',
    });
    expect(request).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenCalledWith(
      `/api/v1/teaching-sessions/${SESSION_ID}/turns`,
      { method: 'POST', auth: 'required', body: { turn_kind: 'teaching' } },
    );
  });

  it('rejects malformed or answer-bearing session responses without exposing payloads', async () => {
    const raw = { ...SESSION, turns: [{ learner_answer: 'PRIVATE_ANSWER' }] };
    const request = vi.fn<ApiTransport['request']>().mockResolvedValue(raw);
    const api = createTeachingSessionApi({ request });
    await expect(api.read(SESSION_ID)).rejects.toBeInstanceOf(ApiTransportError);
    await expect(api.read(SESSION_ID)).rejects.toMatchObject({
      code: 'protocol',
      message: 'Protocol error',
    });
  });

  it('requests a typed, source-cited visualization and rejects unsafe artifact output', async () => {
    const request = vi.fn<ApiTransport['request']>().mockResolvedValue(artifactResponse());
    const api = createTeachingSessionApi({ request });
    const signal = new AbortController().signal;
    const result = await api.generateArtifact!(SESSION_ID, TURN_ID, 4, false, signal);
    expect(result.status).toBe('completed');
    expect(result.plot?.type).toBe('line');
    expect(result.provenance).toEqual(['chunk-1']);
    expect(request).toHaveBeenCalledWith(
      `/api/v1/teaching-sessions/${SESSION_ID}/turns/artifacts`,
      {
        method: 'POST',
        auth: 'required',
        signal,
        body: {
          turn_id: TURN_ID,
          expected_session_version: 4,
          render_animation: false,
        },
      },
    );

    const unsafe = artifactResponse();
    unsafe.plot = Object.assign({}, unsafe.plot, { executable: 'alert(1)' });
    const invalidRequest = vi.fn<ApiTransport['request']>().mockResolvedValue(unsafe);
    await expect(
      createTeachingSessionApi({ request: invalidRequest }).generateArtifact!(
        SESSION_ID,
        TURN_ID,
        4,
      ),
    ).rejects.toMatchObject({ code: 'protocol' });
  });
});
