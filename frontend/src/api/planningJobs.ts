import { ApiTransportError, type ApiTransport, type ApiRequestOptions } from './transport';
import type { components, paths } from './generated/v1';

type PlanningJobsPath = '/api/v1/planning-jobs' & keyof paths;
type PlanningJobByIdPath = '/api/v1/planning-jobs/{job_id}' & keyof paths;
type PlanningJobEventsPath = '/api/v1/planning-jobs/{job_id}/events' & keyof paths;
type PausePlanningJobPath = '/api/v1/planning-jobs/{job_id}/pause' & keyof paths;
type ResumePlanningJobPath = '/api/v1/planning-jobs/{job_id}/resume' & keyof paths;
type CancelPlanningJobPath = '/api/v1/planning-jobs/{job_id}/cancel' & keyof paths;

type ListPlanningJobsGet = paths[PlanningJobsPath]['get'];
type CreatePlanningJobPost = paths[PlanningJobsPath]['post'];
type GetPlanningJobEventsGet = paths[PlanningJobEventsPath]['get'];

export type CreatePlanningJobRequest =
  CreatePlanningJobPost['requestBody']['content']['application/json'];
export type CreatePlanningJobInput = CreatePlanningJobRequest;
export type PlanningJobResponse =
  CreatePlanningJobPost['responses'][201]['content']['application/json'];
export type PlanningJobStatus = PlanningJobResponse['status'];
export type PlanningStage = PlanningJobResponse['current_stage'];
export type PlanningJobCreationResult = Pick<PlanningJobResponse, 'status'> &
  Partial<Pick<PlanningJobResponse, 'job_id'>>;

export type ListPlanningJobsQuery = NonNullable<ListPlanningJobsGet['parameters']['query']>;
export type PlanningJobEventsQuery = NonNullable<GetPlanningJobEventsGet['parameters']['query']>;

export type PlanningJobProgress = components['schemas']['SafeProgressResponse'];
export type PlanningJobProbe = components['schemas']['SafeProbeResponse'];
export type PlanningJobEventKind = components['schemas']['PlanningJobEventResponse']['event_kind'];
export type PlanningJobEventPayload = components['schemas']['SafeEventPayloadResponse'];
export type PlanningJobEvent = components['schemas']['PlanningJobEventResponse'];
export type PlanningJobEventPage = {
  items: PlanningJobEvent[];
  next_cursor: string | null;
};

export type PausePlanningJobRequest = components['schemas']['PausePlanningJobRequest'];
export type ResumePlanningJobRequest = components['schemas']['ResumePlanningJobRequest'];
export type CancelPlanningJobRequest = components['schemas']['CancelPlanningJobRequest'];

export type PlanningMetadataScalar = string | number | boolean | null;
export type PlanningMetadataValue =
  | PlanningMetadataScalar
  | readonly PlanningMetadataValue[]
  | { readonly [key: string]: PlanningMetadataValue };

export type PlanningJobCheckpointEvent = PlanningJobEvent & {
  owner_id: string;
};

export type PlanningJobCheckpointPayload = {
  checkpoint_id: string;
  checkpoint_ids: string[];
  created_at_utc: string;
  current_stage: PlanningStage;
  error_code: string | null;
  error_message: string | null;
  events: PlanningJobCheckpointEvent[];
  job_id: string;
  owner_id: string;
  pending_probes: PlanningJobProbe[];
  progress: PlanningJobProgress;
  schema_version: number;
  status: PlanningJobStatus;
  stop_reason: string | null;
  target_concept_id: string | null;
  target_concept_key: string | null;
  target_concept_title: string | null;
  topic: string;
};

export type PlanningJob = Omit<
  PlanningJobResponse,
  'checkpoint' | 'checkpoint_data' | 'metadata' | 'planning_metadata'
> & {
  checkpoint: PlanningJobCheckpointPayload | null;
  checkpoint_data: PlanningJobCheckpointPayload | null;
  metadata: { [key: string]: PlanningMetadataValue } | null;
  planning_metadata: { [key: string]: PlanningMetadataValue } | null;
};

export type PlanningJobPage = {
  items: PlanningJob[];
  next_cursor: string | null;
};

export interface PlanningJobApi {
  createPlanningJob(
    request: CreatePlanningJobInput,
    signal?: AbortSignal,
  ): Promise<PlanningJobCreationResult>;
  listPlanningJobs(
    query?: ListPlanningJobsQuery,
    signal?: AbortSignal,
  ): Promise<PlanningJobPage>;
  getPlanningJob(
    jobId: string,
    signal?: AbortSignal,
  ): Promise<PlanningJob>;
  getPlanningJobEvents(
    jobId: string,
    query?: PlanningJobEventsQuery,
    signal?: AbortSignal,
  ): Promise<PlanningJobEventPage>;
  pausePlanningJob(
    jobId: string,
    request?: PausePlanningJobRequest | null,
    signal?: AbortSignal,
  ): Promise<PlanningJob>;
  resumePlanningJob(
    jobId: string,
    request?: ResumePlanningJobRequest | null,
    signal?: AbortSignal,
  ): Promise<PlanningJob>;
  cancelPlanningJob(
    jobId: string,
    request?: CancelPlanningJobRequest | null,
    signal?: AbortSignal,
  ): Promise<PlanningJob>;
}

const PATH_PLANNING_JOBS: PlanningJobsPath = '/api/v1/planning-jobs';
const PATH_JOB_TEMPLATE: PlanningJobByIdPath = '/api/v1/planning-jobs/{job_id}';
const PATH_EVENTS_TEMPLATE: PlanningJobEventsPath = '/api/v1/planning-jobs/{job_id}/events';
const PATH_PAUSE_TEMPLATE: PausePlanningJobPath = '/api/v1/planning-jobs/{job_id}/pause';
const PATH_RESUME_TEMPLATE: ResumePlanningJobPath = '/api/v1/planning-jobs/{job_id}/resume';
const PATH_CANCEL_TEMPLATE: CancelPlanningJobPath = '/api/v1/planning-jobs/{job_id}/cancel';

const DEFAULT_PAGE_LIMIT = 50;
const MAX_PAGE_LIMIT = 500;
const MAX_QUERY_STRING_LENGTH = 256;
const MAX_COUNT = 100_000;
const MAX_PROBES_PER_PAYLOAD = 200;
const MAX_METADATA_ENTRIES = 256;
const MAX_METADATA_DEPTH = 16;
const MAX_METADATA_STRING_LENGTH = 4096;
const MAX_CHECKPOINT_IDS = 1000;
const MAX_CHECKPOINT_EVENTS = 1000;
const EXPECTED_SCHEMA_VERSION = 1;

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const JOB_CURSOR_REGEX = /^v1\.[A-Za-z0-9_-]{21}[AQgw]$/;
const EVENT_CURSOR_REGEX = /^c1\.[A-Za-z0-9_-]{11}$/;
const hasOwnProp = Object.prototype.hasOwnProperty;

