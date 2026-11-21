import { useEffect, useMemo, useState } from 'react';
import type { GraphApi } from '../api/graph';
import type { ConceptDetailPaneState } from './ConceptDetailPane';

interface SelectionGeneration {
  readonly api: Pick<GraphApi, 'getConcept'> | null;
  readonly conceptId: string | null;
}

interface ResultSnapshot {
  readonly generation: SelectionGeneration;
  readonly state: ConceptDetailPaneState;
}

const STATE_UNSELECTED: ConceptDetailPaneState = Object.freeze({ status: 'unselected' });
const STATE_LOADING: ConceptDetailPaneState = Object.freeze({ status: 'loading' });
const STATE_UNAVAILABLE: ConceptDetailPaneState = Object.freeze({ status: 'unavailable' });

/**
 * Bounded React hook for loading and tracking details for a selected concept.
 *
 * Guarantees:
 * - Null `conceptId` immediately resolves to `unselected` without triggering a fetch.
 * - Non-null `conceptId` with null `api` immediately resolves to `unavailable` without triggering a fetch.
 * - Non-null selection immediately returns `loading` during render (not only after effect flush).
 * - Per-selection generation identity derived from `useMemo([api, conceptId])` prevents stale
 *   rendering across selection changes and adapter replacements, even when revisiting a previous selection.
 * - Fresh `AbortController` per effect run with method receiver preserved on `api.getConcept(id, signal)`.
 * - Synchronous cleanup marks the run inactive before calling `abort()`, protecting against adapters
 *   that resolve synchronously or ignore signals.
 * - Handles both synchronous throws and asynchronous rejections by transitioning to fixed `unavailable`
 *   with no leaked diagnostic data.
 * - Under React StrictMode or concurrent runs, discarded/cleaned-up runs never write state or overwrite results.
 * - Callers should keep the adapter identity stable across ordinary rerenders.
 */
export function useConceptDetail(
  api: Pick<GraphApi, 'getConcept'> | null,
  conceptId: string | null,
): ConceptDetailPaneState {
  const generation = useMemo<SelectionGeneration>(() => ({ api, conceptId }), [api, conceptId]);
  const [snapshot, setSnapshot] = useState<ResultSnapshot | null>(null);

  useEffect(() => {
    const { api: currentApi, conceptId: currentConceptId } = generation;
    if (currentApi === null || currentConceptId === null) {
      return;
    }

    let active = true;
    const controller = new AbortController();

    let request: ReturnType<GraphApi['getConcept']>;
    try {
      request = Promise.resolve(currentApi.getConcept(currentConceptId, controller.signal));
    } catch {
      // Defer synchronous failures too, so replayed effects can clean up first.
      request = Promise.reject();
    }
    void request.then(
      (concept) => {
        if (active) {
          setSnapshot({ generation, state: { status: 'ready', concept } });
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
