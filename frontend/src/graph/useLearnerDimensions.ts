import { useEffect, useMemo, useState } from 'react';
import type { LearnerApi } from '../api/learner';
import type { LearnerDimensionsPaneState } from './LearnerDimensionsPane';

interface ResultSnapshot {
  readonly generation: symbol;
  readonly state: LearnerDimensionsPaneState;
}

const STATE_UNSELECTED: LearnerDimensionsPaneState = Object.freeze({ status: 'unselected' });
const STATE_LOADING: LearnerDimensionsPaneState = Object.freeze({ status: 'loading' });
const STATE_UNAVAILABLE: LearnerDimensionsPaneState = Object.freeze({ status: 'unavailable' });

/** Load only the selected concept and mask prior results as soon as the selection changes. */
export function useLearnerDimensions(
  api: Pick<LearnerApi, 'getQualitative'> | null,
  conceptId: string | null,
): LearnerDimensionsPaneState {
  const generation = useMemo(() => Symbol(), [api, conceptId]);
  const [snapshot, setSnapshot] = useState<ResultSnapshot | null>(null);

  useEffect(() => {
    if (api === null || conceptId === null) {
      return;
    }

    let active = true;
    const controller = new AbortController();

    let request: ReturnType<LearnerApi['getQualitative']>;
    try {
      request = Promise.resolve(api.getQualitative(conceptId, controller.signal));
    } catch {
      // Defer synchronous failures too, so replayed effects can clean up first.
      request = Promise.reject();
    }
    void request.then(
      (response) => {
        if (active) {
          setSnapshot({ generation, state: { status: 'ready', dimensions: response.dimensions } });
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
  }, [api, conceptId, generation]);

  if (conceptId === null) {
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
