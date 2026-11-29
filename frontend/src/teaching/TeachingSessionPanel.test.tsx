import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { TeachingSession, TeachingSessionApi } from '../api/teachingSessions';
import { TeachingSessionPanel } from './TeachingSessionPanel';

const PLAN_ID = '11111111-2222-4333-8444-555555555555';
const SESSION_ID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';
const NODE_ID = 'ffffffff-1111-4222-8333-444444444444';
const activeSession: TeachingSession = {
  session_id: SESSION_ID,
  version: 1,
  plan_id: PLAN_ID,
  status: 'active',
  current_node_id: NODE_ID,
  planned_node_sequence: [NODE_ID],
  turns: [],
  last_outcome: null,
};

describe('TeachingSessionPanel', () => {
  it('shows a message when no session exists', () => {
    const api: TeachingSessionApi = {
      create: vi.fn(),
      read: vi.fn(),
      next: vi.fn(),
      answer: vi.fn(),
      cancel: vi.fn(),
      resume: vi.fn(),
    };
    render(<TeachingSessionPanel api={api} planId={PLAN_ID} />);
    expect(screen.getByText('No teaching session started.')).toBeInTheDocument();
  });

  it('reports a truthful paused sources-needed outcome and renders no lesson', async () => {
    const api: TeachingSessionApi = {
      create: vi.fn().mockResolvedValue(activeSession),
      read: vi.fn(),
      next: vi.fn().mockResolvedValue({
        session: {
          ...activeSession,
          version: 2,
          status: 'paused',
          last_outcome: {
            status: 'sources_needed',
            sources_needed: true,
            grounding_paused: false,
            contradiction_detected: false,
            is_resumable: true,
            error_code: null,
            error_message: null,
          },
        },
        outcome: {
          status: 'sources_needed',
          sources_needed: true,
          grounding_paused: false,
          contradiction_detected: false,
          is_resumable: true,
          error_code: null,
          error_message: null,
        },
      }),
      answer: vi.fn(),
      cancel: vi.fn(),
      resume: vi.fn(),
    };
    render(<TeachingSessionPanel api={api} planId={PLAN_ID} />);
    fireEvent.click(screen.getByRole('button', { name: 'Start teaching session' }));
    await waitFor(() => expect(api.create).toHaveBeenCalledWith(PLAN_ID, expect.any(AbortSignal)));
    fireEvent.click(screen.getByRole('button', { name: 'Generate grounded turn' }));
    expect(await screen.findByText(/no approved document evidence was available/)).toBeInTheDocument();
    expect(screen.queryByRole('article')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Resume session' })).toBeEnabled();
  });

  it('submits a probe answer and displays only bounded learner observations', async () => {
    const probe = {
      turn_id: 'bbbbbbbb-cccc-4ddd-8eee-ffffffffffff',
      turn_number: 1,
      turn_kind: 'probe' as const,
      content: 'Explain the source-supported relationship.',
      dimension_focus: 'conceptual_intuition',
      citations: [],
      format: 'free_response' as const,
      mcq_options: [],
    };
    const sessionWithProbe: TeachingSession = {
      ...activeSession,
      version: 2,
      turns: [probe],
    };
    const api: TeachingSessionApi = {
      create: vi.fn().mockResolvedValue(activeSession),
      read: vi.fn(),
      next: vi.fn().mockResolvedValue({
        session: sessionWithProbe,
        outcome: {
          status: 'completed',
          sources_needed: false,
          grounding_paused: false,
          contradiction_detected: false,
          is_resumable: false,
          error_code: null,
          error_message: null,
        },
      }),
      answer: vi.fn().mockResolvedValue({
        session: sessionWithProbe,
        learner_update: {
          summary: 'Learner observations updated.',
          dimensions: [{ dimension: 'conceptual_intuition', observation: 'Explained a relationship.' }],
          is_correct: false,
        },
      }),
      cancel: vi.fn(),
      resume: vi.fn(),
    };
    render(<TeachingSessionPanel api={api} planId={PLAN_ID} />);
    fireEvent.click(screen.getByRole('button', { name: 'Start teaching session' }));
    await waitFor(() => expect(api.create).toHaveBeenCalled());
    fireEvent.change(screen.getByLabelText('Next turn'), { target: { value: 'probe' } });
    fireEvent.click(screen.getByRole('button', { name: 'Generate grounded turn' }));
    await screen.findByText(probe.content);
    fireEvent.change(screen.getByRole('textbox', { name: 'Your answer' }), {
      target: { value: 'A private learner answer.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Submit answer' }));
    expect(await screen.findByText('Learner observations updated.')).toBeInTheDocument();
    expect(screen.getByText('Explained a relationship.')).toBeInTheDocument();
    expect(screen.queryByText('A private learner answer.')).not.toBeInTheDocument();
  });

  it('requests and displays only a validated plot from an approved teaching citation', async () => {
    const turn = {
      turn_id: 'bbbbbbbb-cccc-4ddd-8eee-ffffffffffff',
      turn_number: 1,
      turn_kind: 'teaching' as const,
      content: 'Energy is conserved across these transfers.',
      dimension_focus: 'conceptual_intuition',
      citations: [{
        citation_id: 'chunk-1',
        source_kind: 'document_chunks' as const,
        source_id: 'document-1',
        locator: 'chunk:0',
        text: 'Energy is conserved.',
        provenance: 'Uploaded document',
        untrusted: true,
        is_approved: true,
      }],
      format: null,
      mcq_options: [],
    };
    const artifactApi: TeachingSessionApi = {
      create: vi.fn().mockResolvedValue({ ...activeSession, turns: [turn] }),
      read: vi.fn(),
      next: vi.fn(),
      answer: vi.fn(),
      cancel: vi.fn(),
      resume: vi.fn(),
      generateArtifact: vi.fn().mockResolvedValue({
        status: 'completed',
        reason: 'none',
        render_status: 'unavailable',
        artifact: {
          id: 'dddddddd-cccc-4bbb-8aaa-999999999999',
          artifact_id: 'eeeeeeee-dddd-4ccc-8bbb-aaaaaaaaaaaa',
          version: 1,
          kind: 'visualization',
          media_type: 'application/json',
          byte_size: 128,
          source_type: 'generated',
          concept_id: NODE_ID,
          session_id: SESSION_ID,
          lesson_plan_id: PLAN_ID,
          created_at: '2026-11-29T00:00:00Z',
          updated_at: '2026-11-29T00:00:00Z',
        },
        plot: {
          type: 'line',
          title: 'Energy transfer',
          series: [{ points: [{ x: 0, y: 1 }, { x: 1, y: 2 }] }],
          provenance: [{ id: 'chunk-1', label: 'chunk-1' }],
          nodes: [],
          edges: [],
        },
        provenance: ['chunk-1'],
      }),
    };
    render(<TeachingSessionPanel api={artifactApi} planId={PLAN_ID} />);
    fireEvent.click(screen.getByRole('button', { name: 'Start teaching session' }));
    fireEvent.click(await screen.findByRole('checkbox', {
      name: 'Request bounded animation rendering when supported',
    }));
    fireEvent.click(await screen.findByRole('button', { name: 'Create visualization from this turn' }));
    expect(await screen.findByText(/animation rendering is unavailable/)).toBeInTheDocument();
    expect(artifactApi.generateArtifact).toHaveBeenCalledWith(
      SESSION_ID,
      turn.turn_id,
      activeSession.version,
      true,
      expect.any(AbortSignal),
    );
    fireEvent.click(screen.getByRole('button', { name: /Energy transfer \(plot\)/i }));
    expect(screen.getByRole('region', { name: 'Energy transfer' })).toBeInTheDocument();
    expect(screen.getByText('chunk-1')).toBeInTheDocument();
  });
});
