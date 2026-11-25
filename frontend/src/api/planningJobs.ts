import { ApiTransportError, type ApiTransport, type ApiRequestOptions } from './transport';
import type { paths } from './generated/v1';

type CreatePlanningJobPath = '/api/v1/planning-jobs' & keyof paths;
type CreatePlanningJobPost = paths[CreatePlanningJobPath]['post'];

export type CreatePlanningJobRequest =
  CreatePlanningJobPost['requestBody']['content']['application/json'];
export type CreatePlanningJobInput = Pick<CreatePlanningJobRequest, 'topic'>;
export type PlanningJobResponse =
  CreatePlanningJobPost['responses'][201]['content']['application/json'];
export type PlanningJobStatus = PlanningJobResponse['status'];
export type PlanningJobCreationResult = Pick<PlanningJobResponse, 'status'>;

export interface PlanningJobApi {
  createPlanningJob(
    request: CreatePlanningJobInput,
    signal?: AbortSignal,
  ): Promise<PlanningJobCreationResult>;
}

const PATH_PLANNING_JOBS: CreatePlanningJobPath = '/api/v1/planning-jobs';
const VALID_STATUSES = new Set<PlanningJobStatus>([
  'queued',
  'running',
  'paused',
  'completed',
  'failed',
  'cancelled',
]);
const hasOwnProp = Object.prototype.hasOwnProperty;

function isPlainOrNullRecord(value: unknown): value is Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function readOwnDataValue(target: object, key: string): unknown {
  const descriptor = Object.getOwnPropertyDescriptor(target, key);
  if (!descriptor || !hasOwnProp.call(descriptor, 'value')) {
    throw new ApiTransportError('configuration');
  }
  return descriptor.value;
}

function validateTopic(request: unknown): string {
  try {
    if (!isPlainOrNullRecord(request)) throw new ApiTransportError('configuration');
    const keys = Reflect.ownKeys(request);
    if (keys.length !== 1 || keys[0] !== 'topic') {
      throw new ApiTransportError('configuration');
    }
    const topic = readOwnDataValue(request, 'topic');
    if (typeof topic !== 'string') throw new ApiTransportError('configuration');
    const trimmedTopic = topic.trim();
    const topicLength = Array.from(trimmedTopic).length;
    if (topicLength < 3 || topicLength > 512) {
      throw new ApiTransportError('configuration');
    }
    return trimmedTopic;
  } catch {
    throw new ApiTransportError('configuration');
  }
}

function validateCreationResult(raw: unknown): PlanningJobCreationResult {
  try {
    if (!isPlainOrNullRecord(raw)) throw new ApiTransportError('protocol');
    const status = readOwnDataValue(raw, 'status');
    if (typeof status !== 'string' || !VALID_STATUSES.has(status as PlanningJobStatus)) {
      throw new ApiTransportError('protocol');
    }
    return { status: status as PlanningJobStatus };
  } catch {
    throw new ApiTransportError('protocol');
  }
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
      const topic = validateTopic(input);
      const options: ApiRequestOptions = {
        method: 'POST',
        body: { topic },
        auth: 'required',
      };
      if (signal !== undefined) options.signal = signal;
      const raw = await request(PATH_PLANNING_JOBS, options);
      return validateCreationResult(raw);
    },
  };
}
