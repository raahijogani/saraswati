import { describe, expect, it, vi } from 'vitest';
import type { ApiTransport } from './transport';
import { createPlanningJobApi } from './planningJobs';

describe('createPlanningJobApi', () => {
  it('normalizes the topic and makes an authenticated typed POST with an optional signal', async () => {
    const request = vi.fn<ApiTransport['request']>().mockResolvedValue({ status: 'queued' });
    const api = createPlanningJobApi({ request });
    const controller = new AbortController();

    await expect(api.createPlanningJob({ topic: '  Linear algebra  ' }, controller.signal))
      .resolves.toEqual({ status: 'queued' });
    expect(request).toHaveBeenCalledWith('/api/v1/planning-jobs', {
      method: 'POST',
      body: { topic: 'Linear algebra' },
      auth: 'required',
      signal: controller.signal,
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

  it.each(['  ab ', 'x'.repeat(513)])('rejects invalid trimmed topic %s before making a request', async (topic) => {
    const request = vi.fn<ApiTransport['request']>();
    const api = createPlanningJobApi({ request });
    await expect(api.createPlanningJob({ topic })).rejects.toMatchObject({ code: 'configuration' });
    expect(request).not.toHaveBeenCalled();
  });

  it('rejects malformed job statuses as protocol errors', async () => {
    const api = createPlanningJobApi({
      request: vi.fn<ApiTransport['request']>().mockResolvedValue({ status: 'not-a-status' }),
    });
    await expect(api.createPlanningJob({ topic: 'Calculus' })).rejects.toMatchObject({
      code: 'protocol',
    });
  });
});
