import { useId, useRef, useState } from 'react';
import type { LessonContent } from '../lesson/KaTeXLessonRenderer';
import { KaTeXLessonRenderer } from '../lesson/KaTeXLessonRenderer';

export type TeachingRequestStatus = 'pending' | 'failed' | 'unavailable' | 'completed';

export interface TeachingDataState<T> {
  readonly planId: string;
  readonly status: TeachingRequestStatus;
  readonly data?: T | null;
}

export interface AssessmentOption {
  readonly id: string;
  readonly label: string;
}

export type AssessmentPrompt =
  | {
      readonly id: string;
      readonly format: 'multiple-choice';
      readonly question: string;
      readonly options: readonly AssessmentOption[];
    }
  | {
      readonly id: string;
      readonly format: 'free-response';
      readonly question: string;
    };

export interface TeachingAssessmentPanelProps {
  readonly planId: string;
  readonly lessonState: TeachingDataState<LessonContent>;
  readonly assessmentState: TeachingDataState<AssessmentPrompt>;
}

interface RetainedData<T> {
  readonly planId: string;
  readonly data: T | null;
}

interface LearnerDraft {
  readonly answer: string;
  readonly reasoning: string;
}

const EMPTY_DRAFT: LearnerDraft = Object.freeze({ answer: '', reasoning: '' });

function getStatusMessage(
  kind: 'teaching' | 'assessment',
  state: TeachingDataState<unknown>,
): string {
  switch (state.status) {
    case 'pending':
      return `${kind === 'teaching' ? 'Teaching' : 'Assessment'} is pending.`;
    case 'failed':
      return `${kind === 'teaching' ? 'Teaching' : 'Assessment'} request failed.`;
    case 'unavailable':
      return kind === 'teaching'
        ? 'Grounded teaching content is unavailable.'
        : 'Assessment questions are unavailable.';
    case 'completed':
      return state.data == null
        ? `${kind === 'teaching' ? 'Teaching' : 'Assessment'} completed, but no ${kind === 'teaching' ? 'lesson content' : 'question'} was returned.`
        : '';
  }
}

const TEXT_FIELD_CLASS =
  'w-full rounded border border-foreground/30 bg-background px-2 py-1.5 text-xs text-foreground focus:outline-none focus:border-accent focus:ring-1 focus:ring-accent';

