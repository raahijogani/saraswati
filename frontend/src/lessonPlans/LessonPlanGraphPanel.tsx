import { useId } from 'react';
import type { GraphApi } from '../api/graph';
import type { LearnerApi } from '../api/learner';
import type { LessonPlanSubgraphApi } from '../api/lessonPlanSubgraph';
import { useLessonPlanSubgraph, type LessonPlanSubgraphState } from './useLessonPlanSubgraph';
import { LessonPlanGraphContent } from './LessonPlanGraphContent';

export interface LessonPlanGraphPanelProps {
  readonly planId: string | null;
  readonly subgraphApi: Pick<LessonPlanSubgraphApi, 'getSubgraph'> | null;
  readonly conceptApi: Pick<GraphApi, 'getConcept'> | null;
  readonly learnerApi?: Pick<LearnerApi, 'getQualitative'> | null;
}

function resolveStatusMessage(state: LessonPlanSubgraphState): string {
  switch (state.status) {
    case 'unselected':
      return 'Choose a lesson plan to view its graph.';
    case 'loading':
      return 'Loading lesson-plan graph…';
    case 'unavailable':
      return 'Lesson-plan graph unavailable.';
    case 'ready':
      return '';
  }
}

export function LessonPlanGraphPanel({
  planId,
  subgraphApi,
  conceptApi,
  learnerApi,
}: LessonPlanGraphPanelProps): JSX.Element {
  const headingId = useId();
  const state = useLessonPlanSubgraph(subgraphApi, planId);
  const statusMessage = resolveStatusMessage(state);
  const isLoading = state.status === 'loading';

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-3 p-4 bg-background text-foreground font-serif"
    >
      <h2
        id={headingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        Lesson-plan graph
      </h2>

      <div
        role="status"
        aria-live="polite"
        aria-labelledby={headingId}
        className="text-xs text-foreground/70 font-serif"
      >
        {statusMessage}
      </div>

      <div
        aria-busy={isLoading}
        className="flex flex-col gap-2"
      >
        {state.status === 'ready' && (
          <LessonPlanGraphContent
            subgraph={state.subgraph}
            conceptApi={conceptApi}
            learnerApi={learnerApi}
          />
        )}
      </div>
    </section>
  );
}
