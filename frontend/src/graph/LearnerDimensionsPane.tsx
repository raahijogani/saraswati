import { useId } from 'react';

/**
 * Key identifiers for the five learner understanding dimensions per SPECS.md §2 and §4.
 */
export type LearnerDimensionKey =
  | 'recognition'
  | 'conceptual_intuition'
  | 'formal_derivation'
  | 'problem_solving'
  | 'retention';

export interface LearnerDimensionDisplay {
  readonly state: 'unknown' | 'not_applicable' | 'assessed';
  readonly description: string | null;
}

/**
 * Readonly discriminated union representing unselected, loading, unavailable,
 * or ready learner understanding dimensions pane state.
 */
export type LearnerDimensionsPaneState =
  | { readonly status: 'unselected' }
  | { readonly status: 'loading' }
  | { readonly status: 'unavailable' }
  | {
      readonly status: 'ready';
      readonly dimensions: Readonly<Record<LearnerDimensionKey, LearnerDimensionDisplay>>;
    };

/**
 * Readonly props for {@link LearnerDimensionsPane}.
 */
export interface LearnerDimensionsPaneProps {
  readonly state: LearnerDimensionsPaneState;
}

const DIMENSIONS = [
  ['recognition', 'Recognition'],
  ['conceptual_intuition', 'Conceptual intuition'],
  ['formal_derivation', 'Formal derivation'],
  ['problem_solving', 'Problem solving'],
  ['retention', 'Retention'],
] as const satisfies readonly (readonly [LearnerDimensionKey, string])[];

const STATE_LABELS: Readonly<Record<LearnerDimensionDisplay['state'], string>> = {
  unknown: 'Unknown',
  not_applicable: 'Not applicable',
  assessed: 'Assessed',
};

const STATUS_MESSAGES: Readonly<Record<LearnerDimensionsPaneState['status'], string>> = {
  unselected: 'No concept selected.',
  loading: 'Loading learner understanding…',
  unavailable: 'Learner understanding unavailable.',
  ready: '',
};

/** Renders already validated qualitative data; does not interpret or score it. */
export function LearnerDimensionsPane({ state }: LearnerDimensionsPaneProps): JSX.Element {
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
        Learner understanding
      </h2>

      <div
        role="status"
        aria-live="polite"
        className="text-xs text-foreground/70 font-serif"
      >
        {STATUS_MESSAGES[state.status]}
      </div>

      <div
        aria-busy={state.status === 'loading'}
        className="flex flex-col gap-2"
      >
        {state.status === 'ready' && (
          <dl className="flex flex-col gap-3 m-0">
            {DIMENSIONS.map(([key, label]) => {
              const item = state.dimensions[key];
              return (
                <div key={key} className="flex flex-col gap-0.5">
                  <dt className="text-xs font-semibold text-foreground">{label}</dt>
                  <dd className="m-0 flex flex-col gap-0.5">
                    <span className="text-xs text-foreground/70">{STATE_LABELS[item.state]}</span>
                    {Boolean(item.description?.trim()) && (
                      <p className="whitespace-pre-wrap break-words text-xs text-foreground/80 m-0">
                        {item.description}
                      </p>
                    )}
                  </dd>
                </div>
              );
            })}
          </dl>
        )}
      </div>
    </section>
  );
}
