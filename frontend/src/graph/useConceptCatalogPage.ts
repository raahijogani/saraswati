import { useEffect, useMemo, useState } from 'react';
import type { GraphApi, GraphConceptPage, GraphConceptQuery } from '../api/graph';

export type ConceptCatalogPageState =
  | { readonly status: 'loading' }
  | { readonly status: 'unavailable' }
  | { readonly status: 'ready'; readonly page: GraphConceptPage };

interface CatalogGeneration {
  readonly api: Pick<GraphApi, 'listConcepts'> | null;
  readonly cursor: string | null;
}

interface ResultSnapshot {
  readonly generation: CatalogGeneration;
  readonly state: ConceptCatalogPageState;
}

const STATE_LOADING: ConceptCatalogPageState = Object.freeze({ status: 'loading' });
const STATE_UNAVAILABLE: ConceptCatalogPageState = Object.freeze({ status: 'unavailable' });

/** Load only the requested page. Keep the adapter stable; a null cursor means the first page. */
export function useConceptCatalogPage(
  api: Pick<GraphApi, 'listConcepts'> | null,
  cursor: string | null,
): ConceptCatalogPageState {
  const generation = useMemo<CatalogGeneration>(() => ({ api, cursor }), [api, cursor]);
  const [snapshot, setSnapshot] = useState<ResultSnapshot | null>(null);

  useEffect(() => {
    const { api: currentApi, cursor: currentCursor } = generation;
    if (currentApi === null) return;

    let active = true;
    const controller = new AbortController();
    let request: ReturnType<GraphApi['listConcepts']>;
    try {
      const query: GraphConceptQuery = currentCursor === null ? { limit: 50 } : { limit: 50, cursor: currentCursor };
      request = Promise.resolve(currentApi.listConcepts(query, controller.signal));
    } catch {
      // StrictMode cleanup must discard synchronous failures too.
      request = Promise.reject();
    }

    void request.then(
      (page) => {
        if (active) setSnapshot({ generation, state: { status: 'ready', page } });
      },
      () => {
        if (active) setSnapshot({ generation, state: STATE_UNAVAILABLE });
      },
    );

    return () => {
      active = false;
      controller.abort();
    };
  }, [generation]);

  if (api === null) return STATE_UNAVAILABLE;
  if (snapshot !== null && snapshot.generation === generation) return snapshot.state;
  return STATE_LOADING;
}
