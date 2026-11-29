import { useEffect, useId, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import type {
  TeachingCitation,
  TeachingOutcome,
  TeachingSession,
  TeachingSessionApi,
  TeachingTurnKind,
  TeachingAssessmentFormat,
  TeachingLearnerUpdate,
  TeachingArtifactResult,
} from '../api/teachingSessions';
import { ArtifactReferencePanel, type ArtifactReference } from '../artifacts/ArtifactReferencePanel';

interface TeachingSessionPanelProps {
  readonly api: TeachingSessionApi;
  readonly planId: string;
}

const BUTTON_CLASS =
  'rounded border border-foreground/20 bg-background px-2.5 py-1 text-xs font-serif text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus-visible:ring-1 focus-visible:ring-accent disabled:opacity-40';

function outcomeMessage(outcome: TeachingOutcome | null, session: TeachingSession | null): string {
  if (outcome?.status === 'sources_needed') {
    return 'Sources needed: no approved document evidence was available, so no teaching turn was generated.';
  }
  if (outcome?.status === 'grounding_pause') {
    return 'Grounding paused: retrieved evidence could not safely support this turn.';
  }
  if (outcome?.status === 'provider_failure') {
    return 'AI provider unavailable or returned invalid output. The session is paused; no turn was generated.';
  }
  if (outcome?.status === 'cancelled' || session?.status === 'cancelled') {
    return 'Teaching session cancelled.';
  }
  if (session?.status === 'completed') return 'Teaching session completed.';
  if (session?.status === 'paused') return 'Teaching session paused.';
  if (session === null) return 'No teaching session started.';
  return 'Session active. Teaching content is generated only when grounded evidence and the AI provider are available.';
}

export function TeachingSessionPanel({ api, planId }: TeachingSessionPanelProps): JSX.Element {
  const headingId = useId();
  const answerId = useId();
  const reasoningId = useId();
  const [session, setSession] = useState<TeachingSession | null>(null);
  const [outcome, setOutcome] = useState<TeachingOutcome | null>(null);
  const [turnKind, setTurnKind] = useState<TeachingTurnKind>('teaching');
  const [format, setFormat] = useState<TeachingAssessmentFormat>('free_response');
  const [answer, setAnswer] = useState('');
  const [reasoning, setReasoning] = useState('');
  const [learnerUpdate, setLearnerUpdate] = useState<TeachingLearnerUpdate | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [artifactResult, setArtifactResult] = useState<TeachingArtifactResult | null>(null);
  const [artifactBusy, setArtifactBusy] = useState(false);
  const [artifactError, setArtifactError] = useState(false);
  const [renderAnimation, setRenderAnimation] = useState(false);
  const requestRef = useRef<AbortController | null>(null);
  const scopeRef = useRef(Symbol());

  useEffect(() => {
    const scope = Symbol();
    scopeRef.current = scope;
    setSession(null);
    setOutcome(null);
    setAnswer('');
    setReasoning('');
    setLearnerUpdate(null);
    setBusy(false);
    setError(false);
    setArtifactResult(null);
    setArtifactBusy(false);
    setArtifactError(false);
    setRenderAnimation(false);
    return () => {
      if (scopeRef.current === scope) scopeRef.current = Symbol();
      requestRef.current?.abort();
      requestRef.current = null;
    };
  }, [api, planId]);

  const run = async (operation: (signal: AbortSignal) => Promise<TeachingSession | { session: TeachingSession; outcome: TeachingOutcome }>) => {
    if (busy) return;
    setBusy(true);
    setError(false);
    const scope = scopeRef.current;
    const controller = new AbortController();
    requestRef.current = controller;
    try {
      const result = await operation(controller.signal);
      if (scopeRef.current !== scope || controller.signal.aborted) return;
      if ('outcome' in result) {
        setSession(result.session);
        setOutcome(result.outcome);
        setLearnerUpdate(null);
      } else {
        setSession(result);
      }
    } catch {
      if (scopeRef.current === scope && !controller.signal.aborted) setError(true);
    } finally {
      if (scopeRef.current === scope) setBusy(false);
      if (requestRef.current === controller) requestRef.current = null;
    }
  };

  const currentTurn = session === null ? null : session.turns[session.turns.length - 1] ?? null;
  const canAnswer =
    (session?.status === 'active' || session?.status === 'completed') &&
    currentTurn !== null &&
    (currentTurn.turn_kind === 'probe' || currentTurn.turn_kind === 'quiz') &&
    learnerUpdate === null;

  const submitAnswer = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (session === null || !canAnswer || answer.length < 1) return;
    setBusy(true);
    setError(false);
    const scope = scopeRef.current;
    const controller = new AbortController();
    requestRef.current = controller;
    try {
      const result = await api.answer(
        session.session_id,
        answer,
        reasoning || undefined,
        controller.signal,
      );
      if (scopeRef.current !== scope || controller.signal.aborted) return;
      setSession(result.session);
      setLearnerUpdate(result.learner_update);
      setAnswer('');
      setReasoning('');
    } catch {
      if (scopeRef.current === scope && !controller.signal.aborted) setError(true);
    } finally {
      if (scopeRef.current === scope) setBusy(false);
      if (requestRef.current === controller) requestRef.current = null;
    }
  };

  const requestArtifact = async () => {
    if (
      busy ||
      artifactBusy ||
      session === null ||
      currentTurn === null ||
      api.generateArtifact === undefined
    ) return;
    setArtifactBusy(true);
    setArtifactError(false);
    const scope = scopeRef.current;
    const controller = new AbortController();
    requestRef.current = controller;
    try {
      const result = await api.generateArtifact(
        session.session_id,
        currentTurn.turn_id,
        session.version,
        renderAnimation,
        controller.signal,
      );
      if (scopeRef.current !== scope || controller.signal.aborted) return;
      setArtifactResult(result);
    } catch {
      if (scopeRef.current === scope && !controller.signal.aborted) setArtifactError(true);
    } finally {
      if (scopeRef.current === scope) setArtifactBusy(false);
      if (requestRef.current === controller) requestRef.current = null;
    }
  };

  const artifactReference: ArtifactReference | null =
    artifactResult?.status === 'completed' && artifactResult.artifact !== null && artifactResult.plot !== null
      ? {
          id: artifactResult.artifact.artifact_id,
          kind: artifactResult.plot.type === 'diagram' ? 'diagram' : 'plot',
          title: artifactResult.plot.title ?? 'Generated visualization',
          generation: scopeRef.current,
          plot: artifactResult.plot,
        }
      : null;
  const artifactStatus =
    artifactError
      ? 'Visualization unavailable. No provider details or source payload were retained.'
      : artifactBusy
        ? renderAnimation
          ? 'Generating a bounded, source-grounded visualization and requesting bounded animation rendering.'
          : 'Generating a bounded, source-grounded visualization.'
        : artifactResult?.status === 'paused'
          ? artifactResult.reason === 'sources_needed'
            ? 'Visualization paused: approved source citations are required.'
            : 'Visualization paused: provider-backed artifact generation is disabled.'
          : artifactResult?.status === 'unavailable'
            ? 'Visualization unavailable. No artifact was generated.'
            : artifactResult?.status === 'cancelled'
              ? 'Visualization rendering was cancelled; no artifact was stored.'
              : artifactResult?.status === 'completed'
                ? artifactResult.render_status === 'unavailable'
                  ? 'Validated declarative visualization is available; animation rendering is unavailable for this artifact or is not configured.'
                  : artifactResult.render_status === 'timed_out'
                    ? 'Validated declarative visualization is available; bounded animation rendering timed out.'
                    : artifactResult.render_status === 'failed'
                      ? 'Validated declarative visualization is available; animation rendering failed safely.'
                      : artifactResult.render_status === 'completed'
                        ? 'Validated declarative visualization is available; rendering completed, but animation media is not served here.'
                        : 'Validated declarative visualization is available.'
                : 'No visualization requested.';

  const isPaused = session?.status === 'paused';
  const canResume = isPaused && session?.last_outcome?.is_resumable === true;

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-3 border border-foreground/20 p-3">
      <h2 id={headingId} className="text-xs uppercase tracking-widest text-accent font-bold">
        Grounded teaching session
      </h2>
      <p role="status" aria-live="polite" aria-atomic="true" className="text-xs text-foreground/70">
        {error ? 'Teaching session unavailable. No answer or provider details were retained.' : outcomeMessage(outcome, session)}
      </p>
      {session === null ? (
        <button
          type="button"
          disabled={busy}
          onClick={() => void run((signal) => api.create(planId, signal))}
          className={`${BUTTON_CLASS} self-start`}
        >
          Start teaching session
        </button>
      ) : (
        <>
          <p className="text-[11px] text-foreground/60">
            Session {session.session_id} · {session.turns.length} generated turn{session.turns.length === 1 ? '' : 's'}
          </p>
          {currentTurn !== null && (
            <article aria-label={`${currentTurn.turn_kind} turn`} className="flex flex-col gap-2">
              <h3 className="text-xs font-bold capitalize">{currentTurn.turn_kind}</h3>
              <p className="whitespace-pre-wrap text-sm">{currentTurn.content}</p>
              {currentTurn.mcq_options.length > 0 && (
                <ol className="list-decimal pl-5 text-xs">
                  {currentTurn.mcq_options.map((option: string, index: number) => <li key={`${index}-${option}`}>{option}</li>)}
                </ol>
              )}
              {currentTurn.citations.length > 0 && (
                <ul aria-label="Grounding citations" className="flex flex-col gap-2 border-l border-foreground/20 pl-3 text-xs">
                  {currentTurn.citations.map((citation: TeachingCitation) => (
                    <li key={citation.citation_id}>
                      <span className="font-bold">{citation.provenance}</span>
                      {' · '}{citation.locator}
                      <p className="mt-1 whitespace-pre-wrap text-foreground/70">{citation.text}</p>
                    </li>
                  ))}
                </ul>
              )}
            </article>
          )}
          {currentTurn !== null &&
            currentTurn.citations.some((citation) => citation.is_approved) &&
            api.generateArtifact !== undefined && (
              <div className="flex flex-col gap-2 border-t border-foreground/20 pt-3">
                <p role="status" aria-live="polite" aria-atomic="true" className="text-xs text-foreground/70">
                  {artifactStatus}
                </p>
                <label className="flex items-center gap-2 text-xs">
                  <input
                    type="checkbox"
                    checked={renderAnimation}
                    onChange={(event) => setRenderAnimation(event.currentTarget.checked)}
                  />
                  Request bounded animation rendering when supported
                </label>
                <button
                  type="button"
                  disabled={busy || artifactBusy}
                  onClick={() => void requestArtifact()}
                  className={`${BUTTON_CLASS} self-start`}
                >
                  {artifactBusy ? 'Generating visualization…' : 'Create visualization from this turn'}
                </button>
                {artifactReference !== null && (
                  <ArtifactReferencePanel
                    generation={scopeRef.current}
                    references={[artifactReference]}
                  />
                )}
              </div>
            )}
          {canAnswer && (
            <form onSubmit={submitAnswer} className="flex flex-col gap-2">
              <label htmlFor={answerId} className="text-xs font-bold">Your answer</label>
              <textarea
                id={answerId}
                value={answer}
                maxLength={2048}
                required
                onChange={(event) => setAnswer(event.currentTarget.value)}
                className="min-h-16 rounded border border-foreground/30 bg-background px-2 py-1 text-xs focus:outline-none focus-visible:ring-1 focus-visible:ring-accent"
              />
              <label htmlFor={reasoningId} className="text-xs font-bold">Reasoning (optional)</label>
              <textarea
                id={reasoningId}
                value={reasoning}
                maxLength={4096}
                onChange={(event) => setReasoning(event.currentTarget.value)}
                className="min-h-16 rounded border border-foreground/30 bg-background px-2 py-1 text-xs focus:outline-none focus-visible:ring-1 focus-visible:ring-accent"
              />
              <button type="submit" disabled={busy} className={`${BUTTON_CLASS} self-start`}>
                Submit answer
              </button>
            </form>
          )}
          {learnerUpdate !== null && (
            <div role="status" aria-live="polite" className="text-xs">
              <p>{learnerUpdate.summary}</p>
              {learnerUpdate.dimensions.length > 0 && (
                <ul className="mt-1 list-disc pl-5">
                  {learnerUpdate.dimensions.map((item) => (
                    <li key={item.dimension}><strong>{item.dimension}:</strong> {item.observation}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {isPaused && (
            <button
              type="button"
              disabled={busy || !canResume}
              onClick={() => void run((signal) => api.resume(session.session_id, signal))}
              className={BUTTON_CLASS}
            >
              Resume session
            </button>
          )}
          {session.status === 'active' && (
            <div className="flex flex-wrap items-center gap-2">
              <label htmlFor={`${headingId}-kind`} className="text-xs">Next turn</label>
              <select
                id={`${headingId}-kind`}
                value={turnKind}
                onChange={(event) => setTurnKind(event.currentTarget.value as TeachingTurnKind)}
                className="rounded border border-foreground/30 bg-background px-2 py-1 text-xs"
              >
                <option value="teaching">Teaching</option>
                <option value="probe">Probe</option>
                <option value="quiz">Quiz</option>
              </select>
              {turnKind !== 'teaching' && (
                <select
                  aria-label="Assessment format"
                  value={format}
                  onChange={(event) => setFormat(event.currentTarget.value as TeachingAssessmentFormat)}
                  className="rounded border border-foreground/30 bg-background px-2 py-1 text-xs"
                >
                  <option value="free_response">Free response</option>
                  <option value="multiple_choice">Multiple choice</option>
                </select>
              )}
              <button
                type="button"
                disabled={busy || canAnswer || session.turns.length >= 20}
                onClick={() => void run((signal) => api.next(
                  session.session_id,
                  turnKind,
                  turnKind === 'teaching' ? undefined : format,
                  signal,
                ))}
                className={BUTTON_CLASS}
              >
                Generate grounded turn
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void run((signal) => api.cancel(session.session_id, signal))}
                className={BUTTON_CLASS}
              >
                Cancel session
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
