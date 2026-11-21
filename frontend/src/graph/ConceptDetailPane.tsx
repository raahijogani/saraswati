import { useId } from 'react';
import type { GraphConceptDetail } from '../api/graph';

/**
 * State representation for {@link ConceptDetailPane}.
 *
 * Discriminated readonly union representing unselected, loading, unavailable,
 * or ready concept details.
 */
export type ConceptDetailPaneState =
  | { readonly status: 'unselected' }
  | { readonly status: 'loading' }
  | { readonly status: 'unavailable' }
  | { readonly status: 'ready'; readonly concept: GraphConceptDetail };

/**
 * Props for {@link ConceptDetailPane}.
 */
export interface ConceptDetailPaneProps {
  readonly state: ConceptDetailPaneState;
}

export const STATUS_MESSAGE_UNSELECTED = 'No concept selected.';
export const STATUS_MESSAGE_LOADING = 'Loading concept details…';
export const STATUS_MESSAGE_UNAVAILABLE = 'Concept details unavailable.';
export const EMPTY_DESCRIPTION_FALLBACK = 'No description provided.';

function resolveStatusMessage(state: ConceptDetailPaneState): string | null {
  switch (state.status) {
    case 'unselected':
      return STATUS_MESSAGE_UNSELECTED;
    case 'loading':
      return STATUS_MESSAGE_LOADING;
    case 'unavailable':
      return STATUS_MESSAGE_UNAVAILABLE;
    case 'ready':
      return null;
  }
}

/**
 * Standalone presentational React concept-detail pane for the graph view.
 *
 * Renders purely based on current props; caller owns selection, data retrieval,
 * and stale guards.
 *
 * Features:
 * - Native `<section>` labelled by a fixed visible `<h2>Concept details</h2>` heading.
 * - `useId` to guarantee unique heading IDs when multiple panes are rendered.
 * - Persistent polite live region (`role="status"`, `aria-live="polite"`) for concise
 *   status announcements across non-ready states.
 * - Separate content region carrying `aria-busy` during loading so screen-reader
 *   announcements are not suppressed.
 * - Plain text paragraph preserving line breaks via CSS without parsing raw HTML or Markdown.
 * - No exposed concept IDs, raw error dumps, fabricated mastery, or citations.
 */
export function ConceptDetailPane({ state }: ConceptDetailPaneProps): JSX.Element {
  const headingId = useId();
  const statusMessage = resolveStatusMessage(state);

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-3 p-4 bg-background text-foreground font-serif"
    >
      <h2
        id={headingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        Concept details
      </h2>

      <div
        role="status"
        aria-live="polite"
        className="text-xs text-foreground/70 font-serif"
      >
        {statusMessage}
      </div>

      <div
        aria-busy={state.status === 'loading'}
        className="flex flex-col gap-2"
      >
        {state.status === 'ready' && (
          <>
            <h3 className="text-sm font-semibold text-foreground">
              {state.concept.title}
            </h3>
            <p className="whitespace-pre-wrap text-xs text-foreground/80">
              {state.concept.description === ''
                ? EMPTY_DESCRIPTION_FALLBACK
                : state.concept.description}
            </p>
          </>
        )}
      </div>
    </section>
  );
}
