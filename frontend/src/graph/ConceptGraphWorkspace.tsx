import { useCallback, useId, useMemo, useState } from 'react';
import type { GraphApi } from '../api/graph';
import type { GraphNeighborhoodApi } from '../api/graphNeighborhood';
import { ConceptCatalogPanel } from './ConceptCatalogPanel';
import { ConceptNeighborhoodView } from './ConceptNeighborhoodView';

/**
 * Readonly props for {@link ConceptGraphWorkspace}.
 *
 * API identity represents an immutable access scope. Callers must replace
 * adapters on account, backend, or session boundaries (not mutate them in place),
 * and keep them stable across normal component rerenders. The adapter pair is
 * treated as a single unified access scope; neither adapter is queried when either
 * is null.
 */
export interface ConceptGraphWorkspaceProps {
  readonly conceptApi: GraphApi | null;
  readonly neighborhoodApi: GraphNeighborhoodApi | null;
  readonly currentConceptId?: string | null;
}

interface RootSnapshot {
  readonly scope: symbol;
  readonly rootConceptId: string;
}

const STATUS_UNAVAILABLE = 'Knowledge graph unavailable.';

/** Composes the paginated catalog and bounded, explicitly selected neighborhood. */
export function ConceptGraphWorkspace({
  conceptApi,
  neighborhoodApi,
  currentConceptId,
}: ConceptGraphWorkspaceProps): JSX.Element {
  const headingId = useId();
  const scope = useMemo(() => Symbol(), [conceptApi, neighborhoodApi]);
  const [rootSnapshot, setRootSnapshot] = useState<RootSnapshot | null>(null);

  const rootConceptId =
    rootSnapshot !== null && rootSnapshot.scope === scope
      ? rootSnapshot.rootConceptId
      : null;

  const handleChooseRoot = useCallback(
    (conceptId: string) => {
      setRootSnapshot({ scope, rootConceptId: conceptId });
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
        Knowledge graph
      </h2>
      {conceptApi === null || neighborhoodApi === null ? (
        <div role="status" aria-live="polite" className="text-xs text-foreground/70">
          {STATUS_UNAVAILABLE}
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,22.5rem)_minmax(0,1fr)] gap-6 items-start">
          <ConceptCatalogPanel
            api={conceptApi}
            rootConceptId={rootConceptId}
            onChooseRoot={handleChooseRoot}
          />
          <ConceptNeighborhoodView
            neighborhoodApi={neighborhoodApi}
            conceptApi={conceptApi}
            rootConceptId={rootConceptId}
            currentConceptId={currentConceptId}
          />
        </div>
      )}
    </section>
  );
}