const VALID_STATUSES: ReadonlySet<PlanningJobStatus> = new Set<PlanningJobStatus>([
  'queued',
  'running',
  'paused',
  'completed',
  'failed',
  'cancelled',
]);

const VALID_STAGES: ReadonlySet<PlanningStage> = new Set<PlanningStage>([
  'target_resolution',
  'frontier_expansion',
  'knowledge_boundary',
  'pruning',
  'finalization',
]);

const VALID_EVENT_KINDS: ReadonlySet<PlanningJobEventKind> = new Set<PlanningJobEventKind>([
  'queued',
  'started',
  'stage_started',
  'progress',
  'stage_completed',
  'paused',
  'resumed',
  'completed',
  'failed',
  'cancelled',
]);

const LIST_QUERY_KEYS: ReadonlySet<string> = new Set(['limit', 'cursor', 'status', 'stage']);
const EVENT_QUERY_KEYS: ReadonlySet<string> = new Set([
  'limit',
  'cursor',
  'after_sequence',
  'stage',
  'status',
]);
const PAUSE_CANCEL_BODY_KEYS: ReadonlySet<string> = new Set(['expected_version', 'reason']);
const RESUME_BODY_KEYS: ReadonlySet<string> = new Set(['expected_version', 'progress']);

const PROGRESS_COUNT_KEYS = [
  'iterations',
  'discovered_nodes_count',
  'prerequisite_edges_count',
  'frontier_nodes_count',
  'known_nodes_count',
  'unknown_nodes_count',
  'uncertain_nodes_count',
  'pending_probes_count',
  'completed_probes_count',
  'pruned_nodes_count',
  'merged_nodes_count',
  'final_nodes_count',
  'final_edges_count',
] as const;

const PROGRESS_PERCENT_KEYS = [
  'stage_progress_percent',
  'overall_progress_percent',
] as const;

const PROGRESS_ALLOWED_KEYS: ReadonlySet<string> = new Set([
  ...PROGRESS_COUNT_KEYS,
  ...PROGRESS_PERCENT_KEYS,
  'stop_reason',
]);

const PROGRESS_REQUIRED_KEYS: readonly string[] = [
  ...PROGRESS_COUNT_KEYS,
  ...PROGRESS_PERCENT_KEYS,
];

const PROBE_ALLOWED_KEYS: ReadonlySet<string> = new Set([
  'probe_id',
  'node_id',
  'format',
  'requires_reasoning',
  'target_dimension',
]);
const PROBE_REQUIRED_KEYS: readonly string[] = [
  'probe_id',
  'node_id',
  'format',
  'requires_reasoning',
];

const EVENT_PAYLOAD_ALLOWED_KEYS: ReadonlySet<string> = new Set([
  'stage',
  'status',
  'progress',
  'stop_reason',
  'error_code',
  'error_message',
  'pending_probes',
  'metadata',
]);
const EVENT_PAYLOAD_REQUIRED_KEYS: readonly string[] = [
  'stage',
  'status',
  'progress',
  'pending_probes',
  'metadata',
];

const EVENT_ALLOWED_KEYS: ReadonlySet<string> = new Set([
  'event_id',
  'job_id',
  'sequence_number',
  'stage',
  'event_kind',
  'status',
  'payload',
  'created_at_utc',
  'schema_version',
]);

const CHECKPOINT_EVENT_ALLOWED_KEYS: ReadonlySet<string> = new Set([
  ...EVENT_ALLOWED_KEYS,
  'owner_id',
]);

const CHECKPOINT_ALLOWED_KEYS: ReadonlySet<string> = new Set([
  'checkpoint_id',
  'checkpoint_ids',
  'created_at_utc',
  'current_stage',
  'error_code',
  'error_message',
  'events',
  'job_id',
  'owner_id',
  'pending_probes',
  'progress',
  'schema_version',
  'status',
  'stop_reason',
  'target_concept_id',
  'target_concept_key',
  'target_concept_title',
  'topic',
]);

const JOB_REQUIRED_KEYS: readonly string[] = [
  'id',
  'job_id',
  'status',
  'current_stage',
  'topic',
  'progress',
  'version',
  'schema_version',
  'created_at',
  'updated_at',
];

const JOB_ALLOWED_KEYS: ReadonlySet<string> = new Set([
  ...JOB_REQUIRED_KEYS,
  'checkpoint',
  'checkpoint_data',
  'error_code',
  'error_message',
  'metadata',
  'planning_metadata',
  'stop_reason',
  'target_concept_id',
  'target_concept_key',
  'target_concept_title',
]);

const PAGE_ALLOWED_KEYS: ReadonlySet<string> = new Set(['items', 'next_cursor']);

const FORBIDDEN_KEY_NAMES: ReadonlySet<string> = new Set([
  '__proto__',
  'constructor',
  'prototype',
  'authorization',
  'cookie',
  'cookies',
  'password',
  'passwd',
  'secret',
  'token',
  'bearer',
  'api_key',
  'private_key',
  'access_token',
  'refresh_token',
  'canary',
  'prompt',
  'system_prompt',
  'traceback',
]);

const FORBIDDEN_KEY_SUBSTRINGS = [
  'password',
  'passwd',
  'secret',
  'bearer',
  'api_key',
  'private_key',
  'access_token',
  'refresh_token',
  'authorization',
  'cookie',
  'credential',
  'raw_content',
  'provider_payload',
  'system_prompt',
  'traceback',
  'canary',
] as const;

function isPlainOrNullRecord(value: unknown): value is Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function readOwnDataValue(target: object, key: string): unknown {
  const descriptor = Object.getOwnPropertyDescriptor(target, key);
  if (!descriptor || !hasOwnProp.call(descriptor, 'value')) {
    throw new Error('Missing or accessor property');
  }
  return descriptor.value;
}

function inspectRecordKeys(
  value: unknown,
  allowedKeys: ReadonlySet<string>,
  requiredKeys?: readonly string[],
): { record: Record<string, unknown>; keys: string[] } {
  if (!isPlainOrNullRecord(value)) {
    throw new Error('Expected plain record');
  }
  const ownKeys = Reflect.ownKeys(value);
  const keys: string[] = [];
  const seen = new Set<string>();
  for (const key of ownKeys) {
    if (typeof key !== 'string' || !allowedKeys.has(key) || seen.has(key)) {
      throw new Error('Unexpected key');
    }
    seen.add(key);
    keys.push(key);
  }
  if (requiredKeys) {
    for (const req of requiredKeys) {
      if (!seen.has(req)) {
        throw new Error('Missing required key');
      }
    }
  }
  return { record: value, keys };
}

