import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useFocusRegistry } from '../keyboard/useFocusRegistry';
import {
  LearningStatusPanel,
  type LearningStatusTelemetry,
} from './LearningStatusPanel';

const PLAN_ID = '11111111-2222-4333-8444-555555555555';
const OTHER_PLAN_ID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';

function makeTelemetry(
  overrides: Partial<LearningStatusTelemetry> = {},
): LearningStatusTelemetry {
  return {
    planId: PLAN_ID,
    generation: currentGeneration,
    status: 'running',
    agents: [],
    ...overrides,
  };
}

const currentGeneration = Symbol('current-plan-generation');

function KeyboardHarness(): JSX.Element {
  useFocusRegistry();
  return (
    <section data-focus-panel="teaching">
      <LearningStatusPanel planId={PLAN_ID} generation={currentGeneration} />
    </section>
  );
}

describe('LearningStatusPanel', () => {
  it('states that status and per-agent telemetry are unavailable when no payload is supplied', () => {
    render(
      <LearningStatusPanel planId={PLAN_ID} generation={currentGeneration} />,
    );

    expect(screen.getByRole('status')).toHaveTextContent('Learning status: unavailable.');
    expect(screen.getByText(/no current status payload was supplied/i)).toBeInTheDocument();
    expect(screen.queryByText(/tokens: \d/i)).not.toBeInTheDocument();
  });

  it('renders only the supplied status and per-agent context and token counts', () => {
    render(
      <LearningStatusPanel
        planId={PLAN_ID}
        generation={currentGeneration}
        telemetry={makeTelemetry({
          agents: [{
            name: 'planner',
            status: 'paused',
            contextTokens: 25,
            inputTokens: 11,
            outputTokens: 8,
          }],
        })}
      />,
    );

    expect(screen.getByRole('status')).toHaveTextContent('Learning status: running.');
    expect(screen.getByRole('heading', { name: 'planner' })).toBeInTheDocument();
    expect(screen.getByText('Status: paused.')).toBeInTheDocument();
    expect(screen.getByText('Context tokens').nextElementSibling).toHaveTextContent('25');
    expect(screen.getByText('Input tokens').nextElementSibling).toHaveTextContent('11');
    expect(screen.getByText('Output tokens').nextElementSibling).toHaveTextContent('8');
    expect(screen.queryByText(/mastery|progress|citation|answer/i)).not.toBeInTheDocument();
  });

  it.each(['pending', 'queued', 'running', 'paused', 'completed', 'failed', 'cancelled'] as const)(
    'reports supplied %s status without adding completion or progress',
    (status) => {
      render(
        <LearningStatusPanel
          planId={PLAN_ID}
          generation={currentGeneration}
          telemetry={makeTelemetry({ status })}
        />,
      );

      expect(screen.getByRole('status')).toHaveTextContent(`Learning status: ${status}.`);
      expect(screen.getByText('No per-agent telemetry was reported.')).toBeInTheDocument();
      expect(screen.queryByText(/progress|mastery|completed successfully/i)).not.toBeInTheDocument();
    },
  );

  it('marks missing or invalid per-agent values unavailable rather than filling them in', () => {
    render(
      <LearningStatusPanel
        planId={PLAN_ID}
        generation={currentGeneration}
        telemetry={makeTelemetry({
          status: 'not-a-status' as LearningStatusTelemetry['status'],
          agents: [{ name: 'teacher' }],
        })}
      />,
    );

    expect(screen.getByRole('status')).toHaveTextContent('Learning status: unavailable.');
    expect(screen.getByText('Status: unavailable.')).toBeInTheDocument();
    expect(screen.getAllByText('Unavailable')).toHaveLength(3);
  });

  it('sanitizes and bounds agent names and caps excessive token counts', () => {
    const unsafeName = `agent\u0000${'x'.repeat(80)}`;
    render(
      <LearningStatusPanel
        planId={PLAN_ID}
        generation={currentGeneration}
        telemetry={makeTelemetry({
          agents: [{
            name: unsafeName,
            status: 'running',
            contextTokens: 1_000_001,
            inputTokens: -1,
            outputTokens: Number.POSITIVE_INFINITY,
          }],
        })}
      />,
    );

    const name = screen.getByRole('heading', { level: 4 });
    expect(name.textContent).not.toContain('\u0000');
    expect(Array.from(name.textContent ?? '').length).toBeLessThanOrEqual(65);
    expect(screen.getByText('1,000,000+ (capped)')).toBeInTheDocument();
    expect(screen.getAllByText('Unavailable')).toHaveLength(2);
  });

  it('hides telemetry belonging to another selected plan or generation', () => {
    const { rerender } = render(
      <LearningStatusPanel
        planId={PLAN_ID}
        generation={currentGeneration}
        telemetry={makeTelemetry({
          agents: [{ name: 'stale-agent', status: 'completed', contextTokens: 99 }],
        })}
      />,
    );

    rerender(
      <LearningStatusPanel
        planId={OTHER_PLAN_ID}
        generation={Symbol('new-plan-generation')}
        telemetry={makeTelemetry({
          agents: [{ name: 'stale-agent', status: 'completed', contextTokens: 99 }],
        })}
      />,
    );

    expect(screen.getByRole('status')).toHaveTextContent('Learning status: unavailable.');
    expect(screen.queryByRole('heading', { name: 'stale-agent' })).not.toBeInTheDocument();
    expect(screen.getByText(/no current status payload was supplied/i)).toBeInTheDocument();
  });

  it('supports keyboard-only focus navigation with a visible focus indicator', () => {
    render(<KeyboardHarness />);

    const panel = screen.getByRole('region', { name: 'Learning status and agent context' });
    expect(panel).toHaveAttribute('tabindex', '0');
    expect(panel).toHaveAttribute('data-focus-target', 'learning-status');
    expect(panel).toHaveClass('focus-visible:ring-accent');
    fireEvent.keyDown(window, { key: 'j' });
    expect(panel).toHaveFocus();
  });
});
