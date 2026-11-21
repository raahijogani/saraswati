import { useId, useMemo, useState } from 'react';
import type { GraphApi } from '../api/graph';
import { ConceptRootPicker } from './ConceptRootPicker';
import { useConceptCatalogPage, type ConceptCatalogPageState } from './useConceptCatalogPage';

export interface ConceptCatalogPanelProps {
  readonly api: Pick<GraphApi, 'listConcepts'> | null;
  readonly rootConceptId: string | null;
  readonly onChooseRoot: (conceptId: string) => void;
}

const STATUS_MESSAGE_LOADING = 'Loading concept catalog…';
const STATUS_MESSAGE_UNAVAILABLE = 'Concept catalog unavailable.';

interface CursorSnapshot {
  readonly scope: symbol;
  readonly cursor: string;
}

function resolveStatusMessage(status: ConceptCatalogPageState['status']): string {
  switch (status) {
    case 'loading':
      return STATUS_MESSAGE_LOADING;
    case 'unavailable':
      return STATUS_MESSAGE_UNAVAILABLE;
    case 'ready':
      return '';
  }
}

const BUTTON_CLASS =
  'rounded border border-foreground/20 bg-background px-2.5 py-1 text-xs font-serif text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus-visible:ring-1 focus-visible:ring-accent transition-colors aria-disabled:opacity-40 aria-disabled:cursor-not-allowed aria-disabled:hover:text-foreground/80 aria-disabled:hover:border-foreground/20';

export function ConceptCatalogPanel({
  api,
  rootConceptId,
  onChooseRoot,
}: ConceptCatalogPanelProps): JSX.Element {
  const headingId = useId();
  const apiScope = useMemo(() => Symbol(), [api]);
  const [cursorSnapshot, setCursorSnapshot] = useState<CursorSnapshot | null>(null);

  const currentCursor =
    cursorSnapshot !== null && cursorSnapshot.scope === apiScope
      ? cursorSnapshot.cursor
      : null;

  const pageState = useConceptCatalogPage(api, currentCursor);
  const statusMessage = resolveStatusMessage(pageState.status);

  const firstDisabled = api === null || currentCursor === null;
  const nextCursor = pageState.status === 'ready' ? pageState.page.next_cursor : null;
  const nextDisabled = nextCursor === null || nextCursor === currentCursor;

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-3 p-4 bg-background text-foreground font-serif"
    >
      <h2
        id={headingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        Concept catalog
      </h2>

      <div
        role="status"
        aria-live="polite"
        className="text-xs text-foreground/70 font-serif"
      >
        {statusMessage}
      </div>

      <nav
        aria-label="Concept catalog pages"
        className="flex items-center gap-2"
      >
        <button
          type="button"
          aria-disabled={firstDisabled}
          onClick={() => { if (!firstDisabled) setCursorSnapshot(null); }}
          className={BUTTON_CLASS}
        >
          First page
        </button>
        <button
          type="button"
          aria-disabled={nextDisabled}
          onClick={() => { if (!nextDisabled) setCursorSnapshot({ scope: apiScope, cursor: nextCursor }); }}
          className={BUTTON_CLASS}
        >
          Next page
        </button>
      </nav>

      <div
        aria-busy={pageState.status === 'loading'}
        className="flex flex-col gap-2"
      >
        {pageState.status === 'ready' && (
          <ConceptRootPicker
            items={pageState.page.items}
            rootConceptId={rootConceptId}
            onChooseRoot={onChooseRoot}
          />
        )}
      </div>
    </section>
  );
}
