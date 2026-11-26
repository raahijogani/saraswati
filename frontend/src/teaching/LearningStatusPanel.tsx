import { useId } from 'react';
import type { PlanningJobStatus } from '../api/planningJobs';

export type LearningActivityStatus = PlanningJobStatus | 'pending' | 'unavailable';

export interface AgentContextTelemetry {
  readonly name?: string | null;
  readonly status?: LearningActivityStatus | null;
  readonly contextTokens?: number | null;
  readonly inputTokens?: number | null;
  readonly outputTokens?: number | null;
}

export interface LearningStatusTelemetry {
  readonly planId: string;
  readonly generation: symbol;
  readonly status?: LearningActivityStatus | null;
  readonly agents?: readonly AgentContextTelemetry[] | null;
}

export interface LearningStatusPanelProps {
  readonly planId: string;
  readonly generation: symbol;
  readonly telemetry?: LearningStatusTelemetry | null;
}

const MAX_AGENTS = 20;
const MAX_NAME_LENGTH = 64;
const MAX_TOKEN_COUNT = 1_000_000;
const VALID_STATUSES: ReadonlySet<string> = new Set([
  'queued',
  'running',
  'paused',
  'completed',
  'failed',
  'cancelled',
  'pending',
  'unavailable',
]);

function safeStatus(status: unknown): LearningActivityStatus {
  return typeof status === 'string' && VALID_STATUSES.has(status)
    ? status as LearningActivityStatus
    : 'unavailable';
}

function safeName(name: unknown): string {
  if (typeof name !== 'string') return 'Agent name unavailable';
  const cleanName = Array.from(name.replace(/[\u0000-\u001f\u007f-\u009f]/g, ' ').trim());
  if (cleanName.length === 0) return 'Agent name unavailable';
  return `${cleanName.slice(0, MAX_NAME_LENGTH).join('')}${cleanName.length > MAX_NAME_LENGTH ? '…' : ''}`;
}

function formatTokenCount(value: unknown): string {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) {
    return 'Unavailable';
  }
  if (value > MAX_TOKEN_COUNT) return `${MAX_TOKEN_COUNT.toLocaleString()}+ (capped)`;
  return value.toLocaleString();
}

function TokenValue({ label, value }: { readonly label: string; readonly value: unknown }): JSX.Element {
  return (
    <div>
      <dt className="text-foreground/60">{label}</dt>
      <dd>{formatTokenCount(value)}</dd>
    </div>
  );
}

export function LearningStatusPanel({
  planId,
  generation,
  telemetry,
}: LearningStatusPanelProps): JSX.Element {
  const headingId = useId();
  const hasCurrentTelemetry =
    telemetry?.planId === planId && telemetry.generation === generation;
  const status = hasCurrentTelemetry ? safeStatus(telemetry.status) : 'unavailable';
  const agents = hasCurrentTelemetry && Array.isArray(telemetry.agents)
    ? telemetry.agents
    : null;

  return (
    <section
      aria-labelledby={headingId}
      tabIndex={0}
      data-focus-target="learning-status"
      data-focus-target-order="1"
      className="rounded border border-foreground/20 p-3 text-xs text-foreground/80 focus:outline-none focus-visible:ring-1 focus-visible:ring-accent"
    >
      <h2
        id={headingId}
        className="mb-2 text-xs uppercase tracking-widest text-accent font-bold"
      >
        Learning status and agent context
      </h2>
      <p role="status" aria-live="polite" aria-atomic="true" className="text-foreground/70">
        Learning status: {status}.
      </p>

      <div aria-label="Per-agent context and token telemetry">
        <h3 className="mt-3 text-xs uppercase tracking-wider text-foreground/80 font-bold">
          Agent context and tokens
        </h3>
        {agents === null ? (
          <p className="mt-1 text-foreground/70">
            Per-agent context and token telemetry unavailable; no current status payload was supplied.
          </p>
        ) : agents.length === 0 ? (
          <p className="mt-1 text-foreground/70">No per-agent telemetry was reported.</p>
        ) : (
          <>
            <ul className="mt-2 flex flex-col gap-2 list-none p-0">
              {agents.slice(0, MAX_AGENTS).map((agent, index) => (
                <li
                  key={`${safeName(agent?.name)}-${index}`}
                  className="rounded border border-foreground/10 p-2"
                >
                  <h4 className="font-bold">{safeName(agent?.name)}</h4>
                  <p className="mt-1">Status: {safeStatus(agent?.status)}.</p>
                  <dl className="mt-1 grid grid-cols-3 gap-2">
                    <TokenValue label="Context tokens" value={agent?.contextTokens} />
                    <TokenValue label="Input tokens" value={agent?.inputTokens} />
                    <TokenValue label="Output tokens" value={agent?.outputTokens} />
                  </dl>
                </li>
              ))}
            </ul>
            {agents.length > MAX_AGENTS && (
              <p className="mt-2 text-foreground/70">
                Additional agents are not shown (display limit {MAX_AGENTS}).
              </p>
            )}
          </>
        )}
      </div>
    </section>
  );
}
