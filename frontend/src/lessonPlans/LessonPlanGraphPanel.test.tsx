import { act, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { GraphApi } from '../api/graph';
import type { LearnerApi } from '../api/learner';
import type { LessonPlanSubgraph, LessonPlanSubgraphApi } from '../api/lessonPlanSubgraph';
import { LessonPlanGraphContent, type LessonPlanGraphContentProps } from './LessonPlanGraphContent';
import { LessonPlanGraphPanel } from './LessonPlanGraphPanel';

vi.mock('./LessonPlanGraphContent', () => ({
  LessonPlanGraphContent: vi.fn(({ subgraph }: LessonPlanGraphContentProps) => (
    <p>{subgraph.plan.title}</p>
  )),
}));

const content = vi.mocked(LessonPlanGraphContent);
const PLAN_A = '11111111-1111-4111-8111-111111111111';
const PLAN_B = '22222222-2222-4222-8222-222222222222';
const TARGET = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const graph = (id: string, title: string): LessonPlanSubgraph => ({
  plan: { id, title, target_concept_id: TARGET },
  nodes: [{ id: TARGET, title: 'Target' }],
  edges: [],
  truncated: false,
});
const status = () => screen.getByRole('status', { name: 'Lesson-plan graph' });

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function adapters() {
  return {
    subgraphApi: { getSubgraph: vi.fn<LessonPlanSubgraphApi['getSubgraph']>() },
    conceptApi: { getConcept: vi.fn<GraphApi['getConcept']>() },
    learnerApi: { getQualitative: vi.fn<LearnerApi['getQualitative']>() },
  };
}

describe('LessonPlanGraphPanel', () => {
  beforeEach(() => { content.mockClear(); });

  it('names the panel and does not fetch until a plan and adapter are present', () => {
    const apis = adapters();
    const { rerender } = render(<LessonPlanGraphPanel {...apis} planId={null} />);
    const section = screen.getByRole('region', { name: 'Lesson-plan graph' });
    const live = within(section).getByRole('status', { name: 'Lesson-plan graph' });
    expect(within(section).getByRole('heading', { name: 'Lesson-plan graph' })).toBeVisible();
    expect(live).toHaveAttribute('aria-live', 'polite');
    expect(live).toHaveTextContent('Choose a lesson plan to view its graph.');
    rerender(<LessonPlanGraphPanel {...apis} planId={PLAN_A} subgraphApi={null} />);
    expect(status()).toBe(live);
    expect(live).toHaveTextContent('Lesson-plan graph unavailable.');
    expect(apis.subgraphApi.getSubgraph).not.toHaveBeenCalled();
    expect(content).not.toHaveBeenCalled();
  });

  it('keeps the status outside the busy wrapper and forwards exact ready props without refetching', async () => {
    const apis = adapters();
    const pending = deferred<LessonPlanSubgraph>();
    const subgraph = graph(PLAN_A, 'First plan');
    apis.subgraphApi.getSubgraph.mockReturnValue(pending.promise);
    const { rerender } = render(<LessonPlanGraphPanel {...apis} planId={PLAN_A} />);
    const live = status();
    const wrapper = live.nextElementSibling;
    expect(live).toHaveTextContent('Loading lesson-plan graph…');
    expect(live.closest('[aria-busy="true"]')).toBeNull();
    expect(wrapper).toHaveAttribute('aria-busy', 'true');
    expect(content).not.toHaveBeenCalled();
    expect(apis.subgraphApi.getSubgraph.mock.calls).toEqual([[PLAN_A, undefined, expect.any(AbortSignal)]]);

    await act(async () => pending.resolve(subgraph));
    expect(status()).toBe(live);
    expect(live).toBeEmptyDOMElement();
    expect(wrapper).toHaveAttribute('aria-busy', 'false');
    expect(within(wrapper as HTMLElement).getByText('First plan')).toBeVisible();
    const props = content.mock.lastCall?.[0];
    expect(props?.subgraph).toBe(subgraph);
    expect(props?.conceptApi).toBe(apis.conceptApi);
    expect(props?.learnerApi).toBe(apis.learnerApi);
    expect(apis.conceptApi.getConcept).not.toHaveBeenCalled();
    expect(apis.learnerApi.getQualitative).not.toHaveBeenCalled();

    rerender(<LessonPlanGraphPanel {...apis} planId={PLAN_A} learnerApi={null} />);
    expect(content.mock.lastCall?.[0].learnerApi).toBeNull();
    rerender(<LessonPlanGraphPanel planId={PLAN_A} subgraphApi={apis.subgraphApi} conceptApi={apis.conceptApi} />);
    expect(content.mock.lastCall?.[0].learnerApi).toBeUndefined();
    expect(apis.subgraphApi.getSubgraph).toHaveBeenCalledTimes(1);
  });

  it('shows only a neutral message if the adapter rejects', async () => {
    const apis = adapters();
    apis.subgraphApi.getSubgraph.mockRejectedValue(new Error('private test canary'));
    render(<LessonPlanGraphPanel {...apis} planId={PLAN_A} />);
    await act(async () => {});
    expect(status()).toHaveTextContent(/^Lesson-plan graph unavailable\.$/);
    expect(screen.queryByText(/private test canary/)).not.toBeInTheDocument();
    expect(status().nextElementSibling).toHaveAttribute('aria-busy', 'false');
    expect(content).not.toHaveBeenCalled();
  });

  it.each(['planId', 'subgraphApi'] as const)('masks ready content when only %s changes', async (changed) => {
    const apis = adapters();
    const pending = deferred<LessonPlanSubgraph>();
    const replacement = { getSubgraph: vi.fn<LessonPlanSubgraphApi['getSubgraph']>().mockReturnValue(pending.promise) };
    apis.subgraphApi.getSubgraph.mockResolvedValueOnce(graph(PLAN_A, 'Old ready')).mockReturnValue(pending.promise);
    const { rerender } = render(<LessonPlanGraphPanel {...apis} planId={PLAN_A} />);
    expect(await screen.findByText('Old ready')).toBeVisible();
    content.mockClear();
    const planId = changed === 'planId' ? PLAN_B : PLAN_A;
    const subgraphApi = changed === 'subgraphApi' ? replacement : apis.subgraphApi;
    rerender(<LessonPlanGraphPanel {...apis} planId={planId} subgraphApi={subgraphApi} />);
    expect(screen.queryByText('Old ready')).not.toBeInTheDocument();
    expect(content).not.toHaveBeenCalled();
    expect(status()).toHaveTextContent('Loading lesson-plan graph…');
    expect(subgraphApi.getSubgraph).toHaveBeenLastCalledWith(planId, undefined, expect.any(AbortSignal));
    await act(async () => pending.resolve(graph(planId, 'New ready')));
    expect(screen.getByText('New ready')).toBeVisible();
  });

  it.each(['resolve', 'reject'] as const)('does not resurrect old A on A→B→A with late %s', async (settle) => {
    const apis = adapters();
    const old = deferred<LessonPlanSubgraph>();
    const middle = deferred<LessonPlanSubgraph>();
    const recent = graph(PLAN_A, 'Current A');
    const request = apis.subgraphApi.getSubgraph;
    request.mockReturnValueOnce(old.promise).mockReturnValueOnce(middle.promise).mockResolvedValueOnce(recent);
    const { rerender } = render(<LessonPlanGraphPanel {...apis} planId={PLAN_A} />);
    rerender(<LessonPlanGraphPanel {...apis} planId={PLAN_B} />);
    rerender(<LessonPlanGraphPanel {...apis} planId={PLAN_A} />);
    expect(request.mock.calls.slice(0, 2).map((call) => call[2]?.aborted)).toEqual([true, true]);
    expect(await screen.findByText('Current A')).toBeVisible();

    await act(async () => {
      if (settle === 'resolve') old.resolve(graph(PLAN_A, 'Stale A'));
      else old.reject(new Error('stale failure'));
    });
    expect(screen.getByText('Current A')).toBeVisible();
    expect(screen.queryByText('Stale A')).not.toBeInTheDocument();
    expect(status()).toBeEmptyDOMElement();
    expect(request).toHaveBeenCalledTimes(3);
  });

  it('aborts a pending request when the panel unmounts', () => {
    const apis = adapters();
    apis.subgraphApi.getSubgraph.mockReturnValue(deferred<LessonPlanSubgraph>().promise);
    const { unmount } = render(<LessonPlanGraphPanel {...apis} planId={PLAN_A} />);
    const signal = apis.subgraphApi.getSubgraph.mock.calls[0][2];
    expect(signal?.aborted).toBe(false);
    unmount();
    expect(signal?.aborted).toBe(true);
  });
});
