import { ApiTransportError } from './transport';
import type { PlanningJobStatus } from './planningJobs';

export interface PlanningJobStatusReader {
  getPlanningJob(
    jobId: string,
    signal?: AbortSignal,
  ): Promise<{ readonly status: PlanningJobStatus }>;
}

export interface PlanningJobPollingOptions {
  readonly signal?: AbortSignal;
  readonly initialStatus?: PlanningJobStatus;
  readonly initialDelayMs?: number;
  readonly maxDelayMs?: number;
  readonly maxAttempts?: number;
  readonly deadlineMs?: number;
}

export class PlanningJobPollingLimitError extends Error {
  override readonly name = 'PlanningJobPollingLimitError';

  constructor() {
    super('Planning job polling limit reached');
    Object.setPrototypeOf(this, PlanningJobPollingLimitError.prototype);
  }
}

const TERMINAL_STATUSES: ReadonlySet<PlanningJobStatus> = new Set([
  'paused',
  'completed',
  'failed',
  'cancelled',
]);

const DEFAULT_INITIAL_DELAY_MS = 250;
const DEFAULT_MAX_DELAY_MS = 2000;
const DEFAULT_MAX_ATTEMPTS = 12;
const DEFAULT_DEADLINE_MS = 30_000;

function isTerminalStatus(status: PlanningJobStatus): boolean {
  return TERMINAL_STATUSES.has(status);
}

function abortError(): ApiTransportError {
  return new ApiTransportError('aborted');
}

function validateBounds(options: PlanningJobPollingOptions): {
  initialDelayMs: number;
  maxDelayMs: number;
  maxAttempts: number;
  deadlineMs: number;
} {
  const initialDelayMs = options.initialDelayMs ?? DEFAULT_INITIAL_DELAY_MS;
  const maxDelayMs = options.maxDelayMs ?? DEFAULT_MAX_DELAY_MS;
  const maxAttempts = options.maxAttempts ?? DEFAULT_MAX_ATTEMPTS;
  const deadlineMs = options.deadlineMs ?? DEFAULT_DEADLINE_MS;
  if (
    !Number.isSafeInteger(initialDelayMs) ||
    initialDelayMs < 1 ||
    !Number.isSafeInteger(maxDelayMs) ||
    maxDelayMs < initialDelayMs ||
    !Number.isSafeInteger(maxAttempts) ||
    maxAttempts < 1 ||
    !Number.isSafeInteger(deadlineMs) ||
    deadlineMs < 1
  ) {
    throw new ApiTransportError('configuration');
  }
  return { initialDelayMs, maxDelayMs, maxAttempts, deadlineMs };
}

function waitForRetry(delayMs: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) return Promise.reject(abortError());

  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', handleAbort);
      resolve();
    }, delayMs);
    const handleAbort = () => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', handleAbort);
      reject(abortError());
    };
    signal?.addEventListener('abort', handleAbort, { once: true });
    if (signal?.aborted) handleAbort();
  });
}

export async function pollPlanningJobStatus(
  api: PlanningJobStatusReader,
  jobId: string,
  options: PlanningJobPollingOptions = {},
): Promise<PlanningJobStatus> {
  const { initialDelayMs, maxDelayMs, maxAttempts, deadlineMs } = validateBounds(options);
  const { signal, initialStatus } = options;
  if (signal?.aborted) throw abortError();
  if (initialStatus !== undefined && isTerminalStatus(initialStatus)) return initialStatus;

  const startedAt = Date.now();
  let delayMs = initialDelayMs;

  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    if (signal?.aborted) throw abortError();
    if (Date.now() - startedAt >= deadlineMs) throw new PlanningJobPollingLimitError();

    const job = await api.getPlanningJob(jobId, signal);
    if (isTerminalStatus(job.status)) return job.status;

    const remainingMs = deadlineMs - (Date.now() - startedAt);
    if (attempt + 1 >= maxAttempts || remainingMs <= 0) {
      throw new PlanningJobPollingLimitError();
    }

    await waitForRetry(Math.min(delayMs, remainingMs), signal);
    delayMs = Math.min(delayMs * 2, maxDelayMs);
  }

  throw new PlanningJobPollingLimitError();
}
