import { describe, expect, it, vi } from 'vitest';
import {
  createPlanningJobApi,
  type CancelPlanningJobRequest,
  type ListPlanningJobsQuery,
  type PausePlanningJobRequest,
  type PlanningJobCheckpointPayload,
  type PlanningJobEvent,
  type PlanningJobEventsQuery,
  type PlanningJobProgress,
  type ResumePlanningJobRequest,
} from './planningJobs';
import { pollPlanningJobStatus } from './planningJobPolling';
import { ApiTransportError, ERROR_MESSAGES, type ApiTransport } from './transport';

const JOB_ID = '11111111-1111-4111-8a11-11111111111f';
const ROW_ID = '22222222-2222-4222-8222-222222222222';
const OWNER_ID = '33333333-3333-4333-8333-333333333333';
const CHECKPOINT_ID = '44444444-4444-4444-8444-444444444444';
const EVENT_ID_1 = '55555555-5555-4555-8555-555555555555';
const EVENT_ID_2 = '66666666-6666-4666-8666-666666666666';
const NODE_ID = '77777777-7777-4777-8777-777777777777';
const CONCEPT_ID = '88888888-8888-4888-8888-888888888888';

const JOB_CURSOR = 'v1.AAAAAAAAAAAAAAAAAAAAAQ';
const EVENT_CURSOR = 'c1.AAAAAAAAAAE';
const TIMESTAMP = '2026-11-26T16:00:00.000Z';

function forbiddenRead(): never {
  throw new Error('PRIVATE_TEST_CANARY');
}

function errorMatches(code: 'configuration' | 'protocol') {
  return (error: unknown) =>
    error instanceof ApiTransportError &&
    error.code === code &&
    error.message === ERROR_MESSAGES[code] &&
    error.status === null &&
    !('cause' in error);
}

function makeProgress(overrides: Partial<PlanningJobProgress> = {}): PlanningJobProgress {
  return {
    iterations: 2,
    discovered_nodes_count: 5,
    prerequisite_edges_count: 4,
    frontier_nodes_count: 3,
    known_nodes_count: 1,
    unknown_nodes_count: 1,
    uncertain_nodes_count: 0,
    pending_probes_count: 1,
    completed_probes_count: 0,
    pruned_nodes_count: 0,
    merged_nodes_count: 0,
    final_nodes_count: 0,
    final_edges_count: 0,
    stage_progress_percent: 40,
    overall_progress_percent: 25,
    stop_reason: null,
    ...overrides,
  };
}

function makeEvent(overrides: Partial<PlanningJobEvent> = {}): PlanningJobEvent {
  const stage = overrides.stage ?? 'knowledge_boundary';
  const status = overrides.status ?? 'paused';
  return {
    event_id: EVENT_ID_1,
    job_id: JOB_ID,
    sequence_number: 1,
    stage,
    event_kind: 'paused',
    status,
    payload: {
      stage,
      status,
      progress: makeProgress(),
      stop_reason: 'diagnostic_probe_required',
      error_code: null,
      error_message: null,
      pending_probes: [
        {
          probe_id: 'probe-1',
          node_id: NODE_ID,
          format: 'short_explanation',
          requires_reasoning: true,
          target_dimension: 'conceptual_intuition',
        },
      ],
      metadata: { round: 1, grounded: true, source: 'notes' },
    },
    created_at_utc: TIMESTAMP,
    schema_version: 1,
    ...overrides,
  };
}

