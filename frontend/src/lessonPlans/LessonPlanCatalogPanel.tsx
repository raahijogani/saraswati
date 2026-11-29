import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import type { LessonPlanApi, LessonPlanPage } from '../api/lessonPlans';
import type { PlanningJobApi, PlanningJobStatus } from '../api/planningJobs';
import { pollPlanningJobStatus } from '../api/planningJobPolling';
import type { PlanningJobStatusReader } from '../api/planningJobPolling';

export interface LessonPlanCatalogPanelProps {
  readonly api: Pick<LessonPlanApi, 'listLessonPlans'> | null;
  readonly planningApi:
    | (Pick<PlanningJobApi, 'createPlanningJob'> & PlanningJobStatusReader)
    | null;
  readonly selectedPlanId: string | null;
  readonly onSelectPlan: (planId: string) => void;
}

type LessonPlanPageState =
  | { readonly status: 'loading' }
  | { readonly status: 'unavailable' }
  | { readonly status: 'ready'; readonly page: LessonPlanPage };

type PlanningJobState =
  | { readonly status: 'pending'; readonly phase: 'submitting' | 'polling' }
  | { readonly status: 'success'; readonly jobStatus: PlanningJobStatus }
  | { readonly status: 'error'; readonly phase: 'submission' | 'polling' };

const STATE_LOADING: LessonPlanPageState = Object.freeze({ status: 'loading' });
const STATE_UNAVAILABLE: LessonPlanPageState = Object.freeze({ status: 'unavailable' });

interface CursorSnapshot {
  readonly scope: symbol;
  readonly cursor: string | null;
  readonly retryCount: number;
}

interface ResultSnapshot {
  readonly generation: symbol;
  readonly state: LessonPlanPageState;
}

interface PlanningJobSnapshot {
  readonly scope: symbol;
  readonly state: PlanningJobState;
}

function resolveStatusMessage(pageState: LessonPlanPageState, cursor: string | null): string {
  switch (pageState.status) {
    case 'loading': return 'Loading lesson plans…';
    case 'unavailable': return 'Lesson plans unavailable.';
    case 'ready':
      if (pageState.page.items.length > 0) return '';
      return cursor === null ? 'No lesson plans yet.' : 'No lesson plans on this page.';
  }
}

const BUTTON_CLASS =
  'rounded border border-foreground/20 bg-background px-2.5 py-1 text-xs font-serif text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus-visible:ring-1 focus-visible:ring-accent transition-colors aria-disabled:opacity-40 aria-disabled:cursor-not-allowed aria-disabled:hover:text-foreground/80 aria-disabled:hover:border-foreground/20';

const ITEM_BUTTON_CLASS =
  'text-left underline decoration-foreground/30 hover:decoration-accent hover:text-accent focus:outline-none focus-visible:ring-1 focus-visible:ring-accent rounded px-1 py-0.5 text-foreground transition-colors font-serif';

const SELECTED_BADGE_CLASS =
  'text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded bg-accent/20 text-accent font-semibold';