export function TeachingAssessmentPanel({
  planId,
  lessonState,
  assessmentState,
}: TeachingAssessmentPanelProps): JSX.Element {
  const headingId = useId();
  const lessonHeadingId = useId();
  const assessmentHeadingId = useId();
  const assessmentStatusId = useId();
  const answerId = useId();
  const reasoningId = useId();
  const [drafts, setDrafts] = useState<Readonly<Record<string, LearnerDraft>>>({});
  const retainedLesson = useRef<RetainedData<LessonContent> | null>(null);
  const retainedAssessment = useRef<RetainedData<AssessmentPrompt> | null>(null);

  const currentLessonState: TeachingDataState<LessonContent> =
    lessonState.planId === planId ? lessonState : { planId, status: 'pending' };
  const currentAssessmentState: TeachingDataState<AssessmentPrompt> =
    assessmentState.planId === planId ? assessmentState : { planId, status: 'pending' };
  if (currentLessonState.data !== undefined) {
    retainedLesson.current = { planId, data: currentLessonState.data };
  } else if (currentLessonState.status !== 'pending') {
    retainedLesson.current = null;
  }
  if (currentAssessmentState.data !== undefined) {
    retainedAssessment.current = { planId, data: currentAssessmentState.data };
  } else if (currentAssessmentState.status !== 'pending') {
    retainedAssessment.current = null;
  }
  const lesson = currentLessonState.status === 'pending' && currentLessonState.data === undefined
    ? retainedLesson.current?.planId === planId ? retainedLesson.current.data : null
    : currentLessonState.data ?? null;
  const assessment = currentAssessmentState.status === 'pending' && currentAssessmentState.data === undefined
    ? retainedAssessment.current?.planId === planId ? retainedAssessment.current.data : null
    : currentAssessmentState.data ?? null;
  const lessonStatus = getStatusMessage('teaching', currentLessonState);
  const assessmentStatus = getStatusMessage('assessment', currentAssessmentState);
  const prompt = assessment;
  const draft = prompt === null ? EMPTY_DRAFT : drafts[prompt.id] ?? EMPTY_DRAFT;

  const updateDraft = (update: Partial<LearnerDraft>): void => {
    if (prompt === null) return;
    setDrafts((current) => ({
      ...current,
      [prompt.id]: { ...(current[prompt.id] ?? EMPTY_DRAFT), ...update },
    }));
  };

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-4 border-t border-foreground/20 pt-4 font-serif"
    >
      <h2
        id={headingId}
        className="text-xs uppercase tracking-widest text-accent font-bold"
      >
        Teaching and assessment
      </h2>

      <section aria-labelledby={lessonHeadingId} aria-busy={currentLessonState.status === 'pending'}>
        <h3
          id={lessonHeadingId}
          className="mb-2 text-xs uppercase tracking-wider text-foreground/80 font-bold"
        >
          Teaching
        </h3>
        <p role="status" aria-live="polite" aria-atomic="true" className="text-xs text-foreground/70">
          {lessonStatus}
        </p>
        {lesson != null && (
          <KaTeXLessonRenderer lesson={lesson} />
        )}
      </section>

      <section
        aria-labelledby={assessmentHeadingId}
        aria-busy={currentAssessmentState.status === 'pending'}
        className="flex flex-col gap-2"
      >
        <h3
          id={assessmentHeadingId}
          className="text-xs uppercase tracking-wider text-foreground/80 font-bold"
        >
          Assessment
        </h3>
        <p id={assessmentStatusId} role="status" aria-live="polite" aria-atomic="true" className="text-xs text-foreground/70">
          {assessmentStatus || 'Your response is a draft; it has not been submitted or evaluated.'}
        </p>

        {prompt !== null && (
          <div className="flex flex-col gap-3">
            {prompt.format === 'multiple-choice' ? (
              <fieldset className="flex flex-col gap-2">
                <legend className="mb-1 text-xs text-foreground">{prompt.question}</legend>
                {prompt.options.map((option, index) => {
                  const optionId = `${answerId}-${index}`;
                  return (
                    <label key={option.id} htmlFor={optionId} className="flex items-start gap-2 text-xs text-foreground">
                      <input
                        id={optionId}
                        type="radio"
                        name={`${answerId}-${prompt.id}`}
                        value={option.id}
                        checked={draft.answer === option.id}
                        onChange={() => updateDraft({ answer: option.id })}
                        aria-describedby={assessmentStatusId}
                        data-focus-target={`assessment-choice-${index}`}
                        data-focus-target-order={10 + index}
                        className="accent-accent focus:outline-none focus-visible:ring-1 focus-visible:ring-accent"
                      />
                      <span>{option.label}</span>
                    </label>
                  );
                })}
              </fieldset>
            ) : (
              <div className="flex flex-col gap-1">
                <label htmlFor={answerId} className="text-xs text-foreground">
                  {prompt.question} Your answer
                </label>
                <textarea
                  id={answerId}
                  value={draft.answer}
                  onChange={(event) => updateDraft({ answer: event.currentTarget.value })}
                  rows={3}
                  aria-describedby={assessmentStatusId}
                  data-focus-target="assessment-answer"
                  data-focus-target-order="10"
                  className={TEXT_FIELD_CLASS}
                />
              </div>
            )}

            <div className="flex flex-col gap-1">
              <label htmlFor={reasoningId} className="text-xs text-foreground">
                Explain your reasoning
              </label>
              <textarea
                id={reasoningId}
                value={draft.reasoning}
                onChange={(event) => updateDraft({ reasoning: event.currentTarget.value })}
                rows={3}
                aria-describedby={assessmentStatusId}
                data-focus-target="assessment-reasoning"
                data-focus-target-order={prompt.format === 'multiple-choice' ? 20 : 11}
                className={TEXT_FIELD_CLASS}
              />
            </div>
            <p className="text-xs text-foreground/60">
              Draft only. No answer evaluation or progress update is available.
            </p>
          </div>
        )}
      </section>
    </section>
  );
}
