import { useEffect, useId, useMemo, useState } from 'react';
import type { LessonPlanApi, LessonPlanPage } from '../api/lessonPlans';

export interface LessonPlanCatalogPanelProps {
  readonly api: Pick<LessonPlanApi, 'listLessonPlans'> | null;
  readonly selectedPlanId: string | null;
  readonly onSelectPlan: (planId: string) => void;
}

type LessonPlanPageState =
  | { readonly status: 'loading' }
  | { readonly status: 'unavailable' }
  | { readonly status: 'ready'; readonly page: LessonPlanPage };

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

function resolveStatusMessage(pageState: LessonPlanPageState): string {
  switch (pageState.status) {
    case 'loading': return 'Loading lesson plans…';
    case 'unavailable': return 'Lesson plans unavailable.';
    case 'ready': return pageState.page.items.length === 0 ? 'No lesson plans on this page.' : '';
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
  selectedPlanId,
  onSelectPlan,
}: LessonPlanCatalogPanelProps): JSX.Element {
  const headingId = useId();
  const apiScope = useMemo(() => Symbol(), [api]);
  const [navState, setNavState] = useState<CursorSnapshot | null>(null);

  const currentCursor =
    navState !== null && navState.scope === apiScope ? navState.cursor : null;
  const currentRetryCount =
    navState !== null && navState.scope === apiScope ? navState.retryCount : 0;

  const generation = useMemo(() => Symbol(), [apiScope, currentCursor, currentRetryCount]);

  const [snapshot, setSnapshot] = useState<ResultSnapshot | null>(null);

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

  const pageState = snapshot?.generation === generation ? snapshot.state : STATE_LOADING;
  const statusMessage = api === null ? 'Sign in to view lesson plans.' : resolveStatusMessage(pageState);
  const isLoading = api !== null && pageState.status === 'loading';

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