function validateDenseArray(value: unknown, min: number, max: number): unknown[] {
  if (!Array.isArray(value) || Object.getPrototypeOf(value) !== Array.prototype) {
    throw new Error('Expected standard array');
  }
  const len = readOwnDataValue(value, 'length');
  if (typeof len !== 'number' || !Number.isInteger(len) || len < min || len > max) {
    throw new Error('Array length out of bounds');
  }
  const ownKeys = new Set(Reflect.ownKeys(value));
  if (ownKeys.size !== len + 1 || !ownKeys.has('length')) {
    throw new Error('Sparse or polluted array');
  }
  const items: unknown[] = [];
  for (let i = 0; i < len; i += 1) {
    const indexKey = String(i);
    if (!ownKeys.has(indexKey)) {
      throw new Error('Missing array index');
    }
    items.push(readOwnDataValue(value, indexKey));
  }
  return items;
}

function isCanonicalUuid(value: unknown): value is string {
  return typeof value === 'string' && value.length === 36 && UUID_REGEX.test(value);
}

function isSafeBoundedInteger(value: unknown, min: number, max: number): value is number {
  return (
    typeof value === 'number' &&
    Number.isSafeInteger(value) &&
    value >= min &&
    value <= max
  );
}

function isSafeText(
  value: unknown,
  minCodePoints: number,
  maxCodePoints: number,
  options?: { allowNewlines?: boolean; checkLeakMarkers?: boolean },
): value is string {
  if (typeof value !== 'string') return false;
  const allowNewlines = options?.allowNewlines ?? false;
  let codePoints = 0;
  for (const ch of value) {
    codePoints += 1;
    if (codePoints > maxCodePoints) return false;
    const cp = ch.codePointAt(0)!;
    if (cp === 0 || cp === 0x7f) return false;
    if (cp < 0x20) {
      if (allowNewlines && (cp === 0x09 || cp === 0x0a || cp === 0x0d)) continue;
      return false;
    }
  }
  if (codePoints < minCodePoints) return false;
  if (options?.checkLeakMarkers) {
    const lower = value.toLowerCase();
    if (
      lower.includes('bearer ') ||
      /eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/.test(value) ||
      lower.includes('traceback (')
    ) {
      return false;
    }
  }
  return true;
}

function isValidTimestamp(value: unknown): value is string {
  if (!isSafeText(value, 10, 64)) return false;
  return Number.isFinite(Date.parse(value));
}

function isSafeMetadataKey(key: string): boolean {
  if (!isSafeText(key, 1, 64)) return false;
  const lower = key.trim().toLowerCase();
  if (FORBIDDEN_KEY_NAMES.has(lower)) return false;
  for (const sub of FORBIDDEN_KEY_SUBSTRINGS) {
    if (lower.includes(sub)) return false;
  }
  return true;
}

function validatePathJobId(jobId: unknown): string {
  if (!isCanonicalUuid(jobId)) {
    throw new ApiTransportError('configuration');
  }
  return jobId;
}

function buildJobSubPath(template: string, jobId: string): string {
  return template.replace('{job_id}', jobId);
}

