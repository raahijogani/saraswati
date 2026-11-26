import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { GraphConceptDetail } from '../api/graph';
import type { LearnerQualitative } from '../api/learner';
import type { LessonPlanSubgraph } from '../api/lessonPlanSubgraph';
import { ConceptGraphCanvas } from '../graph/ConceptGraphCanvas';
import { LessonPlanGraphContent } from './LessonPlanGraphContent';

vi.mock('../graph/ConceptGraphCanvas', () => ({
  ConceptGraphCanvas: vi.fn(() => <div data-testid="graph-canvas" />),
}));
const mockCanvas = vi.mocked(ConceptGraphCanvas);

const targetId = '11111111-1111-4111-8111-111111111111';
const childId = '22222222-2222-4222-8222-222222222222';
const planId = '33333333-3333-4333-8333-333333333333';

const makeGraph = (overrides?: Partial<LessonPlanSubgraph>): LessonPlanSubgraph => ({
  plan: { id: planId, title: 'Calculus <i>notes</i>', target_concept_id: targetId, ...overrides?.plan },
  nodes: overrides?.nodes ?? [{ id: targetId, title: 'Limits' }, { id: childId, title: 'Functions' }],
  edges: overrides?.edges ?? [{ id: '44444444-4444-4444-8444-444444444444', source_concept_id: childId, target_concept_id: targetId, edge_type: 'prerequisite_of' }],
  truncated: overrides?.truncated ?? false,
});

const detail = (id: string): GraphConceptDetail => ({ id, title: `Detail ${id}`, description: `Desc ${id}` });
const unassessed = { state: 'unknown' as const, description: null };
const qualitative = (concept_id: string): LearnerQualitative => ({
  concept_id,
  dimensions: {
    recognition: { state: 'assessed', description: `Rec ${concept_id}` },
    conceptual_intuition: unassessed, formal_derivation: { state: 'not_applicable', description: null },
    problem_solving: unassessed, retention: unassessed,
  },
});

function deferred<T>() {
  let resolve!: (v: T) => void;
  return { promise: new Promise<T>((res) => { resolve = res; }), resolve: (v: T) => resolve(v) };
}

