import { useEffect, useMemo, useState } from 'react';
import type {
  GraphNeighborhood,
  GraphNeighborhoodApi,
  GraphNeighborhoodQuery,
} from '../api/graphNeighborhood';

export type GraphNeighborhoodState =
  | { readonly status: 'unselected' }
  | { readonly status: 'loading' }
  | { readonly status: 'unavailable' }
  | { readonly status: 'ready'; readonly neighborhood: GraphNeighborhood };

interface NeighborhoodGeneration {
  readonly api: Pick<GraphNeighborhoodApi, 'getNeighborhood'> | null;
  readonly rootConceptId: string | null;
  readonly query: GraphNeighborhoodQuery | undefined;
}

interface ResultSnapshot {
  readonly generation: NeighborhoodGeneration;
  readonly state: GraphNeighborhoodState;
}

const STATE_UNSELECTED: GraphNeighborhoodState = Object.freeze({ status: 'unselected' });
const STATE_LOADING: GraphNeighborhoodState = Object.freeze({ status: 'loading' });
const STATE_UNAVAILABLE: GraphNeighborhoodState = Object.freeze({ status: 'unavailable' });

/**
 * Load a neighborhood for the selected root. Keep the adapter and immutable query
 * references stable across ordinary renders. Development StrictMode replays effects.
 */
export function useGraphNeighborhood(
  api: Pick<GraphNeighborhoodApi, 'getNeighborhood'> | null,
  rootConceptId: string | null,
  query?: GraphNeighborhoodQuery,
): GraphNeighborhoodState {
  const generation = useMemo<NeighborhoodGeneration>(
    () => ({ api, rootConceptId, query }),
    [api, rootConceptId, query],
  );
  const [snapshot, setSnapshot] = useState<ResultSnapshot | null>(null);

  useEffect(() => {
    const { api: currentApi, rootConceptId: currentRoot, query: currentQuery } = generation;
    if (currentApi === null || currentRoot === null) {
      return;
    }

    let active = true;
    const controller = new AbortController();

    let request: Promise<GraphNeighborhood>;
    try {
      request = Promise.resolve(
        currentApi.getNeighborhood(currentRoot, currentQuery, controller.signal),
      );
    } catch {
      // Defer synchronous failures so replayed effects can clean up first.
      request = Promise.reject();
    }

    void request.then(
      (neighborhood) => {
        if (active) {
          setSnapshot({
            generation,
            state: Object.freeze({ status: 'ready', neighborhood }),
          });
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
  }, [generation]);

  if (rootConceptId === null) {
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
