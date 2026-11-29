import { StrictMode } from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { LessonPlanApi, LessonPlanPage } from '../api/lessonPlans';
import type { PlanningJobApi, PlanningJobCreationResult } from '../api/planningJobs';
import type { PlanningJobStatusReader } from '../api/planningJobPolling';
import { LessonPlanCatalogPanel } from './LessonPlanCatalogPanel';

type List = LessonPlanApi['listLessonPlans'];
type Create = PlanningJobApi['createPlanningJob'];
type Get = PlanningJobStatusReader['getPlanningJob'];
const cursor = 'v1.AAAAAAAAAAAAAAAAAAAAAQ';
const jobId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const target = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
const calculus = { id: '11111111-1111-1111-1111-111111111111', title: 'Calculus', target_concept_id: target };
const topology = { id: '22222222-2222-2222-2222-222222222222', title: 'Topology', target_concept_id: target };
const firstPage = { items: [calculus], next_cursor: cursor };
const secondPage = { items: [topology], next_cursor: null };
const privateError = new Error('PRIVATE_CATALOG_ERROR');

function deferred() {
  let resolve!: (page: LessonPlanPage) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<LessonPlanPage>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function deferredCreation() {
  let resolve!: (result: PlanningJobCreationResult) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<PlanningJobCreationResult>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

const button = (name: string) => screen.getByRole('button', { name });
const status = () => screen.getByRole('status');
const settle = () => act(async () => {});
const queryHistory = (list: ReturnType<typeof vi.fn<List>>) => list.mock.calls.map(([query]) => query);

afterEach(() => {
  vi.useRealTimers();
});

function setup(
  list: List | null,
  selectedPlanId: string | null = null,
  createPlanningJob: Create = vi.fn<Create>().mockResolvedValue({ status: 'queued' }),
  getPlanningJob: Get = vi.fn<Get>(),
) {
  const onSelectPlan = vi.fn<(id: string) => void>();
  const api = list ? { listLessonPlans: list } : null;
  const planningApi = { createPlanningJob, getPlanningJob };
  const view = (
    currentApi = api,
    selected = selectedPlanId,
    currentPlanningApi:
      | (Pick<PlanningJobApi, 'createPlanningJob'> & PlanningJobStatusReader)
      | null = planningApi,
  ) => (
    <LessonPlanCatalogPanel
      api={currentApi}
      planningApi={currentPlanningApi}
      selectedPlanId={selected}
      onSelectPlan={onSelectPlan}
    />
  );
  return { ...render(view()), api, planningApi, view, onSelectPlan };
}

describe('LessonPlanCatalogPanel', () => {
  it('requires a signed-in adapter and exposes native guarded pagination controls', () => {
    const { onSelectPlan } = setup(null);
    const region = screen.getByRole('region', { name: 'Lesson plans' });
    expect(within(region).getByRole('heading', { level: 2, name: 'Lesson plans' })).toBeVisible();
    const nav = within(region).getByRole('navigation', { name: 'Lesson plan pages' });
    const controls = within(nav).getAllByRole('button');
    expect(controls).toHaveLength(3);
    for (const control of controls) {
      expect(control).toHaveAttribute('type', 'button');
      expect(control).toHaveAttribute('aria-disabled', 'true');
      fireEvent.click(control);
    }
    expect(status()).toHaveTextContent(/^Sign in to view lesson plans\.$/);
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
    expect(onSelectPlan).not.toHaveBeenCalled();
  });

  it('keeps names plain and selection controlled without additional reads', async () => {
    const title = '  <b>Geometry</b>  ';
    const list = vi.fn<List>().mockResolvedValue({
      items: [{ ...calculus, title }, { ...topology, title: '   ' }], next_cursor: null,
    });
    const { api, view, rerender, onSelectPlan } = setup(list, calculus.id);
    const persistentStatus = status();
    expect(persistentStatus).toHaveTextContent('Loading lesson plans…');
    expect(persistentStatus.closest('[aria-busy="true"]')).toBeNull();
    expect(list.mock.calls[0][1]).toBeInstanceOf(AbortSignal);
    await settle();
    expect(status()).toBe(persistentStatus);
    expect(status()).toBeEmptyDOMElement();
    const literal = button('<b>Geometry</b>');
    const untitled = button('Untitled lesson plan');
    expect(literal.textContent).toBe(title);
    expect(literal).toHaveAttribute('aria-current', 'true');
    expect(screen.getByText('Selected')).toBeVisible();
    expect(onSelectPlan).not.toHaveBeenCalled();
    fireEvent.click(untitled);
    expect(onSelectPlan.mock.calls).toEqual([[topology.id]]);
    expect(untitled).not.toHaveAttribute('aria-current');
    rerender(view(api, topology.id));
    expect(untitled).toHaveAttribute('aria-current', 'true');
    expect(literal).not.toHaveAttribute('aria-current');
    expect(queryHistory(list)).toEqual([{ limit: 50 }]);
  });

  it('replaces items during paging, retains control focus, and blocks a repeated cursor', async () => {
    const list = vi.fn<List>().mockResolvedValueOnce(firstPage)
      .mockResolvedValueOnce({ ...secondPage, next_cursor: cursor }).mockResolvedValueOnce(firstPage);
    setup(list);
    await settle();
    const next = button('Next page');
    next.focus();
    fireEvent.click(next);
    expect(next).toHaveFocus();
    expect(screen.queryByRole('button', { name: 'Calculus' })).not.toBeInTheDocument();
    expect(status()).toHaveTextContent('Loading lesson plans…');
    await settle();
    expect(button('Topology')).toBeVisible();
    expect(next).toHaveFocus();
    expect(next).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(next);
    expect(list).toHaveBeenCalledTimes(2);
    const first = button('First page');
    first.focus();
    fireEvent.click(first);
    await settle();
    expect(first).toHaveFocus();
    expect(button('Calculus')).toBeVisible();
    expect(first).toHaveAttribute('aria-disabled', 'true');
    expect(queryHistory(list)).toEqual([{ limit: 50 }, { limit: 50, cursor }, { limit: 50 }]);
  });

  it('reports an empty page without rendering an empty list', async () => {
    setup(vi.fn<List>().mockResolvedValue({ items: [], next_cursor: null }));
    await settle();
    expect(status()).toHaveTextContent(/^No lesson plans yet\.$/);
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
    expect(button('Next page')).toHaveAttribute('aria-disabled', 'true');
  });

  it('makes retries explicit, retains focus, and repeats the failed page query', async () => {
    const list = vi.fn<List>().mockResolvedValueOnce(firstPage)
      .mockRejectedValueOnce(privateError).mockResolvedValueOnce(secondPage);
    const { container } = setup(list);
    await settle();
    fireEvent.click(button('Next page'));
    await settle();
    expect(status()).toHaveTextContent(/^Lesson plans unavailable\.$/);
    expect(container).not.toHaveTextContent(privateError.message);
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
    expect(button('First page')).toHaveAttribute('aria-disabled', 'false');
    expect(list).toHaveBeenCalledTimes(2);
    const retry = button('Retry');
    retry.focus();
    fireEvent.click(retry);
    expect(retry).toHaveAttribute('aria-disabled', 'true');
    await settle();
    expect(retry).toHaveFocus();
    expect(button('Topology')).toBeVisible();
    expect(queryHistory(list)).toEqual([{ limit: 50 }, { limit: 50, cursor }, { limit: 50, cursor }]);
  });

  it('aborts the pending next page when explicitly returning to the first', async () => {
    const pending = deferred();
    const list = vi.fn<List>().mockResolvedValueOnce(firstPage)
      .mockReturnValueOnce(pending.promise).mockResolvedValueOnce(firstPage);
    setup(list);
    await settle();
    fireEvent.click(button('Next page'));
    const signal = list.mock.calls[1][1];
    expect(signal?.aborted).toBe(false);
    fireEvent.click(button('First page'));
    expect(signal?.aborted).toBe(true);
    await settle();
    await act(async () => pending.resolve(secondPage));
    expect(button('Calculus')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Topology' })).not.toBeInTheDocument();
  });

  it.each(['resolve', 'reject'] as const)('discards a late %s across adapter A → B → A', async (end) => {
    const obsolete = deferred();
    const current = deferred();
    const listA = vi.fn<List>().mockResolvedValueOnce(firstPage)
      .mockReturnValueOnce(obsolete.promise).mockReturnValueOnce(current.promise);
    const listB = vi.fn<List>().mockResolvedValueOnce(secondPage);
    const { api, view, rerender, onSelectPlan } = setup(listA);
    await settle();
    fireEvent.click(button('Next page'));
    rerender(view({ listLessonPlans: listB }));
    expect(listA.mock.calls[1][1]?.aborted).toBe(true);
    await settle();
    expect(button('Topology')).toBeVisible();
    rerender(view(api));
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
    await act(async () => {
      if (end === 'resolve') obsolete.resolve(secondPage);
      else obsolete.reject(privateError);
    });
    expect(status()).toHaveTextContent('Loading lesson plans…');
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
    await act(async () => current.resolve(firstPage));
    expect(button('Calculus')).toBeVisible();
    expect(queryHistory(listA)).toEqual([{ limit: 50 }, { limit: 50, cursor }, { limit: 50 }]);
    expect(queryHistory(listB)).toEqual([{ limit: 50 }]);
    expect(onSelectPlan).not.toHaveBeenCalled();
  });

  it('creates a planning job only on valid explicit submit and reports its actual status', async () => {
    const pending = deferredCreation();
    const createPlanningJob = vi.fn<Create>().mockReturnValue(pending.promise);
    const list = vi.fn<List>().mockResolvedValue({ items: [], next_cursor: null });
    setup(list, null, createPlanningJob);
    await settle();
    expect(createPlanningJob).not.toHaveBeenCalled();

    const input = screen.getByRole('textbox', { name: 'Request a lesson plan topic' });
    const submit = button('Start planning');
    fireEvent.change(input, { target: { value: '  Linear algebra  ' } });
    submit.focus();
    fireEvent.click(submit);
    await settle();
    expect(createPlanningJob).toHaveBeenCalledTimes(1);
    expect(createPlanningJob.mock.calls[0][0]).toEqual({ topic: 'Linear algebra' });
    expect(createPlanningJob.mock.calls[0][1]).toBeInstanceOf(AbortSignal);
    expect(submit).toHaveFocus();
    expect(submit).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByText('Submitting planning job…')).toBeVisible();
    expect(list).toHaveBeenCalledTimes(1);

    await act(async () => pending.resolve({ status: 'queued' }));
    expect(screen.getByText('Planning job status: queued.')).toBeVisible();
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
  });

  it('polls a queued job until the backend reports completion without inventing catalog items', async () => {
    vi.useFakeTimers();
    const createPlanningJob = vi.fn<Create>().mockResolvedValue({ status: 'queued', job_id: jobId });
    const getPlanningJob = vi.fn<Get>()
      .mockResolvedValueOnce({ status: 'running' })
      .mockResolvedValueOnce({ status: 'completed' });
    const list = vi.fn<List>().mockResolvedValue({ items: [], next_cursor: null });
    setup(list, null, createPlanningJob, getPlanningJob);
    await settle();

    fireEvent.change(screen.getByRole('textbox', { name: 'Request a lesson plan topic' }), {
      target: { value: 'Linear algebra' },
    });
    fireEvent.click(button('Start planning'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(250);
    });

    expect(getPlanningJob).toHaveBeenCalledTimes(2);
    expect(getPlanningJob.mock.calls.map(([id]) => id)).toEqual([jobId, jobId]);
    expect(getPlanningJob.mock.calls.every(([, signal]) => signal instanceof AbortSignal)).toBe(true);
    expect(screen.getByText('Planning job status: completed.')).toBeVisible();
    expect(status()).toHaveTextContent(/^No lesson plans yet\.$/);
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
    expect(list).toHaveBeenCalledTimes(1);
  });

  it('aborts polling and prevents further status requests when the signed-in adapter is removed', async () => {
    const createPlanningJob = vi.fn<Create>().mockResolvedValue({ status: 'queued', job_id: jobId });
    const getPlanningJob = vi.fn<Get>().mockResolvedValue({ status: 'running' });
    const list = vi.fn<List>().mockResolvedValue({ items: [], next_cursor: null });
    const { api, view, rerender } = setup(
      list,
      null,
      createPlanningJob,
      getPlanningJob,
    );
    await settle();

    fireEvent.change(screen.getByRole('textbox', { name: 'Request a lesson plan topic' }), {
      target: { value: 'Linear algebra' },
    });
    fireEvent.click(button('Start planning'));
    await settle();
    const signal = getPlanningJob.mock.calls[0][1];
    expect(signal?.aborted).toBe(false);
    expect(getPlanningJob).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Checking planning job status…')).toBeVisible();

    rerender(view(api, null, null));
    expect(signal?.aborted).toBe(true);
    expect(getPlanningJob).toHaveBeenCalledTimes(1);
    expect(button('Start planning')).toHaveAttribute('aria-disabled', 'true');
  });

  it('does not create or poll a job without a signed-in planning adapter', () => {
    const createPlanningJob = vi.fn<Create>();
    const getPlanningJob = vi.fn<Get>();
    const list = vi.fn<List>().mockResolvedValue({ items: [], next_cursor: null });
    const { api, view, rerender } = setup(
      list,
      null,
      createPlanningJob,
      getPlanningJob,
    );
    rerender(view(api, null, null));

    fireEvent.change(screen.getByRole('textbox', { name: 'Request a lesson plan topic' }), {
      target: { value: 'Linear algebra' },
    });
    fireEvent.click(button('Start planning'));

    expect(createPlanningJob).not.toHaveBeenCalled();
    expect(getPlanningJob).not.toHaveBeenCalled();
    expect(button('Start planning')).toHaveAttribute('aria-disabled', 'true');
  });

  it('validates trimmed topic length and reports safe errors and unavailable state', async () => {
    const createPlanningJob = vi.fn<Create>().mockRejectedValue(privateError);
    setup(vi.fn<List>().mockResolvedValue({ items: [], next_cursor: null }), null, createPlanningJob);
    const input = screen.getByRole('textbox', { name: 'Request a lesson plan topic' });
    fireEvent.change(input, { target: { value: '  x  ' } });
    fireEvent.click(button('Start planning'));
    expect(screen.getByText('Enter a topic with at least 3 characters.')).toBeVisible();
    expect(createPlanningJob).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: 'Statistics' } });
    fireEvent.click(button('Start planning'));
    await settle();
    expect(screen.getByText('Could not start lesson planning. Try again.')).toBeVisible();
    expect(screen.queryByText(privateError.message)).not.toBeInTheDocument();

    const unavailable = render(
      <LessonPlanCatalogPanel
        api={null}
        planningApi={null}
        selectedPlanId={null}
        onSelectPlan={vi.fn()}
      />,
    );
    expect(unavailable.getByText('Lesson planning unavailable.')).toBeVisible();
    expect(unavailable.container.querySelector('button[type="submit"]')).toHaveAttribute(
      'aria-disabled',
      'true',
    );
    unavailable.unmount();
  });

  it('aborts and discards a stale creation response when the signed-in adapter changes', async () => {
    const obsolete = deferredCreation();
    const createA = vi.fn<Create>().mockReturnValue(obsolete.promise);
    const createB = vi.fn<Create>().mockResolvedValue({ status: 'running' });
    const { api, view, rerender } = setup(
      vi.fn<List>().mockResolvedValue({ items: [], next_cursor: null }),
      null,
      createA,
    );
    await settle();
    const input = screen.getByRole('textbox', { name: 'Request a lesson plan topic' });
    fireEvent.change(input, { target: { value: 'Topology' } });
    fireEvent.click(button('Start planning'));
    await settle();
    const signal = createA.mock.calls[0][1];
    expect(signal?.aborted).toBe(false);

    rerender(view(api, null, {
      createPlanningJob: createB,
      getPlanningJob: vi.fn<Get>(),
    }));
    expect(signal?.aborted).toBe(true);
    await act(async () => obsolete.resolve({ status: 'completed' }));
    expect(screen.queryByText('Planning job status: completed.')).not.toBeInTheDocument();
    expect(screen.queryByText('Lesson planning unavailable.')).not.toBeInTheDocument();
    expect(createB).not.toHaveBeenCalled();
  });

  it('ignores a StrictMode replayed synchronous failure and aborts on unmount', async () => {
    const pending = deferred();
    const list = vi.fn<List>().mockImplementationOnce(() => { throw privateError; })
      .mockReturnValueOnce(pending.promise);
    const { unmount } = render(
      <StrictMode>
        <LessonPlanCatalogPanel api={{ listLessonPlans: list }} planningApi={null} selectedPlanId={null} onSelectPlan={vi.fn()} />
      </StrictMode>,
    );
    await settle();
    expect(list).toHaveBeenCalledTimes(2);
    expect(list.mock.calls[0][1]?.aborted).toBe(true);
    expect(status()).toHaveTextContent('Loading lesson plans…');
    unmount();
    expect(list.mock.calls[1][1]?.aborted).toBe(true);
    await act(async () => pending.resolve(firstPage));
  });
});
