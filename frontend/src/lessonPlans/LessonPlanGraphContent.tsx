import { useCallback, useId, useMemo, useState } from 'react';
import type { LessonPlanSubgraph } from '../api/lessonPlanSubgraph';
import type { GraphApi } from '../api/graph';
import type { LearnerApi } from '../api/learner';
import { ConceptGraphCanvas } from '../graph/ConceptGraphCanvas';
import { ConceptGraphOutline } from '../graph/ConceptGraphOutline';
import { ConceptDetailPane } from '../graph/ConceptDetailPane';
import { LearnerDimensionsPane } from '../graph/LearnerDimensionsPane';
import { useConceptDetail } from '../graph/useConceptDetail';
import { useLearnerDimensions } from '../graph/useLearnerDimensions';

export interface LessonPlanGraphContentProps {
  readonly subgraph: LessonPlanSubgraph;
  readonly conceptApi: Pick<GraphApi, 'getConcept'> | null;
  readonly learnerApi?: Pick<LearnerApi, 'getQualitative'> | null;
}

interface SelectionSnapshot {
  readonly scope: symbol;
  readonly conceptId: string;
}

export function LessonPlanGraphContent({
  subgraph,
  conceptApi,
  learnerApi,
}: LessonPlanGraphContentProps): JSX.Element {
  const headingId = useId();

  const planTitle = subgraph.plan.title.trim() ? subgraph.plan.title : 'Untitled lesson plan';
  // The validated subgraph always lists its target first.
  const targetNode = subgraph.nodes[0];
  const targetTitle =
    targetNode && targetNode.title.trim() ? targetNode.title : 'Untitled concept';

  const scope = useMemo(() => Symbol(), [subgraph, conceptApi, learnerApi]);
  const [selectionSnapshot, setSelectionSnapshot] = useState<SelectionSnapshot | null>(null);

  const selectedConceptId =
    selectionSnapshot !== null && selectionSnapshot.scope === scope
      ? selectionSnapshot.conceptId
      : null;

  const detailState = useConceptDetail(conceptApi, selectedConceptId);
  const learnerState = useLearnerDimensions(learnerApi ?? null, selectedConceptId);

  const handleSelectConcept = useCallback(
    (conceptId: string) => {
      setSelectionSnapshot({ scope, conceptId });
    },
    [scope],
  );

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-4 p-4 bg-background text-foreground font-serif"
    >
      <h2
        id={headingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        {planTitle}
      </h2>

      <dl className="flex items-center gap-2 text-xs text-foreground/80">
        <dt className="font-semibold text-accent">Target concept</dt>
        <dd>{targetTitle}</dd>
      </dl>

      <div
        role="status"
        aria-live="polite"
        className="text-xs text-foreground/70 font-serif"
      >
        {subgraph.truncated ? 'Showing a limited lesson-plan graph.' : ''}
      </div>

      <ConceptGraphCanvas
        graph={subgraph}
        selectedConceptId={selectedConceptId}
      />
      <ConceptGraphOutline
        graph={subgraph}
        selectedConceptId={selectedConceptId}
        onSelectConcept={handleSelectConcept}
      />

      <ConceptDetailPane state={detailState} />
      {learnerApi != null && <LearnerDimensionsPane state={learnerState} />}
    </section>
  );
}