function validateCreateRequest(request: unknown): CreatePlanningJobRequest {
  try {
    const allowed = new Set([
      'job_id',
      'max_requested_output_tokens',
      'max_turns',
      'planning_metadata',
      'target_concept_id',
      'target_concept_key',
      'target_concept_title',
      'topic',
    ]);
    const { record } = inspectRecordKeys(request, allowed, ['topic']);
    const topic = readOwnDataValue(record, 'topic');
    if (typeof topic !== 'string' || !isSafeText(topic, 3, 512, { checkLeakMarkers: true })) {
      throw new Error('Invalid topic');
    }
    const out: Record<string, unknown> = { topic };
    const jobId = hasOwnProp.call(record, 'job_id')
      ? readOwnDataValue(record, 'job_id')
      : undefined;
    if (jobId !== undefined) {
      if (jobId !== null && !isCanonicalUuid(jobId)) throw new Error('Invalid job id');
      out.job_id = jobId;
    }
    for (const key of ['target_concept_id'] as const) {
      const value = hasOwnProp.call(record, key)
        ? readOwnDataValue(record, key)
        : undefined;
      if (value !== undefined) {
        if (value !== null && !isCanonicalUuid(value)) throw new Error(`Invalid ${key}`);
        out[key] = value;
      }
    }
    for (const key of ['target_concept_key', 'target_concept_title'] as const) {
      const value = hasOwnProp.call(record, key)
        ? readOwnDataValue(record, key)
        : undefined;
      if (value !== undefined) {
        if (value !== null && !isSafeText(value, 1, 512, { checkLeakMarkers: true })) {
          throw new Error(`Invalid ${key}`);
        }
        out[key] = value;
      }
    }
    for (const key of ['max_turns', 'max_requested_output_tokens'] as const) {
      const value = hasOwnProp.call(record, key)
        ? readOwnDataValue(record, key)
        : undefined;
      if (value !== undefined) {
        if (value !== null && !isSafeBoundedInteger(value, 1, 10_000_000)) {
          throw new Error(`Invalid ${key}`);
        }
        out[key] = value;
      }
    }
    const metadata = hasOwnProp.call(record, 'planning_metadata')
      ? readOwnDataValue(record, 'planning_metadata')
      : undefined;
    if (metadata !== undefined) {
      if (metadata !== null) {
        const validated = validateMetadataValue(metadata, 0, true);
        if (typeof validated !== 'object' || Array.isArray(validated)) {
          throw new Error('Invalid planning metadata');
        }
        out.planning_metadata = validated;
      } else {
        out.planning_metadata = null;
      }
    }
    return out as CreatePlanningJobRequest;
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function validateCreationResult(raw: unknown): PlanningJobCreationResult {
  try {
    if (!isPlainOrNullRecord(raw)) throw new Error('Invalid creation result');
    const ownKeys = Reflect.ownKeys(raw);
    if (ownKeys.length === 1 && ownKeys[0] === 'status') {
      const status = readOwnDataValue(raw, 'status');
      if (typeof status !== 'string' || !VALID_STATUSES.has(status as PlanningJobStatus)) {
        throw new Error('Invalid status');
      }
      return { status: status as PlanningJobStatus };
    }
    const validatedJob = validatePlanningJobRecord(raw);
    return { status: validatedJob.status, job_id: validatedJob.job_id };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

function validateListQuery(query: unknown): {
  path: string;
  effectiveLimit: number;
} {
  try {
    if (query === undefined) {
      return { path: PATH_PLANNING_JOBS, effectiveLimit: DEFAULT_PAGE_LIMIT };
    }
    const { record, keys } = inspectRecordKeys(query, LIST_QUERY_KEYS);
    let limit: number | undefined;
    let cursor: string | undefined;
    let status: PlanningJobStatus | undefined;
    let stage: PlanningStage | undefined;

    for (const key of keys) {
      const val = readOwnDataValue(record, key);
      if (val === undefined) continue;
      if (key === 'limit') {
        if (!isSafeBoundedInteger(val, 1, MAX_PAGE_LIMIT)) throw new Error('Invalid limit');
        limit = val;
      } else if (key === 'cursor') {
        if (typeof val !== 'string' || val.length !== 25 || !JOB_CURSOR_REGEX.test(val)) {
          throw new Error('Invalid cursor');
        }
        cursor = val;
      } else if (key === 'status') {
        if (typeof val !== 'string' || !VALID_STATUSES.has(val as PlanningJobStatus)) {
          throw new Error('Invalid status');
        }
        status = val as PlanningJobStatus;
      } else if (key === 'stage') {
        if (typeof val !== 'string' || !VALID_STAGES.has(val as PlanningStage)) {
          throw new Error('Invalid stage');
        }
        stage = val as PlanningStage;
      }
    }

    const params: string[] = [];
    if (limit !== undefined) params.push(`limit=${limit}`);
    if (cursor !== undefined) params.push(`cursor=${cursor}`);
    if (status !== undefined) params.push(`status=${status}`);
    if (stage !== undefined) params.push(`stage=${stage}`);

    const queryString = params.join('&');
    if (queryString.length > MAX_QUERY_STRING_LENGTH) {
      throw new Error('Query too long');
    }

    return {
      path: queryString.length > 0 ? `${PATH_PLANNING_JOBS}?${queryString}` : PATH_PLANNING_JOBS,
      effectiveLimit: limit ?? DEFAULT_PAGE_LIMIT,
    };
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function validateEventsQuery(
  jobId: string,
  query: unknown,
): {
  path: string;
  effectiveLimit: number;
  afterSequence: number | undefined;
} {
  try {
    const basePath = buildJobSubPath(PATH_EVENTS_TEMPLATE, jobId);
    if (query === undefined) {
      return { path: basePath, effectiveLimit: DEFAULT_PAGE_LIMIT, afterSequence: undefined };
    }
    const { record, keys } = inspectRecordKeys(query, EVENT_QUERY_KEYS);
    let limit: number | undefined;
    let cursor: string | undefined;
    let afterSequence: number | undefined;
    let stage: PlanningStage | undefined;
    let status: PlanningJobStatus | undefined;

    for (const key of keys) {
      const val = readOwnDataValue(record, key);
      if (val === undefined) continue;
      if (key === 'limit') {
        if (!isSafeBoundedInteger(val, 1, MAX_PAGE_LIMIT)) throw new Error('Invalid limit');
        limit = val;
      } else if (key === 'cursor') {
        if (typeof val !== 'string' || val.length !== 14 || !EVENT_CURSOR_REGEX.test(val)) {
          throw new Error('Invalid event cursor');
        }
        cursor = val;
      } else if (key === 'after_sequence') {
        if (!isSafeBoundedInteger(val, 0, Number.MAX_SAFE_INTEGER)) {
          throw new Error('Invalid after_sequence');
        }
        afterSequence = val;
      } else if (key === 'stage') {
        if (typeof val !== 'string' || !VALID_STAGES.has(val as PlanningStage)) {
          throw new Error('Invalid stage');
        }
        stage = val as PlanningStage;
      } else if (key === 'status') {
        if (typeof val !== 'string' || !VALID_STATUSES.has(val as PlanningJobStatus)) {
          throw new Error('Invalid status');
        }
        status = val as PlanningJobStatus;
      }
    }

    if (cursor !== undefined && afterSequence !== undefined) {
      throw new Error('cursor and after_sequence are mutually exclusive');
    }

    const params: string[] = [];
    if (limit !== undefined) params.push(`limit=${limit}`);
    if (cursor !== undefined) params.push(`cursor=${cursor}`);
    if (afterSequence !== undefined) params.push(`after_sequence=${afterSequence}`);
    if (stage !== undefined) params.push(`stage=${stage}`);
    if (status !== undefined) params.push(`status=${status}`);

    const queryString = params.join('&');
    if (queryString.length > MAX_QUERY_STRING_LENGTH) {
      throw new Error('Query too long');
    }

    return {
      path: queryString.length > 0 ? `${basePath}?${queryString}` : basePath,
      effectiveLimit: limit ?? DEFAULT_PAGE_LIMIT,
      afterSequence,
    };
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function validateProgressRecord(raw: unknown, requireAllNumeric: boolean): PlanningJobProgress {
  const { record, keys } = inspectRecordKeys(
    raw,
    PROGRESS_ALLOWED_KEYS,
    requireAllNumeric ? PROGRESS_REQUIRED_KEYS : undefined,
  );
  const keySet = new Set(keys);

  const out: Record<string, number | string | null> = {};
  for (const countKey of PROGRESS_COUNT_KEYS) {
    if (!keySet.has(countKey)) continue;
    const val = readOwnDataValue(record, countKey);
    if (!isSafeBoundedInteger(val, 0, MAX_COUNT)) {
      throw new Error('Invalid progress counter');
    }
    out[countKey] = val;
  }

  for (const pctKey of PROGRESS_PERCENT_KEYS) {
    if (!keySet.has(pctKey)) continue;
    const val = readOwnDataValue(record, pctKey);
    if (!isSafeBoundedInteger(val, 0, 100)) {
      throw new Error('Invalid progress percent');
    }
    out[pctKey] = val;
  }

  if (keySet.has('stop_reason')) {
    const stopReason = readOwnDataValue(record, 'stop_reason');
    if (stopReason === null) {
      out.stop_reason = null;
    } else if (isSafeText(stopReason, 1, 64, { checkLeakMarkers: true })) {
      out.stop_reason = stopReason;
    } else if (requireAllNumeric || stopReason !== undefined) {
      throw new Error('Invalid progress stop_reason');
    }
  } else if (requireAllNumeric) {
    out.stop_reason = null;
  }

  return out as unknown as PlanningJobProgress;
}

function validatePauseOrCancelBody(
  rawBody: unknown,
): PausePlanningJobRequest | CancelPlanningJobRequest | null | undefined {
  try {
    if (rawBody === undefined) return undefined;
    if (rawBody === null) return null;

    const { record, keys } = inspectRecordKeys(rawBody, PAUSE_CANCEL_BODY_KEYS);
    const out: { expected_version?: number | null; reason?: string | null } = {};

    for (const key of keys) {
      const val = readOwnDataValue(record, key);
      if (val === undefined) continue;
      if (key === 'expected_version') {
        if (val !== null && !isSafeBoundedInteger(val, 1, Number.MAX_SAFE_INTEGER)) {
          throw new Error('Invalid expected_version');
        }
        out.expected_version = val;
      } else if (key === 'reason') {
        if (val !== null && !isSafeText(val, 0, 64)) {
          throw new Error('Invalid reason');
        }
        out.reason = val;
      }
    }

    return out;
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function validateResumeBody(rawBody: unknown): ResumePlanningJobRequest | null | undefined {
  try {
    if (rawBody === undefined) return undefined;
    if (rawBody === null) return null;

    const { record, keys } = inspectRecordKeys(rawBody, RESUME_BODY_KEYS);
    const out: ResumePlanningJobRequest = {};

    for (const key of keys) {
      const val = readOwnDataValue(record, key);
      if (val === undefined) continue;
      if (key === 'expected_version') {
        if (val !== null && !isSafeBoundedInteger(val, 1, Number.MAX_SAFE_INTEGER)) {
          throw new Error('Invalid expected_version');
        }
        out.expected_version = val;
      } else if (key === 'progress') {
        if (val === null) {
          out.progress = null;
        } else {
          out.progress = validateProgressRecord(val, false) as unknown as {
            [key: string]: unknown;
          };
        }
      }
    }

    return out;
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function validateOptionalSafeTextField(
  record: Record<string, unknown>,
  keySet: ReadonlySet<string>,
  key: string,
  minLen: number,
  maxLen: number,
): string | null {
  if (!keySet.has(key)) return null;
  const val = readOwnDataValue(record, key);
  if (val === null) return null;
  if (!isSafeText(val, minLen, maxLen, { checkLeakMarkers: true })) {
    throw new Error(`Invalid optional text field: ${key}`);
  }
  return val;
}

function validateProbeRecord(raw: unknown): PlanningJobProbe {
  const { record, keys } = inspectRecordKeys(raw, PROBE_ALLOWED_KEYS, PROBE_REQUIRED_KEYS);
  const keySet = new Set(keys);

  const probeId = readOwnDataValue(record, 'probe_id');
  const nodeId = readOwnDataValue(record, 'node_id');
  const format = readOwnDataValue(record, 'format');
  const requiresReasoning = readOwnDataValue(record, 'requires_reasoning');

  if (!isSafeText(probeId, 1, 64, { checkLeakMarkers: true })) {
    throw new Error('Invalid probe_id');
  }
  if (!isCanonicalUuid(nodeId)) {
    throw new Error('Invalid probe node_id');
  }
  if (!isSafeText(format, 1, 64, { checkLeakMarkers: true })) {
    throw new Error('Invalid probe format');
  }
  if (typeof requiresReasoning !== 'boolean') {
    throw new Error('Invalid requires_reasoning');
  }
  const targetDimension = validateOptionalSafeTextField(
    record,
    keySet,
    'target_dimension',
    1,
    64,
  );

  return {
    probe_id: probeId,
    node_id: nodeId,
    format,
    requires_reasoning: requiresReasoning,
    target_dimension: targetDimension,
  };
}

function validateEventPayloadMetadata(
  raw: unknown,
): { [key: string]: string | number | boolean } {
  if (!isPlainOrNullRecord(raw)) throw new Error('Invalid event metadata');
  const ownKeys = Reflect.ownKeys(raw);
  if (ownKeys.length > MAX_METADATA_ENTRIES) throw new Error('Metadata oversized');

  const out: { [key: string]: string | number | boolean } = {};
  for (const key of ownKeys) {
    if (typeof key !== 'string' || !isSafeMetadataKey(key)) {
      throw new Error('Unsafe metadata key');
    }
    const val = readOwnDataValue(raw, key);
    if (typeof val === 'boolean') {
      out[key] = val;
    } else if (typeof val === 'number') {
      if (!Number.isFinite(val)) throw new Error('Non-finite metadata number');
      out[key] = val;
    } else if (typeof val === 'string') {
      if (!isSafeText(val, 0, 256, { checkLeakMarkers: true })) {
        throw new Error('Unsafe metadata string');
      }
      out[key] = val;
    } else {
      throw new Error('Invalid metadata value type');
    }
  }
  return out;
}

function validateMetadataValue(
  value: unknown,
  depth: number,
  permissive = false,
): PlanningMetadataValue {
  if (depth > MAX_METADATA_DEPTH) {
    throw new Error('Metadata too deep');
  }
  if (value === null || typeof value === 'boolean') {
    return value;
  }
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) throw new Error('Non-finite metadata number');
    return value;
  }
  if (typeof value === 'string') {
    if (!isSafeText(value, 0, permissive ? MAX_METADATA_STRING_LENGTH : 256, { checkLeakMarkers: true })) {
      throw new Error('Unsafe metadata string');
    }
    return value;
  }
  if (Array.isArray(value)) {
    const items = validateDenseArray(value, 0, MAX_METADATA_ENTRIES);
    return items.map((item) => validateMetadataValue(item, depth + 1, permissive));
  }
  if (isPlainOrNullRecord(value)) {
    const ownKeys = Reflect.ownKeys(value);
    if (ownKeys.length > MAX_METADATA_ENTRIES) {
      throw new Error('Metadata map oversized');
    }
    const out: Record<string, PlanningMetadataValue> = {};
    for (const key of ownKeys) {
      if (
        typeof key !== 'string' ||
        (permissive
          ? !isSafeMetadataKey(key)
          : !isSafeText(key, 1, 256, { checkLeakMarkers: true }))
      ) {
        throw new Error('Unsafe metadata key');
      }
      out[key] = validateMetadataValue(readOwnDataValue(value, key), depth + 1, permissive);
    }
    return out;
  }
  throw new Error('Unsupported metadata value');
}

function validateOptionalMetadataMap(
  record: Record<string, unknown>,
  keySet: ReadonlySet<string>,
  key: string,
  permissive = false,
): { [key: string]: PlanningMetadataValue } | null {
  if (!keySet.has(key)) return null;
  const raw = readOwnDataValue(record, key);
  if (raw === null) return null;
  if (!isPlainOrNullRecord(raw)) throw new Error(`Invalid ${key}`);
  const ownKeys = Reflect.ownKeys(raw);
  if (ownKeys.length > MAX_METADATA_ENTRIES) {
    throw new Error(`${key} oversized`);
  }
  const out: { [key: string]: PlanningMetadataValue } = {};
  for (const entryKey of ownKeys) {
    if (
      typeof entryKey !== 'string' ||
      (permissive
        ? !isSafeMetadataKey(entryKey)
        : !isSafeText(entryKey, 1, 256, { checkLeakMarkers: true }))
    ) {
      throw new Error(`Unsafe key in ${key}`);
    }
    out[entryKey] = validateMetadataValue(readOwnDataValue(raw, entryKey), 1, permissive);
  }
  return out;
}

function validateEventPayload(raw: unknown): PlanningJobEventPayload {
  const { record, keys } = inspectRecordKeys(
    raw,
    EVENT_PAYLOAD_ALLOWED_KEYS,
    EVENT_PAYLOAD_REQUIRED_KEYS,
  );
  const keySet = new Set(keys);

  const stage = readOwnDataValue(record, 'stage');
  const status = readOwnDataValue(record, 'status');
  if (typeof stage !== 'string' || !VALID_STAGES.has(stage as PlanningStage)) {
    throw new Error('Invalid payload stage');
  }
  if (typeof status !== 'string' || !VALID_STATUSES.has(status as PlanningJobStatus)) {
    throw new Error('Invalid payload status');
  }

  const progress = validateProgressRecord(readOwnDataValue(record, 'progress'), true);
  const rawProbes = validateDenseArray(
    readOwnDataValue(record, 'pending_probes'),
    0,
    MAX_PROBES_PER_PAYLOAD,
  );
  const pendingProbes = rawProbes.map(validateProbeRecord);
  const metadata = validateEventPayloadMetadata(readOwnDataValue(record, 'metadata'));
  const stopReason = validateOptionalSafeTextField(record, keySet, 'stop_reason', 1, 64);
  const errorCode = validateOptionalSafeTextField(record, keySet, 'error_code', 1, 64);
  const errorMessage = validateOptionalSafeTextField(record, keySet, 'error_message', 0, 256);

  return {
    stage: stage as PlanningStage,
    status: status as PlanningJobStatus,
    progress,
    stop_reason: stopReason,
    error_code: errorCode,
    error_message: errorMessage,
    pending_probes: pendingProbes,
    metadata,
  };
}

function validateEventRecord<WithOwner extends boolean>(
  raw: unknown,
  options: {
    expectedJobId: string;
    expectedOwnerId?: string;
    includeOwnerId: WithOwner;
  },
): WithOwner extends true ? PlanningJobCheckpointEvent : PlanningJobEvent {
  const allowedKeys = options.includeOwnerId ? CHECKPOINT_EVENT_ALLOWED_KEYS : EVENT_ALLOWED_KEYS;
  const requiredKeys = Array.from(allowedKeys);
  const { record } = inspectRecordKeys(raw, allowedKeys, requiredKeys);

  const eventId = readOwnDataValue(record, 'event_id');
  const jobId = readOwnDataValue(record, 'job_id');
  const sequenceNumber = readOwnDataValue(record, 'sequence_number');
  const stage = readOwnDataValue(record, 'stage');
  const eventKind = readOwnDataValue(record, 'event_kind');
  const status = readOwnDataValue(record, 'status');
  const createdAtUtc = readOwnDataValue(record, 'created_at_utc');
  const schemaVersion = readOwnDataValue(record, 'schema_version');

  if (!isCanonicalUuid(eventId)) throw new Error('Invalid event_id');
  if (!isCanonicalUuid(jobId) || jobId !== options.expectedJobId) {
    throw new Error('Invalid or mismatched event job_id');
  }
  if (!isSafeBoundedInteger(sequenceNumber, 1, Number.MAX_SAFE_INTEGER)) {
    throw new Error('Invalid sequence_number');
  }
  if (typeof stage !== 'string' || !VALID_STAGES.has(stage as PlanningStage)) {
    throw new Error('Invalid event stage');
  }
  if (typeof eventKind !== 'string' || !VALID_EVENT_KINDS.has(eventKind as PlanningJobEventKind)) {
    throw new Error('Invalid event_kind');
  }
  if (typeof status !== 'string' || !VALID_STATUSES.has(status as PlanningJobStatus)) {
    throw new Error('Invalid event status');
  }
  if (!isValidTimestamp(createdAtUtc)) {
    throw new Error('Invalid created_at_utc');
  }
  if (schemaVersion !== EXPECTED_SCHEMA_VERSION) {
    throw new Error('Invalid event schema_version');
  }

  const payload = validateEventPayload(readOwnDataValue(record, 'payload'));
  if (payload.stage !== stage || payload.status !== status) {
    throw new Error('Event envelope/payload mismatch');
  }

  const baseEvent: PlanningJobEvent = {
    event_id: eventId,
    job_id: jobId,
    sequence_number: sequenceNumber,
    stage: stage as PlanningStage,
    event_kind: eventKind as PlanningJobEventKind,
    status: status as PlanningJobStatus,
    payload,
    created_at_utc: createdAtUtc,
    schema_version: schemaVersion,
  };

  if (options.includeOwnerId) {
    const ownerId = readOwnDataValue(record, 'owner_id');
    if (
      !isCanonicalUuid(ownerId) ||
      (options.expectedOwnerId !== undefined && ownerId !== options.expectedOwnerId)
    ) {
      throw new Error('Invalid checkpoint event owner_id');
    }
    return {
      ...baseEvent,
      owner_id: ownerId,
    } as WithOwner extends true ? PlanningJobCheckpointEvent : PlanningJobEvent;
  }

  return baseEvent as WithOwner extends true ? PlanningJobCheckpointEvent : PlanningJobEvent;
}

function validateCheckpointPayload(
  raw: unknown,
  expectedJobId: string,
): PlanningJobCheckpointPayload {
  const requiredKeys = Array.from(CHECKPOINT_ALLOWED_KEYS);
  const { record } = inspectRecordKeys(raw, CHECKPOINT_ALLOWED_KEYS, requiredKeys);
  const keySet = new Set(requiredKeys);

  const checkpointId = readOwnDataValue(record, 'checkpoint_id');
  const jobId = readOwnDataValue(record, 'job_id');
  const ownerId = readOwnDataValue(record, 'owner_id');
  const topic = readOwnDataValue(record, 'topic');
  const status = readOwnDataValue(record, 'status');
  const currentStage = readOwnDataValue(record, 'current_stage');
  const createdAtUtc = readOwnDataValue(record, 'created_at_utc');
  const schemaVersion = readOwnDataValue(record, 'schema_version');

  if (!isCanonicalUuid(checkpointId)) throw new Error('Invalid checkpoint_id');
  if (!isCanonicalUuid(jobId) || jobId !== expectedJobId) {
    throw new Error('Invalid or mismatched checkpoint job_id');
  }
  if (!isCanonicalUuid(ownerId)) throw new Error('Invalid checkpoint owner_id');
  if (!isSafeText(topic, 1, 512, { checkLeakMarkers: true })) {
    throw new Error('Invalid checkpoint topic');
  }
  if (typeof status !== 'string' || !VALID_STATUSES.has(status as PlanningJobStatus)) {
    throw new Error('Invalid checkpoint status');
  }
  if (typeof currentStage !== 'string' || !VALID_STAGES.has(currentStage as PlanningStage)) {
    throw new Error('Invalid checkpoint current_stage');
  }
  if (!isValidTimestamp(createdAtUtc)) {
    throw new Error('Invalid checkpoint created_at_utc');
  }
  if (schemaVersion !== EXPECTED_SCHEMA_VERSION) {
    throw new Error('Invalid checkpoint schema_version');
  }

  const rawCheckpointIds = validateDenseArray(
    readOwnDataValue(record, 'checkpoint_ids'),
    0,
    MAX_CHECKPOINT_IDS,
  );
  const seenCheckpointIds = new Set<string>();
  const checkpointIds: string[] = [];
  for (const cid of rawCheckpointIds) {
    if (!isCanonicalUuid(cid) || seenCheckpointIds.has(cid)) {
      throw new Error('Invalid or duplicate checkpoint_ids entry');
    }
    seenCheckpointIds.add(cid);
    checkpointIds.push(cid);
  }

  const rawEvents = validateDenseArray(
    readOwnDataValue(record, 'events'),
    0,
    MAX_CHECKPOINT_EVENTS,
  );
  const seenEventIds = new Set<string>();
  const events: PlanningJobCheckpointEvent[] = [];
  let prevSeq = 0;
  for (const rawEv of rawEvents) {
    const ev = validateEventRecord(rawEv, {
      expectedJobId: jobId,
      expectedOwnerId: ownerId,
      includeOwnerId: true,
    });
    if (seenEventIds.has(ev.event_id) || ev.sequence_number <= prevSeq) {
      throw new Error('Duplicate or out-of-order checkpoint event');
    }
    seenEventIds.add(ev.event_id);
    prevSeq = ev.sequence_number;
    events.push(ev);
  }

  const rawPendingProbes = validateDenseArray(
    readOwnDataValue(record, 'pending_probes'),
    0,
    MAX_PROBES_PER_PAYLOAD,
  );
  const pendingProbes = rawPendingProbes.map(validateProbeRecord);
  const progress = validateProgressRecord(readOwnDataValue(record, 'progress'), true);

  const rawTargetConceptId = readOwnDataValue(record, 'target_concept_id');
  let targetConceptId: string | null;
  if (rawTargetConceptId === null) {
    targetConceptId = null;
  } else if (isCanonicalUuid(rawTargetConceptId)) {
    targetConceptId = rawTargetConceptId;
  } else {
    throw new Error('Invalid checkpoint target_concept_id');
  }

  return {
    checkpoint_id: checkpointId,
    checkpoint_ids: checkpointIds,
    created_at_utc: createdAtUtc,
    current_stage: currentStage as PlanningStage,
    error_code: validateOptionalSafeTextField(record, keySet, 'error_code', 1, 64),
    error_message: validateOptionalSafeTextField(record, keySet, 'error_message', 0, 256),
    events,
    job_id: jobId,
    owner_id: ownerId,
    pending_probes: pendingProbes,
    progress,
    schema_version: schemaVersion,
    status: status as PlanningJobStatus,
    stop_reason: validateOptionalSafeTextField(record, keySet, 'stop_reason', 1, 64),
    target_concept_id: targetConceptId,
    target_concept_key: validateOptionalSafeTextField(record, keySet, 'target_concept_key', 1, 128),
    target_concept_title: validateOptionalSafeTextField(
      record,
      keySet,
      'target_concept_title',
      1,
      256,
    ),
    topic,
  };
}

function validateOptionalCheckpoint(
  record: Record<string, unknown>,
  keySet: ReadonlySet<string>,
  key: 'checkpoint' | 'checkpoint_data',
  expectedJobId: string,
): PlanningJobCheckpointPayload | null {
  if (!keySet.has(key)) return null;
  const raw = readOwnDataValue(record, key);
  if (raw === null) return null;
  return validateCheckpointPayload(raw, expectedJobId);
}

function validatePlanningJobRecord(raw: unknown, expectedJobId?: string): PlanningJob {
  const { record, keys } = inspectRecordKeys(raw, JOB_ALLOWED_KEYS, JOB_REQUIRED_KEYS);
  const keySet = new Set(keys);

  const id = readOwnDataValue(record, 'id');
  const jobId = readOwnDataValue(record, 'job_id');
  const status = readOwnDataValue(record, 'status');
  const currentStage = readOwnDataValue(record, 'current_stage');
  const topic = readOwnDataValue(record, 'topic');
  const version = readOwnDataValue(record, 'version');
  const schemaVersion = readOwnDataValue(record, 'schema_version');
  const createdAt = readOwnDataValue(record, 'created_at');
  const updatedAt = readOwnDataValue(record, 'updated_at');

  if (!isCanonicalUuid(id)) throw new Error('Invalid id');
  if (!isCanonicalUuid(jobId)) throw new Error('Invalid job_id');
  if (expectedJobId !== undefined && jobId !== expectedJobId) {
    throw new Error('Mismatched job_id');
  }
  if (typeof status !== 'string' || !VALID_STATUSES.has(status as PlanningJobStatus)) {
    throw new Error('Invalid status');
  }
  if (typeof currentStage !== 'string' || !VALID_STAGES.has(currentStage as PlanningStage)) {
    throw new Error('Invalid current_stage');
  }
  if (!isSafeText(topic, 1, 512, { checkLeakMarkers: true })) {
    throw new Error('Invalid topic');
  }
  if (!isSafeBoundedInteger(version, 1, Number.MAX_SAFE_INTEGER)) {
    throw new Error('Invalid version');
  }
  if (schemaVersion !== EXPECTED_SCHEMA_VERSION) {
    throw new Error('Invalid schema_version');
  }
  if (!isValidTimestamp(createdAt) || !isValidTimestamp(updatedAt)) {
    throw new Error('Invalid timestamp');
  }

  const progress = validateProgressRecord(readOwnDataValue(record, 'progress'), true);
  const checkpoint = validateOptionalCheckpoint(record, keySet, 'checkpoint', jobId);
  const checkpointData = validateOptionalCheckpoint(record, keySet, 'checkpoint_data', jobId);
  const metadata = validateOptionalMetadataMap(record, keySet, 'metadata');
  const planningMetadata = validateOptionalMetadataMap(
    record,
    keySet,
    'planning_metadata',
    true,
  );

  let targetConceptId: string | null = null;
  if (keySet.has('target_concept_id')) {
    const rawTargetId = readOwnDataValue(record, 'target_concept_id');
    if (rawTargetId !== null) {
      if (!isCanonicalUuid(rawTargetId)) throw new Error('Invalid target_concept_id');
      targetConceptId = rawTargetId;
    }
  }

  return {
    id,
    job_id: jobId,
    status: status as PlanningJobStatus,
    current_stage: currentStage as PlanningStage,
    topic,
    target_concept_id: targetConceptId,
    target_concept_key: validateOptionalSafeTextField(record, keySet, 'target_concept_key', 1, 128),
    target_concept_title: validateOptionalSafeTextField(
      record,
      keySet,
      'target_concept_title',
      1,
      256,
    ),
    progress,
    checkpoint_data: checkpointData,
    checkpoint,
    planning_metadata: planningMetadata,
    metadata,
    stop_reason: validateOptionalSafeTextField(record, keySet, 'stop_reason', 1, 64),
    error_code: validateOptionalSafeTextField(record, keySet, 'error_code', 1, 64),
    error_message: validateOptionalSafeTextField(record, keySet, 'error_message', 0, 256),
    version,
    schema_version: schemaVersion,
    created_at: createdAt,
    updated_at: updatedAt,
  };
}

function validatePlanningJobResponse(raw: unknown, expectedJobId?: string): PlanningJob {
  try {
    return validatePlanningJobRecord(raw, expectedJobId);
  } catch {
    throw new ApiTransportError('protocol');
  }
}

function validatePlanningJobPage(raw: unknown, effectiveLimit: number): PlanningJobPage {
  try {
    const { record, keys } = inspectRecordKeys(raw, PAGE_ALLOWED_KEYS, ['items']);
    const keySet = new Set(keys);

    let nextCursor: string | null = null;
    if (keySet.has('next_cursor')) {
      const rawNextCursor = readOwnDataValue(record, 'next_cursor');
      if (rawNextCursor !== null) {
        if (
          typeof rawNextCursor !== 'string' ||
          rawNextCursor.length !== 25 ||
          !JOB_CURSOR_REGEX.test(rawNextCursor)
        ) {
          throw new Error('Invalid next_cursor');
        }
        nextCursor = rawNextCursor;
      }
    }

    const rawItems = validateDenseArray(readOwnDataValue(record, 'items'), 0, effectiveLimit);
    const items = rawItems.map((item) => validatePlanningJobRecord(item));

    return {
      items,
      next_cursor: nextCursor,
    };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

function validatePlanningJobEventPage(
  raw: unknown,
  expectedJobId: string,
  effectiveLimit: number,
  afterSequence: number | undefined,
): PlanningJobEventPage {
  try {
    const { record, keys } = inspectRecordKeys(raw, PAGE_ALLOWED_KEYS, ['items']);
    const keySet = new Set(keys);

    let nextCursor: string | null = null;
    if (keySet.has('next_cursor')) {
      const rawNextCursor = readOwnDataValue(record, 'next_cursor');
      if (rawNextCursor !== null) {
        if (
          typeof rawNextCursor !== 'string' ||
          rawNextCursor.length !== 14 ||
          !EVENT_CURSOR_REGEX.test(rawNextCursor)
        ) {
          throw new Error('Invalid event next_cursor');
        }
        nextCursor = rawNextCursor;
      }
    }

    const rawItems = validateDenseArray(readOwnDataValue(record, 'items'), 0, effectiveLimit);
    const seenEventIds = new Set<string>();
    const items: PlanningJobEvent[] = [];
    let prevSequence = afterSequence ?? 0;

    for (const rawItem of rawItems) {
      const ev = validateEventRecord(rawItem, {
        expectedJobId,
        includeOwnerId: false,
      });
      if (seenEventIds.has(ev.event_id) || ev.sequence_number <= prevSequence) {
        throw new Error('Duplicate or non-ascending event');
      }
      seenEventIds.add(ev.event_id);
      prevSequence = ev.sequence_number;
      items.push(ev);
    }

    return {
      items,
      next_cursor: nextCursor,
    };
  } catch {
    throw new ApiTransportError('protocol');
  }
}

function buildRequestOptions(
  method: 'GET' | 'POST',
  signal?: AbortSignal,
  body?: unknown,
): ApiRequestOptions {
  const options: ApiRequestOptions = {
    method,
    auth: 'required',
  };
  if (body !== undefined) {
    options.body = body;
  }
  if (signal !== undefined) {
    options.signal = signal;
  }
  return options;
}

export function createPlanningJobApi(transport: ApiTransport): PlanningJobApi {
  let request: ApiTransport['request'];
  try {
    if (transport === null || typeof transport !== 'object') {
      throw new ApiTransportError('configuration');
    }
    const method = transport.request;
    if (typeof method !== 'function') throw new ApiTransportError('configuration');
    request = Function.prototype.bind.call(method, transport);
  } catch {
    throw new ApiTransportError('configuration');
  }

  return {
    async createPlanningJob(
      input: CreatePlanningJobInput,
      signal?: AbortSignal,
    ): Promise<PlanningJobCreationResult> {
      const body = validateCreateRequest(input);
      const raw = await request(
        PATH_PLANNING_JOBS,
        buildRequestOptions('POST', signal, body),
      );
      return validateCreationResult(raw);
    },

    async listPlanningJobs(
      query?: ListPlanningJobsQuery,
      signal?: AbortSignal,
    ): Promise<PlanningJobPage> {
      const { path, effectiveLimit } = validateListQuery(query);
      const raw = await request(path, buildRequestOptions('GET', signal));
      return validatePlanningJobPage(raw, effectiveLimit);
    },

    async getPlanningJob(
      jobId: string,
      signal?: AbortSignal,
    ): Promise<PlanningJob> {
      const validatedId = validatePathJobId(jobId);
      const raw = await request(
        buildJobSubPath(PATH_JOB_TEMPLATE, validatedId),
        buildRequestOptions('GET', signal),
      );
      return validatePlanningJobResponse(raw, validatedId);
    },

    async getPlanningJobEvents(
      jobId: string,
      query?: PlanningJobEventsQuery,
      signal?: AbortSignal,
    ): Promise<PlanningJobEventPage> {
      const validatedId = validatePathJobId(jobId);
      const { path, effectiveLimit, afterSequence } = validateEventsQuery(validatedId, query);
      const raw = await request(path, buildRequestOptions('GET', signal));
      return validatePlanningJobEventPage(raw, validatedId, effectiveLimit, afterSequence);
    },

    async pausePlanningJob(
      jobId: string,
      body?: PausePlanningJobRequest | null,
      signal?: AbortSignal,
    ): Promise<PlanningJob> {
      const validatedId = validatePathJobId(jobId);
      const validatedBody = validatePauseOrCancelBody(body);
      const raw = await request(
        buildJobSubPath(PATH_PAUSE_TEMPLATE, validatedId),
        buildRequestOptions('POST', signal, validatedBody),
      );
      return validatePlanningJobResponse(raw, validatedId);
    },

    async resumePlanningJob(
      jobId: string,
      body?: ResumePlanningJobRequest | null,
      signal?: AbortSignal,
    ): Promise<PlanningJob> {
      const validatedId = validatePathJobId(jobId);
      const validatedBody = validateResumeBody(body);
      const raw = await request(
        buildJobSubPath(PATH_RESUME_TEMPLATE, validatedId),
        buildRequestOptions('POST', signal, validatedBody),
      );
      return validatePlanningJobResponse(raw, validatedId);
    },

    async cancelPlanningJob(
      jobId: string,
      body?: CancelPlanningJobRequest | null,
      signal?: AbortSignal,
    ): Promise<PlanningJob> {
      const validatedId = validatePathJobId(jobId);
      const validatedBody = validatePauseOrCancelBody(body);
      const raw = await request(
        buildJobSubPath(PATH_CANCEL_TEMPLATE, validatedId),
        buildRequestOptions('POST', signal, validatedBody),
      );
      return validatePlanningJobResponse(raw, validatedId);
    },
  };
}