function makeCheckpoint(
  overrides: Partial<PlanningJobCheckpointPayload> = {},
): PlanningJobCheckpointPayload {
  const progress = makeProgress();
  const baseEvent = makeEvent({
    stage: 'target_resolution',
    status: 'running',
    event_kind: 'started',
    payload: {
      stage: 'target_resolution',
      status: 'running',
      progress,
      stop_reason: null,
      error_code: null,
      error_message: null,
      pending_probes: [],
      metadata: {},
    },
  });
  return {
    checkpoint_id: CHECKPOINT_ID,
    checkpoint_ids: [CHECKPOINT_ID],
    created_at_utc: TIMESTAMP,
    current_stage: 'knowledge_boundary',
    error_code: null,
    error_message: null,
    events: [{ ...baseEvent, owner_id: OWNER_ID }],
    job_id: JOB_ID,
    owner_id: OWNER_ID,
    pending_probes: [
      {
        probe_id: 'probe-1',
        node_id: NODE_ID,
        format: 'short_explanation',
        requires_reasoning: true,
        target_dimension: 'conceptual_intuition',
      },
    ],
    progress,
    schema_version: 1,
    status: 'paused',
    stop_reason: 'diagnostic_probe_required',
    target_concept_id: CONCEPT_ID,
    target_concept_key: 'linear-algebra',
    target_concept_title: 'Linear Algebra',
    topic: 'Linear algebra',
    ...overrides,
  };
}

function makeJob(overrides: Record<string, unknown> = {}) {
  const checkpoint = makeCheckpoint();
  return {
    id: ROW_ID,
    job_id: JOB_ID,
    status: 'paused',
    current_stage: 'knowledge_boundary',
    topic: 'Linear algebra',
    target_concept_id: CONCEPT_ID,
    target_concept_key: 'linear-algebra',
    target_concept_title: 'Linear Algebra',
    progress: makeProgress(),
    checkpoint_data: checkpoint,
    checkpoint,
    planning_metadata: { strategy: 'iterative_backward', max_depth: 4 },
    metadata: { strategy: 'iterative_backward', max_depth: 4 },
    stop_reason: 'diagnostic_probe_required',
    error_code: null,
    error_message: null,
    version: 3,
    schema_version: 1,
    created_at: TIMESTAMP,
    updated_at: TIMESTAMP,
    ...overrides,
  };
}

function makeApi(raw?: unknown) {
  const request = vi.fn<ApiTransport['request']>().mockResolvedValue(raw);
  return { request, api: createPlanningJobApi({ request }) };
}

