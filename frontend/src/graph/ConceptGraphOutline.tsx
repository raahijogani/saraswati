import { useId } from 'react';
import type { components } from '../api/generated/v1';
import type { GraphElementInput } from './graphElements';

type EdgeType = components['schemas']['EdgeType'];

const EDGE_TYPE_LABELS: Readonly<Record<EdgeType, string>> = {
  prerequisite_of: 'Prerequisite of',
  implies: 'Implies',
  derived_from: 'Derived from',
  generalizes: 'Generalizes',
  analogous_to: 'Analogous to',
  applied_in: 'Applied in',
} as const;

export interface ConceptGraphOutlineProps {
  readonly graph: GraphElementInput;
  readonly selectedConceptId?: string | null;
  readonly currentConceptId?: string | null;
  readonly onSelectConcept: (conceptId: string) => void;
  readonly focusTargetPrefix?: string;
}

export function ConceptGraphOutline({
  graph,
  selectedConceptId,
  currentConceptId,
  onSelectConcept,
  focusTargetPrefix,
}: ConceptGraphOutlineProps): JSX.Element {
  const headingId = useId();
  const relationshipsHeadingId = useId();

  const nodeTitleById = new Map<string, string>();
  for (const node of graph.nodes) {
    nodeTitleById.set(node.id, node.title.trim() ? node.title : 'Untitled concept');
  }

  const isSelectedVisible =
    selectedConceptId != null && nodeTitleById.has(selectedConceptId);

  const incidentEdges = isSelectedVisible
    ? graph.edges.filter(
        (edge) =>
          edge.source_concept_id === selectedConceptId ||
          edge.target_concept_id === selectedConceptId,
      )
    : [];

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-4 p-4 bg-background text-foreground font-serif"
    >
      <h2
        id={headingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        Graph concepts
      </h2>

      {graph.nodes.length === 0 ? (
        <p className="text-xs text-foreground/70">No concepts to display.</p>
      ) : (
        <>
          <ul role="list" className="flex flex-col gap-1.5 list-none p-0 m-0">
            {graph.nodes.map((node, index) => {
              const isSelected = selectedConceptId === node.id;
              const isCurrent = currentConceptId === node.id;

              return (
                <li
                  key={node.id}
                  className="flex items-center gap-2 flex-wrap text-xs"
                >
                  <button
                    type="button"
                    onClick={() => onSelectConcept(node.id)}
                    aria-pressed={isSelected}
                    aria-current={isCurrent ? 'step' : undefined}
                    data-focus-target={
                      focusTargetPrefix === undefined ? undefined : `${focusTargetPrefix}-${index + 1}`
                    }
                    data-focus-target-order={
                      focusTargetPrefix === undefined ? undefined : index + 2
                    }
                    className="text-left underline decoration-foreground/30 hover:decoration-accent hover:text-accent focus:outline-none focus-visible:ring-1 focus-visible:ring-accent rounded px-1 py-0.5 text-foreground transition-colors font-serif"
                  >
                    {nodeTitleById.get(node.id)}
                  </button>
                  {isSelected && (
                    <span className="text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded bg-accent/20 text-accent font-semibold">
                      Selected
                    </span>
                  )}
                  {isCurrent && (
                    <span className="text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded bg-foreground/10 text-foreground/80 font-semibold">
                      Current
                    </span>
                  )}
                </li>
              );
            })}
          </ul>

          <section
            aria-labelledby={relationshipsHeadingId}
            className="flex flex-col gap-2 pt-3 border-t border-foreground/20"
          >
            <h3
              id={relationshipsHeadingId}
              className="text-xs uppercase tracking-widest text-accent font-bold"
            >
              Selected concept relationships
            </h3>

            {!isSelectedVisible ? (
              <p className="text-xs text-foreground/70">Select a concept to see its relationships.</p>
            ) : incidentEdges.length === 0 ? (
              <p className="text-xs text-foreground/70">No relationships in this view.</p>
            ) : (
              <ul role="list" className="flex flex-col gap-1 list-none p-0 m-0">
                {incidentEdges.map((edge) => (
                  <li key={edge.id} className="text-xs text-foreground/80 font-serif">
                    <span>{nodeTitleById.get(edge.source_concept_id)}</span>{' '}
                    <span aria-hidden="true">→</span>{' '}
                    <span className="sr-only">to</span>{' '}
                    <span>{nodeTitleById.get(edge.target_concept_id)}</span>
                    {' — '}
                    <span>{EDGE_TYPE_LABELS[edge.edge_type]}</span>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </section>
  );
}
