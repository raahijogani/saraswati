import { useEffect, useMemo, useState } from 'react';
import type { LessonPlanSubgraph, LessonPlanSubgraphApi } from '../api/lessonPlanSubgraph';

export type LessonPlanSubgraphState =
  | { readonly status: 'unselected' }
  | { readonly status: 'loading' }
  | { readonly status: 'unavailable' }
  | { readonly status: 'ready'; readonly subgraph: LessonPlanSubgraph };

interface ResultSnapshot {
  readonly generation: symbol;
  readonly state: LessonPlanSubgraphState;
}

const STATE_UNSELECTED: LessonPlanSubgraphState = Object.freeze({ status: 'unselected' });
const STATE_LOADING: LessonPlanSubgraphState = Object.freeze({ status: 'loading' });
const STATE_UNAVAILABLE: LessonPlanSubgraphState = Object.freeze({ status: 'unavailable' });

/** Load only the selected lesson plan subgraph and mask prior results as soon as scope changes. */
export function useLessonPlanSubgraph(
  api: Pick<LessonPlanSubgraphApi, 'getSubgraph'> | null,
  planId: string | null,
): LessonPlanSubgraphState {
  const generation = useMemo(() => Symbol(), [api, planId]);
  const [snapshot, setSnapshot] = useState<ResultSnapshot | null>(null);

  useEffect(() => {
    if (api === null || planId === null) {
      return;
    }

    let active = true;
    const controller = new AbortController();

    let request: Promise<LessonPlanSubgraph>;
    try {
      request = Promise.resolve(api.getSubgraph(planId, undefined, controller.signal));
    } catch {
      // Defer synchronous failures too, so replayed effects can clean up first.
      request = Promise.reject();
    }

    void request.then(
      (subgraph) => {
        if (active) {
          setSnapshot({ generation, state: { status: 'ready', subgraph } });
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
  }, [api, planId, generation]);

  if (planId === null) {
    return STATE_UNSELECTED;
  }

  if (api === null) {
    return STATE_UNAVAILABLE;
  }

  if (snapshot !== null && snapshot.generation === generation) {
    return snapshot.state;
  }

  return STATE_LOADING;
}