export function LessonPlanCatalogPanel({
  api,
  planningApi,
  selectedPlanId,
  onSelectPlan,
}: LessonPlanCatalogPanelProps): JSX.Element {
  const headingId = useId();
  const topicInputId = useId();
  const topicErrorId = useId();
  const apiScope = useMemo(() => Symbol(), [api, planningApi]);
  const apiScopeRef = useRef(apiScope);
  apiScopeRef.current = apiScope;
  const activeCreationRef = useRef<{
    readonly scope: symbol;
    readonly generation: symbol;
    readonly controller: AbortController;
  } | null>(null);
  const [navState, setNavState] = useState<CursorSnapshot | null>(null);

  const currentCursor =
    navState !== null && navState.scope === apiScope ? navState.cursor : null;
  const currentRetryCount =
    navState !== null && navState.scope === apiScope ? navState.retryCount : 0;

  const generation = useMemo(() => Symbol(), [apiScope, currentCursor, currentRetryCount]);

  const [snapshot, setSnapshot] = useState<ResultSnapshot | null>(null);
  const [topic, setTopic] = useState('');
  const [topicError, setTopicError] = useState<string | null>(null);
  const [planningJobSnapshot, setPlanningJobSnapshot] = useState<PlanningJobSnapshot | null>(null);

  useEffect(() => {
    if (api === null) return;

    let active = true;
    const controller = new AbortController();
    let request: ReturnType<LessonPlanApi['listLessonPlans']>;
    try {
      const query = currentCursor === null ? { limit: 50 } : { limit: 50, cursor: currentCursor };
      request = Promise.resolve(api.listLessonPlans(query, controller.signal));
    } catch {
      // StrictMode cleanup must discard synchronous failures too.
      request = Promise.reject();
    }

    void request.then(
      (page) => {
        if (active) {
          setSnapshot({ generation, state: { status: 'ready', page } });
        }
      },
      () => {
        if (active) {
          setSnapshot({ generation, state: STATE_UNAVAILABLE });
        }
      },
    );

    return () => {
      active = false;
      controller.abort();
    };
  }, [api, currentCursor, generation]);

  useEffect(() => () => {
    activeCreationRef.current?.controller.abort();
    activeCreationRef.current = null;
  }, [apiScope]);

  const pageState = snapshot?.generation === generation ? snapshot.state : STATE_LOADING;
  const statusMessage = api === null ? 'Sign in to view lesson plans.' : resolveStatusMessage(pageState, currentCursor);
  const isLoading = api !== null && pageState.status === 'loading';
  const planningJobState = planningJobSnapshot?.scope === apiScope ? planningJobSnapshot.state : null;

  const firstDisabled = currentCursor === null;
  const nextCursor = pageState.status === 'ready' ? pageState.page.next_cursor : null;
  const nextDisabled = nextCursor === null || nextCursor === currentCursor;
  const retryDisabled = pageState.status !== 'unavailable';

  const handleFirstPage = () => {
    if (firstDisabled) return;
    setNavState(null);
  };

  const handleNextPage = () => {
    if (nextCursor === null || nextCursor === currentCursor) return;
    setNavState({ scope: apiScope, cursor: nextCursor, retryCount: 0 });
  };

  const handleRetry = () => {
    if (retryDisabled) return;
    setNavState({ scope: apiScope, cursor: currentCursor, retryCount: currentRetryCount + 1 });
  };

  const handleTopicSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (
      planningApi === null ||
      planningJobState?.status === 'pending' ||
      activeCreationRef.current?.scope === apiScope
    ) return;

    const normalizedTopic = topic.trim();
    const topicLength = Array.from(normalizedTopic).length;
    if (topicLength < 3) {
      setTopicError('Enter a topic with at least 3 characters.');
      return;
    }
    if (topicLength > 512) {
      setTopicError('Topic must be 512 characters or fewer.');
      return;
    }

    setTopicError(null);
    activeCreationRef.current?.controller.abort();
    const controller = new AbortController();
    const requestGeneration = Symbol();
    activeCreationRef.current = { scope: apiScope, generation: requestGeneration, controller };
    setPlanningJobSnapshot({
      scope: apiScope,
      state: { status: 'pending', phase: 'submitting' },
    });

    const isCurrentRequest = () =>
      activeCreationRef.current?.generation === requestGeneration &&
      apiScopeRef.current === apiScope;
    let phase: 'submission' | 'polling' = 'submission';

    void Promise.resolve()
      .then(() => planningApi.createPlanningJob({ topic: normalizedTopic }, controller.signal))
      .then(async (result) => {
        let jobStatus = result.status;
        if (
          result.job_id !== undefined &&
          result.status !== 'paused' &&
          result.status !== 'completed' &&
          result.status !== 'failed' &&
          result.status !== 'cancelled'
        ) {
          phase = 'polling';
          if (isCurrentRequest()) {
            setPlanningJobSnapshot({
              scope: apiScope,
              state: { status: 'pending', phase: 'polling' },
            });
          }
          jobStatus = await pollPlanningJobStatus(planningApi, result.job_id, {
            signal: controller.signal,
            initialStatus: result.status,
          });
        }
        if (isCurrentRequest()) {
          activeCreationRef.current = null;
          setPlanningJobSnapshot({
            scope: apiScope,
            state: { status: 'success', jobStatus },
          });
        }
      })
      .catch(() => {
        if (isCurrentRequest() && !controller.signal.aborted) {
          activeCreationRef.current = null;
          setPlanningJobSnapshot({ scope: apiScope, state: { status: 'error', phase } });
        }
      });
  };

  const planningStatusMessage = planningApi === null
    ? 'Lesson planning unavailable.'
    : planningJobState?.status === 'pending'
      ? planningJobState.phase === 'submitting'
        ? 'Submitting planning job…'
        : 'Checking planning job status…'
      : planningJobState?.status === 'success'
        ? `Planning job status: ${planningJobState.jobStatus}.`
        : planningJobState?.status === 'error'
          ? planningJobState.phase === 'submission'
            ? 'Could not start lesson planning. Try again.'
            : 'Could not check lesson planning status. Try again.'
          : '';
  const submitDisabled = planningApi === null || planningJobState?.status === 'pending';

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-3 p-4 bg-background text-foreground font-serif"
    >
      <h2
        id={headingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        Lesson plans
      </h2>

      <form onSubmit={handleTopicSubmit} noValidate className="flex flex-col gap-2">
        <label htmlFor={topicInputId} className="text-xs font-bold">
          Request a lesson plan topic
        </label>
        <input
          id={topicInputId}
          type="text"
          value={topic}
          maxLength={1024}
          aria-disabled={planningApi === null}
          aria-invalid={topicError !== null}
          aria-describedby={topicError === null ? undefined : topicErrorId}
          onChange={(event) => {
            setTopic(event.currentTarget.value);
            setTopicError(null);
          }}
          className="w-full bg-background border border-foreground/30 rounded px-2 py-1.5 text-xs focus:outline-none focus:border-accent focus:ring-1 focus:ring-accent aria-disabled:opacity-50"
        />
        {topicError !== null && (
          <span id={topicErrorId} className="text-xs text-foreground/70">{topicError}</span>
        )}
        <button
          type="submit"
          aria-disabled={submitDisabled}
          className={`${BUTTON_CLASS} self-start`}
        >
          Start planning
        </button>
        <p aria-live="polite" aria-atomic="true" className="min-h-4 text-xs text-foreground/70">
          {planningStatusMessage}
        </p>
      </form>

      <div
        role="status"
        aria-live="polite"
        className="text-xs text-foreground/70 font-serif"
      >
        {statusMessage}
      </div>

      <nav
        aria-label="Lesson plan pages"
        className="flex items-center gap-2"
      >
        <button
          type="button"
          aria-disabled={firstDisabled}
          onClick={handleFirstPage}
          className={BUTTON_CLASS}
        >
          First page
        </button>
        <button
          type="button"
          aria-disabled={nextDisabled}
          onClick={handleNextPage}
          className={BUTTON_CLASS}
        >
          Next page
        </button>
        <button
          type="button"
          aria-disabled={retryDisabled}
          onClick={handleRetry}
          className={BUTTON_CLASS}
        >
          Retry
        </button>
      </nav>

      <div
        aria-busy={isLoading}
        className="flex flex-col gap-2"
      >
        {pageState.status === 'ready' && pageState.page.items.length > 0 && (
          <ol role="list" className="flex flex-col gap-1.5 list-none p-0 m-0">
            {pageState.page.items.map((item) => {
              const isSelected = item.id === selectedPlanId;
              const displayTitle = item.title.trim() ? item.title : 'Untitled lesson plan';

              return (
                <li
                  key={item.id}
                  className="flex items-center gap-2 flex-wrap text-xs"
                >
                  <button
                    type="button"
                    aria-current={isSelected ? 'true' : undefined}
                    onClick={() => onSelectPlan(item.id)}
                    className={ITEM_BUTTON_CLASS}
                  >
                    {displayTitle}
                  </button>
                  {isSelected && (
                    <span className={SELECTED_BADGE_CLASS}>
                      Selected
                    </span>
                  )}
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </section>
  );
}