describe('planningJobs adapter', () => {
  it('captures transport.request once on construction without fetching or trusting bind', async () => {
    const emptyPage = { items: [], next_cursor: null };
    const original = vi.fn<ApiTransport['request']>().mockResolvedValue(emptyPage);
    const transport = {
      request: Object.defineProperty(original, 'bind', { get: forbiddenRead }),
    };

    const api = createPlanningJobApi(transport);
    expect(original).not.toHaveBeenCalled();

    transport.request = vi.fn<ApiTransport['request']>();
    await expect(api.listPlanningJobs()).resolves.toEqual(emptyPage);
    expect(original.mock.calls).toEqual([
      ['/api/v1/planning-jobs', { method: 'GET', auth: 'required' }],
    ]);
    expect(original.mock.contexts[0]).toBe(transport);
    expect(transport.request).not.toHaveBeenCalled();
  });

  it('sanitizes invalid transport configurations on construction', () => {
    for (const invalid of [
      null,
      {},
      { request: 42 },
      { get request() { return forbiddenRead(); } },
    ]) {
      expect(() => createPlanningJobApi(invalid as unknown as ApiTransport)).toThrow(
        expect.toSatisfy(errorMatches('configuration')),
      );
    }
  });

  describe('createPlanningJob', () => {
    it('preserves the topic and makes an authenticated typed POST with an optional signal', async () => {
      const request = vi.fn<ApiTransport['request']>().mockResolvedValue({ status: 'queued' });
      const api = createPlanningJobApi({ request });
      const controller = new AbortController();

      await expect(api.createPlanningJob({ topic: '  Linear algebra  ' }, controller.signal))
        .resolves.toEqual({ status: 'queued' });
      expect(request).toHaveBeenCalledWith('/api/v1/planning-jobs', {
        method: 'POST',
        body: { topic: '  Linear algebra  ' },
        auth: 'required',
        signal: controller.signal,
      });
    });

    it('accepts full PlanningJobResponse from the backend and preserves the job id', async () => {
      const fullJob = makeJob({ status: 'queued', current_stage: 'target_resolution', version: 1 });
      const { api } = makeApi(fullJob);
      await expect(api.createPlanningJob({ topic: 'Linear algebra' })).resolves.toEqual({
        status: 'queued',
        job_id: JOB_ID,
      });
    });

    it('forwards all generated create request fields without inventing keys', async () => {
      const request = vi.fn<ApiTransport['request']>().mockResolvedValue({ status: 'queued' });
      const api = createPlanningJobApi({ request });
      const input = {
        topic: '  Linear algebra  ',
        job_id: '123e4567-e89b-12d3-a456-426614174000',
        max_turns: 12,
        max_requested_output_tokens: 2048,
        target_concept_id: '123e4567-e89b-12d3-a456-426614174001',
        target_concept_key: 'linear-algebra',
        target_concept_title: 'Linear Algebra',
        planning_metadata: { arbitrary_key: { nested: ['value'] } },
      };
      await api.createPlanningJob(input);
      expect(request).toHaveBeenCalledWith('/api/v1/planning-jobs', {
        method: 'POST', body: input, auth: 'required',
      });
    });

    it('accepts the inclusive 3- and 512-code-point topic bounds', async () => {
      const request = vi.fn<ApiTransport['request']>().mockResolvedValue({ status: 'queued' });
      const api = createPlanningJobApi({ request });
      const maximumTopic = '🧠'.repeat(512);

      await api.createPlanningJob({ topic: 'abc' });
      await api.createPlanningJob({ topic: maximumTopic });
      expect(request).toHaveBeenNthCalledWith(1, '/api/v1/planning-jobs', {
        method: 'POST',
        body: { topic: 'abc' },
        auth: 'required',
      });
      expect(request).toHaveBeenNthCalledWith(2, '/api/v1/planning-jobs', {
        method: 'POST',
        body: { topic: maximumTopic },
        auth: 'required',
      });
    });

    it.each(['ab', 'x'.repeat(513), 'Topic\nline', 'Topic\x00null'])(
      'rejects invalid topic %s before making a request',
      async (topic) => {
        const request = vi.fn<ApiTransport['request']>();
        const api = createPlanningJobApi({ request });
        await expect(api.createPlanningJob({ topic })).rejects.toSatisfy(
          errorMatches('configuration'),
        );
        expect(request).not.toHaveBeenCalled();
      },
    );

    it('rejects malformed or extra-key create responses as protocol errors', async () => {
      for (const bad of [
        null,
        { status: 'not-a-status' },
        { status: 'queued', secret: 'PRIVATE_TEST_CANARY' },
      ]) {
        const { api } = makeApi(bad);
        await expect(api.createPlanningJob({ topic: 'Calculus' })).rejects.toSatisfy(
          errorMatches('protocol'),
        );
      }
    });
  });

  describe('listPlanningJobs', () => {
    it('serializes valid filters and cursor in fixed order and forwards signal untouched', async () => {
      const job = makeJob();
      const rawPage = Object.setPrototypeOf(
        { items: [Object.setPrototypeOf({ ...job }, null)], next_cursor: JOB_CURSOR },
        null,
      );
      const { request, api } = makeApi(rawPage);
      const get = vi.fn(forbiddenRead);
      const signal = new Proxy(new AbortController().signal, { get });

      const result = await api.listPlanningJobs(
        { stage: 'knowledge_boundary', status: 'paused', cursor: JOB_CURSOR, limit: 500 },
        signal,
      );
      expect(get).not.toHaveBeenCalled();
      expect(result).toEqual({ items: [job], next_cursor: JOB_CURSOR });
      expect(result).not.toBe(rawPage);
      expect(request).toHaveBeenCalledTimes(1);
      expect(request.mock.calls[0][0]).toBe(
        `/api/v1/planning-jobs?limit=500&cursor=${JOB_CURSOR}&status=paused&stage=knowledge_boundary`,
      );
      const sentOptions = request.mock.calls[0][1];
      expect(Object.keys(sentOptions ?? {}).sort()).toEqual(['auth', 'method', 'signal']);
      expect(sentOptions?.method).toBe('GET');
      expect(sentOptions?.auth).toBe('required');
      expect(sentOptions?.signal).toBe(signal);
    });

    it('normalizes omitted next_cursor to null and allows empty pages', async () => {
      const { request, api } = makeApi({ items: [] });
      await expect(api.listPlanningJobs({ limit: undefined, cursor: undefined })).resolves.toEqual({
        items: [],
        next_cursor: null,
      });
      expect(request).toHaveBeenCalledWith('/api/v1/planning-jobs', {
        method: 'GET',
        auth: 'required',
      });
    });

    it('rejects invalid list queries (including owner_id, bad bounds, and getters) before transport', async () => {
      const { request, api } = makeApi({ items: [], next_cursor: null });
      const get = vi.fn(forbiddenRead);
      const invalidQueries = [
        null,
        [],
        { owner_id: OWNER_ID },
        { extra: 1 },
        { [Symbol('k')]: 1 },
        Object.create({ limit: 1 }),
        Object.defineProperty({}, 'limit', { get }),
        new Proxy({}, { ownKeys: forbiddenRead }),
        { limit: 0 },
        { limit: 501 },
        { limit: 1.5 },
        { limit: true },
        { cursor: JOB_CURSOR.slice(0, -1) + 'B' },
        { cursor: JOB_CURSOR + '=' },
        { status: 'bogus' },
        { stage: 'bogus' },
      ];

      for (const query of invalidQueries) {
        await expect(api.listPlanningJobs(query as ListPlanningJobsQuery)).rejects.toSatisfy(
          errorMatches('configuration'),
        );
      }
      expect(get).not.toHaveBeenCalled();
      expect(request).not.toHaveBeenCalled();
    });

    it('checks default and explicit list page bounds before reading array ownKeys', async () => {
      const ownKeys = vi.fn(forbiddenRead);
      const oversized = (length: number) => ({
        items: new Proxy(new Array(length), { ownKeys }),
        next_cursor: null,
      });
      await expect(makeApi(oversized(51)).api.listPlanningJobs()).rejects.toSatisfy(
        errorMatches('protocol'),
      );
      await expect(makeApi(oversized(2)).api.listPlanningJobs({ limit: 1 })).rejects.toSatisfy(
        errorMatches('protocol'),
      );
      expect(ownKeys).not.toHaveBeenCalled();
    });

    it('rejects extra keys, canaries, and malformed checkpoint/metadata shapes on list items', async () => {
      const base = makeJob();
      const badPages = [
        null,
        {},
        { items: [], next_cursor: null, extra: 1 },
        { items: [], next_cursor: 'bad-cursor' },
        { items: [null], next_cursor: null },
        { items: [{ ...base, canary: 'PRIVATE_TEST_CANARY' }], next_cursor: null },
        { items: [{ ...base, planning_metadata: { api_key: 'secret' } }], next_cursor: null },
        {
          items: [{ ...base, checkpoint: { ...makeCheckpoint(), canary: 'leak' } }],
          next_cursor: null,
        },
        {
          items: [{ ...base, checkpoint_data: { secret: 'PRIVATE_TEST_CANARY' } }],
          next_cursor: null,
        },
        {
          items: [{ ...base, topic: 'Bad bearer token-123' }],
          next_cursor: null,
        },
      ];

      for (const page of badPages) {
        await expect(makeApi(page).api.listPlanningJobs()).rejects.toSatisfy(
          errorMatches('protocol'),
        );
      }
    });
  });

  describe('getPlanningJob', () => {
    it('fetches and validates a planning job by canonical lowercase UUID', async () => {
      const job = makeJob({ checkpoint: null, checkpoint_data: null, metadata: null, planning_metadata: null });
      const { request, api } = makeApi(job);
      const controller = new AbortController();

      await expect(api.getPlanningJob(JOB_ID, controller.signal)).resolves.toEqual(job);
      expect(request).toHaveBeenCalledWith(`/api/v1/planning-jobs/${JOB_ID}`, {
        method: 'GET',
        auth: 'required',
        signal: controller.signal,
      });
    });

    it('polls through the owner-scoped status endpoint with no extra query parameters', async () => {
      const { request, api } = makeApi(makeJob());
      const controller = new AbortController();

      await expect(
        pollPlanningJobStatus(api, JOB_ID, { signal: controller.signal }),
      ).resolves.toBe('paused');
      expect(request).toHaveBeenCalledTimes(1);
      expect(request).toHaveBeenCalledWith(`/api/v1/planning-jobs/${JOB_ID}`, {
        method: 'GET',
        auth: 'required',
        signal: controller.signal,
      });
    });

    it('rejects non-canonical job IDs before transport', async () => {
      const { request, api } = makeApi(makeJob());
      for (const badId of [
        '',
        'not-a-uuid',
        JOB_ID.toUpperCase(),
        `${JOB_ID}/events`,
        `../${JOB_ID}`,
        123 as unknown as string,
      ]) {
        await expect(api.getPlanningJob(badId)).rejects.toSatisfy(
          errorMatches('configuration'),
        );
      }
      expect(request).not.toHaveBeenCalled();
    });

    it('rejects mismatched job_id or checkpoint job_id as protocol error', async () => {
      const otherId = '99999999-9999-4999-8999-999999999999';
      await expect(
        makeApi(makeJob({ job_id: otherId })).api.getPlanningJob(JOB_ID),
      ).rejects.toSatisfy(errorMatches('protocol'));

      await expect(
        makeApi(makeJob({ checkpoint: makeCheckpoint({ job_id: otherId }) })).api.getPlanningJob(
          JOB_ID,
        ),
      ).rejects.toSatisfy(errorMatches('protocol'));
    });

    it('preserves proxy-wrapped data descriptors without invoking ordinary get traps', async () => {
      const get = vi.fn(forbiddenRead);
      const job = makeJob({
        checkpoint: null,
        checkpoint_data: null,
        metadata: null,
        planning_metadata: null,
      });
      const proxied = {
        ...job,
        progress: new Proxy(job.progress, { get }),
      };
      const { api } = makeApi(proxied);
      await expect(api.getPlanningJob(JOB_ID)).resolves.toEqual(job);
      expect(get).not.toHaveBeenCalled();
    });
  });

  describe('getPlanningJobEvents', () => {
    it('polls bounded events with cursor or after_sequence and validates typed envelopes', async () => {
      const ev1 = makeEvent({ sequence_number: 2, event_id: EVENT_ID_1 });
      const ev2 = makeEvent({
        sequence_number: 3,
        event_id: EVENT_ID_2,
        stage: 'finalization',
        event_kind: 'completed',
        status: 'completed',
        payload: {
          stage: 'finalization',
          status: 'completed',
          progress: makeProgress({ stage_progress_percent: 100, overall_progress_percent: 100 }),
          stop_reason: 'completed',
          error_code: null,
          error_message: null,
          pending_probes: [],
          metadata: {},
        },
      });

      const request = vi
        .fn<ApiTransport['request']>()
        .mockResolvedValueOnce({ items: [ev1], next_cursor: EVENT_CURSOR })
        .mockResolvedValueOnce({ items: [ev2], next_cursor: null });
      const api = createPlanningJobApi({ request });
      const signal = new AbortController().signal;

      await expect(
        api.getPlanningJobEvents(
          JOB_ID,
          { limit: 1, cursor: EVENT_CURSOR, stage: 'knowledge_boundary', status: 'paused' },
          signal,
        ),
      ).resolves.toEqual({ items: [ev1], next_cursor: EVENT_CURSOR });

      expect(request).toHaveBeenNthCalledWith(
        1,
        `/api/v1/planning-jobs/${JOB_ID}/events?limit=1&cursor=${EVENT_CURSOR}&status=paused&stage=knowledge_boundary`.replace(
          `status=paused&stage=knowledge_boundary`,
          `stage=knowledge_boundary&status=paused`,
        ),
        { method: 'GET', auth: 'required', signal },
      );

      await expect(
        api.getPlanningJobEvents(JOB_ID, { limit: 10, after_sequence: 2 }),
      ).resolves.toEqual({ items: [ev2], next_cursor: null });

      expect(request).toHaveBeenNthCalledWith(
        2,
        `/api/v1/planning-jobs/${JOB_ID}/events?limit=10&after_sequence=2`,
        { method: 'GET', auth: 'required' },
      );
    });

    it('rejects invalid event queries (mutually exclusive cursor & after_sequence, bad bounds) before transport', async () => {
      const { request, api } = makeApi({ items: [], next_cursor: null });
      const invalidQueries = [
        { cursor: EVENT_CURSOR, after_sequence: 1 },
        { cursor: 'c1.bad' },
        { after_sequence: -1 },
        { after_sequence: 1.2 },
        { limit: 0 },
        { limit: 501 },
        { stage: 'invalid' },
        { status: 'invalid' },
        { unknown: '1' },
      ];
      for (const query of invalidQueries) {
        await expect(
          api.getPlanningJobEvents(JOB_ID, query as PlanningJobEventsQuery),
        ).rejects.toSatisfy(errorMatches('configuration'));
      }
      expect(request).not.toHaveBeenCalled();
    });

    it('checks default and explicit event page sizes before reading array ownKeys', async () => {
      const ownKeys = vi.fn(forbiddenRead);
      const oversized = (length: number) => ({
        items: new Proxy(new Array(length), { ownKeys }),
        next_cursor: null,
      });
      await expect(makeApi(oversized(51)).api.getPlanningJobEvents(JOB_ID)).rejects.toSatisfy(
        errorMatches('protocol'),
      );
      await expect(
        makeApi(oversized(2)).api.getPlanningJobEvents(JOB_ID, { limit: 1 }),
      ).rejects.toSatisfy(errorMatches('protocol'));
      expect(ownKeys).not.toHaveBeenCalled();
    });

    it('rejects malformed, out-of-order, mismatched, or canary-bearing events as protocol errors', async () => {
      const valid = makeEvent({ sequence_number: 2 });
      const otherJobId = '99999999-9999-4999-8999-999999999999';
      const badPages = [
        { items: [], next_cursor: 'c1.short' },
        { items: [{ ...valid, extra: 1 }], next_cursor: null },
        { items: [{ ...valid, job_id: otherJobId }], next_cursor: null },
        { items: [{ ...valid, schema_version: 2 }], next_cursor: null },
        {
          items: [
            {
              ...valid,
              payload: { ...valid.payload, stage: 'pruning' },
            },
          ],
          next_cursor: null,
        },
        {
          items: [
            {
              ...valid,
              payload: { ...valid.payload, metadata: { secret_token: 'canary' } },
            },
          ],
          next_cursor: null,
        },
        {
          items: [
            {
              ...valid,
              payload: {
                ...valid.payload,
                metadata: { note: 'Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig' },
              },
            },
          ],
          next_cursor: null,
        },
        {
          items: [
            valid,
            makeEvent({ event_id: EVENT_ID_2, sequence_number: 2 }),
          ],
          next_cursor: null,
        },
        {
          items: [
            valid,
            makeEvent({ event_id: EVENT_ID_1, sequence_number: 3 }),
          ],
          next_cursor: null,
        },
      ];

      for (const page of badPages) {
        await expect(makeApi(page).api.getPlanningJobEvents(JOB_ID)).rejects.toSatisfy(
          errorMatches('protocol'),
        );
      }

      // Sequence <= after_sequence must also be rejected
      await expect(
        makeApi({ items: [makeEvent({ sequence_number: 2 })], next_cursor: null }).api.getPlanningJobEvents(
          JOB_ID,
          { after_sequence: 2 },
        ),
      ).rejects.toSatisfy(errorMatches('protocol'));
    });
  });

  describe('pause, resume, and cancel', () => {
    it('sends pause, resume, and cancel with contract-aligned bodies and forwards AbortSignal', async () => {
      const pausedJob = makeJob({ status: 'paused', version: 2 });
      const runningJob = makeJob({ status: 'running', version: 3, stop_reason: null });
      const cancelledJob = makeJob({ status: 'cancelled', version: 4, stop_reason: 'user_cancelled' });

      const request = vi
        .fn<ApiTransport['request']>()
        .mockResolvedValueOnce(pausedJob)
        .mockResolvedValueOnce(runningJob)
        .mockResolvedValueOnce(cancelledJob)
        .mockResolvedValueOnce(pausedJob);

      const api = createPlanningJobApi({ request });
      const signal = new AbortController().signal;

      await expect(
        api.pausePlanningJob(
          JOB_ID,
          { expected_version: 1, reason: 'diagnostic_probe_required' },
          signal,
        ),
      ).resolves.toEqual(pausedJob);
      expect(request).toHaveBeenNthCalledWith(1, `/api/v1/planning-jobs/${JOB_ID}/pause`, {
        method: 'POST',
        body: { expected_version: 1, reason: 'diagnostic_probe_required' },
        auth: 'required',
        signal,
      });

      await expect(
        api.resumePlanningJob(
          JOB_ID,
          { expected_version: 2, progress: { iterations: 3, stage_progress_percent: 50 } },
          signal,
        ),
      ).resolves.toEqual(runningJob);
      expect(request).toHaveBeenNthCalledWith(2, `/api/v1/planning-jobs/${JOB_ID}/resume`, {
        method: 'POST',
        body: { expected_version: 2, progress: { iterations: 3, stage_progress_percent: 50 } },
        auth: 'required',
        signal,
      });

      await expect(
        api.cancelPlanningJob(JOB_ID, { expected_version: 3, reason: 'user_cancelled' }, signal),
      ).resolves.toEqual(cancelledJob);
      expect(request).toHaveBeenNthCalledWith(3, `/api/v1/planning-jobs/${JOB_ID}/cancel`, {
        method: 'POST',
        body: { expected_version: 3, reason: 'user_cancelled' },
        auth: 'required',
        signal,
      });

      // Omitted body sends no body
      await expect(api.pausePlanningJob(JOB_ID)).resolves.toEqual(pausedJob);
      expect(request).toHaveBeenNthCalledWith(4, `/api/v1/planning-jobs/${JOB_ID}/pause`, {
        method: 'POST',
        auth: 'required',
      });
    });

    it('rejects unsupported lifecycle request fields (like reason on resume) and invalid bounds before transport', async () => {
      const { request, api } = makeApi(makeJob());

      for (const bad of [
        { expected_version: 0 },
        { expected_version: -1 },
        { expected_version: 1.5 },
        { reason: 'x'.repeat(65) },
        { reason: 'bad\nreason' },
        { extra: true },
      ]) {
        await expect(
          api.pausePlanningJob(JOB_ID, bad as PausePlanningJobRequest),
        ).rejects.toSatisfy(errorMatches('configuration'));
        await expect(
          api.cancelPlanningJob(JOB_ID, bad as CancelPlanningJobRequest),
        ).rejects.toSatisfy(errorMatches('configuration'));
      }

      for (const badResume of [
        { reason: 'not_allowed_on_resume' },
        { expected_version: 0 },
        { progress: { unknown_metric: 1 } },
        { progress: { stage_progress_percent: 101 } },
        { progress: { iterations: -1 } },
      ]) {
        await expect(
          api.resumePlanningJob(JOB_ID, badResume as ResumePlanningJobRequest),
        ).rejects.toSatisfy(errorMatches('configuration'));
      }

      expect(request).not.toHaveBeenCalled();
    });

    it('preserves transport error identity and fixed categories without exposing raw server detail', async () => {
      const { request, api } = makeApi();
      for (const code of ['unauthorized', 'rate_limited', 'unavailable', 'http', 'aborted'] as const) {
        const failure = new ApiTransportError(code, code === 'http' ? 409 : null);
        request.mockRejectedValueOnce(failure);
        await expect(api.cancelPlanningJob(JOB_ID)).rejects.toBe(failure);
      }
    });
  });
});
