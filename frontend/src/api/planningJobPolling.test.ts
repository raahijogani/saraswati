import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiTransportError } from './transport';
import { pollPlanningJobStatus, PlanningJobPollingLimitError } from './planningJobPolling';
import type { PlanningJobStatusReader } from './planningJobPolling';

const jobId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';

afterEach(() => {
  vi.useRealTimers();
});

describe('pollPlanningJobStatus', () => {
  it('returns completed after queued progress with the same job id and signal', async () => {
    vi.useFakeTimers();
    const getPlanningJob = vi.fn<PlanningJobStatusReader['getPlanningJob']>()
      .mockResolvedValueOnce({ status: 'queued' })
      .mockResolvedValueOnce({ status: 'running' })
      .mockResolvedValueOnce({ status: 'completed' });
    const api: PlanningJobStatusReader = { getPlanningJob };
    const controller = new AbortController();
    const result = pollPlanningJobStatus(api, jobId, {
      signal: controller.signal,
      initialDelayMs: 10,
      maxDelayMs: 20,
      maxAttempts: 3,
      deadlineMs: 100,
    });

    await vi.advanceTimersByTimeAsync(10);
    expect(getPlanningJob).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(19);
    expect(getPlanningJob).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1);
    await expect(result).resolves.toBe('completed');
    expect(getPlanningJob).toHaveBeenCalledTimes(3);
    expect(getPlanningJob.mock.calls.map(([id, signal]) => [id, signal])).toEqual([
      [jobId, controller.signal],
      [jobId, controller.signal],
      [jobId, controller.signal],
    ]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each(['paused', 'completed', 'failed', 'cancelled'] as const)(
    'returns terminal %s without polling again',
    async (status) => {
      const getPlanningJob = vi.fn<PlanningJobStatusReader['getPlanningJob']>()
        .mockResolvedValue({ status });
      await expect(
        pollPlanningJobStatus({ getPlanningJob }, jobId, { initialDelayMs: 1 }),
      ).resolves.toBe(status);
      expect(getPlanningJob).toHaveBeenCalledTimes(1);
      expect(getPlanningJob).toHaveBeenCalledWith(jobId, undefined);
    },
  );

  it('returns an already-terminal creation status without dispatching a request', async () => {
    const getPlanningJob = vi.fn<PlanningJobStatusReader['getPlanningJob']>();
    await expect(
      pollPlanningJobStatus({ getPlanningJob }, jobId, { initialStatus: 'paused' }),
    ).resolves.toBe('paused');
    expect(getPlanningJob).not.toHaveBeenCalled();
  });

  it('does not dispatch when already aborted and propagates transport errors', async () => {
    const controller = new AbortController();
    controller.abort();
    const getPlanningJob = vi.fn<PlanningJobStatusReader['getPlanningJob']>();
    await expect(
      pollPlanningJobStatus({ getPlanningJob }, jobId, { signal: controller.signal }),
    ).rejects.toMatchObject({ code: 'aborted' });
    expect(getPlanningJob).not.toHaveBeenCalled();

    const transportError = new ApiTransportError('network');
    const failingReader = vi.fn<PlanningJobStatusReader['getPlanningJob']>()
      .mockRejectedValue(transportError);
    await expect(pollPlanningJobStatus({ getPlanningJob: failingReader }, jobId))
      .rejects.toBe(transportError);
  });

  it('aborts retry delay and clears its timer', async () => {
    vi.useFakeTimers();
    const controller = new AbortController();
    const getPlanningJob = vi.fn<PlanningJobStatusReader['getPlanningJob']>()
      .mockResolvedValue({ status: 'running' });
    const result = pollPlanningJobStatus({ getPlanningJob }, jobId, {
      signal: controller.signal,
      initialDelayMs: 10,
    });
    await Promise.resolve();
    expect(vi.getTimerCount()).toBe(1);

    controller.abort();
    await expect(result).rejects.toMatchObject({ code: 'aborted' });
    expect(vi.getTimerCount()).toBe(0);
    expect(getPlanningJob).toHaveBeenCalledTimes(1);
  });

  it('stops at the attempt bound and enforces the polling deadline', async () => {
    vi.useFakeTimers();
    const getPlanningJob = vi.fn<PlanningJobStatusReader['getPlanningJob']>()
      .mockResolvedValue({ status: 'queued' });
    const attempts = pollPlanningJobStatus({ getPlanningJob }, jobId, {
      initialDelayMs: 10,
      maxDelayMs: 10,
      maxAttempts: 2,
      deadlineMs: 100,
    });
    const attemptsResult = expect(attempts).rejects.toBeInstanceOf(
      PlanningJobPollingLimitError,
    );
    await vi.advanceTimersByTimeAsync(10);
    await attemptsResult;
    expect(getPlanningJob).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(0);

    getPlanningJob.mockClear();
    const deadline = pollPlanningJobStatus({ getPlanningJob }, jobId, {
      initialDelayMs: 10,
      maxDelayMs: 10,
      maxAttempts: 10,
      deadlineMs: 15,
    });
    const deadlineResult = expect(deadline).rejects.toBeInstanceOf(
      PlanningJobPollingLimitError,
    );
    await vi.advanceTimersByTimeAsync(15);
    await deadlineResult;
    expect(getPlanningJob).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(0);
  });
});
