import { useId } from 'react';
import type { GraphConceptPage } from '../api/graph';

export interface ConceptRootPickerProps {
  readonly items: readonly GraphConceptPage['items'][number][];
  readonly rootConceptId: string | null;
  readonly onChooseRoot: (conceptId: string) => void;
}

export function ConceptRootPicker({
  items,
  rootConceptId,
  onChooseRoot,
}: ConceptRootPickerProps): JSX.Element {
  const headingId = useId();

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-3 p-4 bg-background text-foreground font-serif"
    >
      <h2
        id={headingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        Choose a graph starting concept
      </h2>

      {items.length === 0 ? (
        <p className="text-xs text-foreground/70">No concepts on this page.</p>
      ) : (
        <ul role="list" className="flex flex-col gap-1.5 list-none p-0 m-0">
          {items.map((item) => {
            const isRoot = rootConceptId !== null && item.id === rootConceptId;
            const displayTitle = item.title.trim() ? item.title : 'Untitled concept';

            return (
              <li
                key={item.id}
                className="flex items-center gap-2 flex-wrap text-xs"
              >
                <button
                  type="button"
                  onClick={() => onChooseRoot(item.id)}
                  aria-pressed={isRoot}
                  className="text-left underline decoration-foreground/30 hover:decoration-accent hover:text-accent focus:outline-none focus-visible:ring-1 focus-visible:ring-accent rounded px-1 py-0.5 text-foreground transition-colors font-serif"
                >
                  {displayTitle}
                </button>
                {isRoot && (
                  <span className="text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded bg-accent/20 text-accent font-semibold">
                    Graph root
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
