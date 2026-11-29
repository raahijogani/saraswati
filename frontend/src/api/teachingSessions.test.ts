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
});
