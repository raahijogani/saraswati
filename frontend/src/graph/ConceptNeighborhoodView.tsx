import { useCallback, useId, useMemo, useState } from 'react';
import type { GraphNeighborhoodApi } from '../api/graphNeighborhood';
import type { GraphApi } from '../api/graph';
import type { LearnerApi } from '../api/learner';
import { useGraphNeighborhood, type GraphNeighborhoodState } from './useGraphNeighborhood';
import { useConceptDetail } from './useConceptDetail';
import { useLearnerDimensions } from './useLearnerDimensions';
import { ConceptGraphCanvas } from './ConceptGraphCanvas';
import { ConceptGraphOutline } from './ConceptGraphOutline';
import { ConceptDetailPane } from './ConceptDetailPane';
import { LearnerDimensionsPane } from './LearnerDimensionsPane';

/**
 * Readonly props for {@link ConceptNeighborhoodView}.
 *
 * Callers must use stable adapters for the same account/backend across normal
 * component rerenders and replace all affected adapters on access-scope changes.
 */
export interface ConceptNeighborhoodViewProps {
  readonly neighborhoodApi: Pick<GraphNeighborhoodApi, 'getNeighborhood'> | null;
  readonly conceptApi: Pick<GraphApi, 'getConcept'> | null;
  readonly rootConceptId: string | null;
  readonly currentConceptId?: string | null;
  readonly learnerApi?: Pick<LearnerApi, 'getQualitative'> | null;
}

const STATUS_UNSELECTED = 'Choose a starting concept to explore its neighborhood.';
const STATUS_LOADING = 'Loading concept neighborhood…';
const STATUS_UNAVAILABLE = 'Concept neighborhood unavailable.';
const STATUS_TRUNCATED = 'Showing a limited neighborhood.';

function resolveNeighborhoodStatusMessage(state: GraphNeighborhoodState): string {
  switch (state.status) {
    case 'unselected':
      return STATUS_UNSELECTED;
    case 'loading':
      return STATUS_LOADING;
    case 'unavailable':
      return STATUS_UNAVAILABLE;
    case 'ready':
      return state.neighborhood.truncated ? STATUS_TRUNCATED : '';
  }
}

interface SelectionSnapshot {
  readonly scope: symbol;
  readonly conceptId: string;
}

/**
 * Standalone authorized graph view composing neighborhood loader, visual canvas,
 * relationship outline, and concept detail pane for a parent-controlled root.
 */
export function ConceptNeighborhoodView({
  neighborhoodApi,
  conceptApi,
  rootConceptId,
  currentConceptId,
  learnerApi,
}: ConceptNeighborhoodViewProps): JSX.Element {
  const headingId = useId();

  // Keep an identity token rather than holding old API adapters in selection state.
  const scope = useMemo(() => Symbol(), [rootConceptId, neighborhoodApi, conceptApi]);

  const [selectionSnapshot, setSelectionSnapshot] = useState<SelectionSnapshot | null>(null);

  const selectedConceptId =
    selectionSnapshot !== null && selectionSnapshot.scope === scope
      ? selectionSnapshot.conceptId
      : rootConceptId;

  const neighborhoodState = useGraphNeighborhood(neighborhoodApi, rootConceptId);

  const effectiveDetailConceptId =
    neighborhoodState.status === 'ready' ? selectedConceptId : null;

  const detailState = useConceptDetail(conceptApi, effectiveDetailConceptId);
  const learnerState = useLearnerDimensions(learnerApi ?? null, effectiveDetailConceptId);

  const handleSelectConcept = useCallback(
    (conceptId: string) => {
      setSelectionSnapshot({ scope, conceptId });
    },
    [scope],
  );

  const statusMessage = resolveNeighborhoodStatusMessage(neighborhoodState);

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-4 p-4 bg-background text-foreground font-serif"
    >
      <h2
        id={headingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        Concept neighborhood
      </h2>

      <div
        role="status"
        aria-live="polite"
        className="text-xs text-foreground/70 font-serif"
      >
        {statusMessage}
      </div>

      <div
        aria-busy={neighborhoodState.status === 'loading'}
        className="flex flex-col gap-4"
      >
        {neighborhoodState.status === 'ready' && (
          <>
            <ConceptGraphCanvas
              graph={neighborhoodState.neighborhood}
              selectedConceptId={selectedConceptId}
              currentConceptId={currentConceptId}
            />
            <ConceptGraphOutline
              graph={neighborhoodState.neighborhood}
              selectedConceptId={selectedConceptId}
              currentConceptId={currentConceptId}
              onSelectConcept={handleSelectConcept}
            />
          </>
        )}
      </div>

      <ConceptDetailPane state={detailState} />
      {learnerApi != null && <LearnerDimensionsPane state={learnerState} />}
    </section>
  );
}