describe('LessonPlanGraphContent', () => {
  it('covers literal plan/target with target not current or selected, full vs truncated, and no initial reads', () => {
    mockCanvas.mockClear();
    const getConcept = vi.fn().mockImplementation(async (id: string) => detail(id));
    const getQualitative = vi.fn().mockImplementation(async (id: string) => qualitative(id));
    const fullGraph = makeGraph();

    const { rerender } = render(
      <LessonPlanGraphContent subgraph={fullGraph} conceptApi={{ getConcept }} learnerApi={{ getQualitative }} />
    );

    const section = screen.getByRole('region', { name: 'Calculus <i>notes</i>' });
    expect(within(section).getByRole('heading', { level: 2, name: 'Calculus <i>notes</i>' })).toBeVisible();
    const targetRow = within(section).getByText('Target concept').parentElement!;
    expect(within(targetRow).getByText('Limits')).toBeVisible();
    expect(screen.queryByText('Showing a limited lesson-plan graph.')).not.toBeInTheDocument();

    const targetBtn = screen.getByRole('button', { name: 'Limits' });
    expect(targetBtn).toHaveAttribute('aria-pressed', 'false');
    expect(targetBtn).not.toHaveAttribute('aria-current');
    expect(screen.queryByText('Current')).not.toBeInTheDocument();
    expect(screen.queryByText('Selected')).not.toBeInTheDocument();

    expect(getConcept).not.toHaveBeenCalled();
    expect(getQualitative).not.toHaveBeenCalled();
    expect(mockCanvas).toHaveBeenLastCalledWith(
      expect.objectContaining({ graph: fullGraph, selectedConceptId: null }),
      expect.anything(),
    );
    expect(mockCanvas.mock.calls[0]?.[0].currentConceptId).toBeUndefined();

    rerender(<LessonPlanGraphContent
      subgraph={makeGraph({ plan: { id: planId, title: '   ', target_concept_id: targetId }, nodes: [{ id: targetId, title: '   ' }], edges: [], truncated: true })}
      conceptApi={{ getConcept }}
    />);
    expect(screen.getByRole('heading', { level: 2, name: 'Untitled lesson plan' })).toBeVisible();
    const blankRow = screen.getByText('Target concept').parentElement!;
    expect(within(blankRow).getByText('Untitled concept')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Untitled concept' })).toBeVisible();
    expect(screen.getByText('Showing a limited lesson-plan graph.')).toBeVisible();
  });

  it('represents an empty graph without inventing a target or selected concept', () => {
    render(
      <LessonPlanGraphContent
        subgraph={makeGraph({ nodes: [], edges: [] })}
        conceptApi={null}
      />,
    );

    expect(screen.getByText('No target concept is available in this graph.')).toBeVisible();
    expect(screen.getByText('No concepts to display.')).toBeVisible();
    expect(screen.getByText('Selected concept: none')).toBeVisible();
    expect(screen.queryByText('Untitled concept')).not.toBeInTheDocument();
    expect(screen.queryByText(/current lesson position/i)).not.toBeInTheDocument();
  });

  it('handles explicit selection, passes exact IDs and AbortSignal, and preserves native button focus', async () => {
    const getConcept = vi.fn().mockImplementation(async (id: string) => detail(id));
    const getQualitative = vi.fn().mockImplementation(async (id: string) => qualitative(id));
    render(<LessonPlanGraphContent subgraph={makeGraph()} conceptApi={{ getConcept }} learnerApi={{ getQualitative }} />);

    const button = screen.getByRole('button', { name: 'Functions' });
    button.focus();
    expect(button).toHaveFocus();

    await act(async () => { fireEvent.click(button); });
    expect(button).toHaveFocus();
    expect(button).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('Selected')).toBeVisible();

    expect(getConcept).toHaveBeenCalledWith(childId, expect.any(AbortSignal));
    expect(getQualitative).toHaveBeenCalledWith(childId, expect.any(AbortSignal));
    expect(screen.getByText(detail(childId).description)).toBeVisible();
    expect(screen.getByText(qualitative(childId).dimensions.recognition.description!)).toBeVisible();
  });

  it('omits learner pane when no adapter and handles independent detail/learner failures without hiding graph', async () => {
    const getConcept = vi.fn().mockImplementation(async (id: string) => detail(id));
    const { rerender } = render(<LessonPlanGraphContent subgraph={makeGraph()} conceptApi={{ getConcept }} />);
    expect(screen.queryByRole('region', { name: 'Learner understanding' })).not.toBeInTheDocument();

    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Limits' })); });
    expect(getConcept).toHaveBeenCalledWith(targetId, expect.any(AbortSignal));
    expect(screen.getByText(detail(targetId).description)).toBeVisible();

    rerender(<LessonPlanGraphContent subgraph={makeGraph()} conceptApi={{ getConcept: vi.fn().mockRejectedValue(new Error('err')) }} learnerApi={{ getQualitative: vi.fn().mockResolvedValue(qualitative(targetId)) }} />);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Limits' })); });
    expect(screen.getByText('Concept details unavailable.')).toBeVisible();
    expect(screen.getByText(qualitative(targetId).dimensions.recognition.description!)).toBeVisible();
    expect(screen.getByRole('button', { name: 'Limits' })).toBeVisible();

    rerender(<LessonPlanGraphContent subgraph={makeGraph()} conceptApi={{ getConcept: vi.fn().mockResolvedValue(detail(targetId)) }} learnerApi={{ getQualitative: vi.fn().mockRejectedValue(new Error('err')) }} />);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Limits' })); });
    expect(screen.getByText(detail(targetId).description)).toBeVisible();
    expect(screen.getByText('Learner understanding unavailable.')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Limits' })).toBeVisible();
  });

  it.each(['subgraph', 'conceptApi', 'learnerApi'] as const)(
    'invalidates both pending reads when only %s changes, including restoration',
    async (changed) => {
      const pendingConcept = deferred<GraphConceptDetail>();
      const pendingLearner = deferred<LearnerQualitative>();
      const getConcept = vi.fn().mockReturnValue(pendingConcept.promise);
      const getQualitative = vi.fn().mockReturnValue(pendingLearner.promise);
      const props = { subgraph: makeGraph(), conceptApi: { getConcept }, learnerApi: { getQualitative } };
      const replacements = { subgraph: makeGraph(), conceptApi: { getConcept }, learnerApi: { getQualitative } };
      const { rerender } = render(<LessonPlanGraphContent {...props} />);

      fireEvent.click(screen.getByRole('button', { name: 'Functions' }));
      const signalC = getConcept.mock.calls[0]?.[1] as AbortSignal;
      const signalL = getQualitative.mock.calls[0]?.[1] as AbortSignal;
      expect(signalC.aborted).toBe(false);
      expect(signalL.aborted).toBe(false);

      rerender(<LessonPlanGraphContent {...props} {...{ [changed]: replacements[changed] }} />);
      expect(signalC.aborted).toBe(true);
      expect(signalL.aborted).toBe(true);
      rerender(<LessonPlanGraphContent {...props} />);
      expect(screen.getByRole('button', { name: 'Functions' })).toHaveAttribute('aria-pressed', 'false');

      await act(async () => {
        pendingConcept.resolve(detail(childId));
        pendingLearner.resolve(qualitative(childId));
      });
      expect(screen.getAllByText('No concept selected.')).toHaveLength(2);
      expect(getConcept).toHaveBeenCalledTimes(1);
      expect(getQualitative).toHaveBeenCalledTimes(1);
    },
  );
});
