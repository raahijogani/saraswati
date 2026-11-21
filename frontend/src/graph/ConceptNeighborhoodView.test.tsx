import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { GraphNeighborhood, GraphNeighborhoodApi } from '../api/graphNeighborhood';
import type { GraphApi, GraphConceptDetail } from '../api/graph';
import type { LearnerApi, LearnerQualitative } from '../api/learner';
import { ConceptGraphCanvas, type ConceptGraphCanvasProps } from './ConceptGraphCanvas';
import { ConceptNeighborhoodView } from './ConceptNeighborhoodView';

vi.mock('./ConceptGraphCanvas', () => ({
  ConceptGraphCanvas: vi.fn((_props: ConceptGraphCanvasProps) => <div data-testid="graph-canvas" />),
}));
const canvas = vi.mocked(ConceptGraphCanvas);
const root = '11111111-1111-4111-8111-111111111111';
const child = '22222222-2222-4222-8222-222222222222';
const other = '33333333-3333-4333-8333-333333333333';
const graph: GraphNeighborhood = {
  nodes: [{ id: root, title: 'Calculus' }, { id: child, title: 'Limits' }],
  edges: [{ id: '44444444-4444-4444-8444-444444444444', source_concept_id: child,
    target_concept_id: root, edge_type: 'prerequisite_of' }],
  truncated: false,
};
const detail = (id: string): GraphConceptDetail => ({ id, title: 'Details', description: `Description for ${id}` });
const qualitative = (concept_id: string): LearnerQualitative => ({
  concept_id,
  dimensions: {
    recognition: { state: 'assessed', description: `Recognizes symbols for ${concept_id}` },
    conceptual_intuition: { state: 'assessed', description: `Intuition for ${concept_id}` },
    formal_derivation: { state: 'not_applicable', description: null },
    problem_solving: { state: 'unknown', description: null },
    retention: { state: 'assessed', description: `Retains formulas for ${concept_id}` },
  },
});

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((fulfill) => { resolve = fulfill; });
  return { promise, resolve };
}

function setup() {
  canvas.mockClear();
  const getNeighborhood = vi.fn<GraphNeighborhoodApi['getNeighborhood']>().mockResolvedValue(graph);
  const getConcept = vi.fn<GraphApi['getConcept']>().mockImplementation(async (id) => detail(id));
  const props = { neighborhoodApi: { getNeighborhood }, conceptApi: { getConcept }, rootConceptId: root };
  return { props, getNeighborhood, getConcept };
}
const region = () => screen.getByRole('region', { name: 'Concept neighborhood' });
const status = () => within(region()).getAllByRole('status')[0];
const button = (name: string) => screen.getByRole('button', { name });
const lastCanvas = () => canvas.mock.calls[canvas.mock.calls.length - 1]?.[0];

describe('ConceptNeighborhoodView', () => {
  it('shows an unselected prompt without graph or detail requests', () => {
    const { props, getConcept, getNeighborhood } = setup();
    render(<ConceptNeighborhoodView {...props} rootConceptId={null} />);
    expect(within(region()).getByRole('heading', { level: 2, name: 'Concept neighborhood' })).toBeVisible();
    expect(status()).toHaveTextContent('Choose a starting concept to explore its neighborhood.');
    expect(screen.getByText('No concept selected.')).toBeVisible();
    expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();
    expect(getNeighborhood).not.toHaveBeenCalled();
    expect(getConcept).not.toHaveBeenCalled();
  });

  it('keeps status outside busy content, shows truncation, and loads detail only once graph is ready', async () => {
    const { props, getConcept, getNeighborhood } = setup();
    const pending = deferred<GraphNeighborhood>();
    getNeighborhood.mockReturnValueOnce(pending.promise);
    render(<ConceptNeighborhoodView {...props} />);
    const live = status();
    expect(live).toHaveTextContent('Loading concept neighborhood…');
    expect(live.closest('[aria-busy="true"]')).toBeNull();
    expect(getNeighborhood.mock.calls).toEqual([[root, undefined, expect.any(AbortSignal)]]);
    expect(getConcept).not.toHaveBeenCalled();
    const limited = { ...graph, truncated: true };
    await act(async () => pending.resolve(limited));
    expect(status()).toBe(live);
    expect(live).toHaveTextContent('Showing a limited neighborhood.');
    expect(lastCanvas()?.graph).toBe(limited);
    expect(getConcept.mock.calls).toEqual([[root, expect.any(AbortSignal)]]);
    expect(button('Calculus')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText(detail(root).description)).toBeVisible();
  });

  it('selects detail without refetching or replacing the graph and keeps keyboard focus', async () => {
    const { props, getConcept, getNeighborhood } = setup();
    const { rerender } = render(<ConceptNeighborhoodView {...props} />);
    await act(async () => {});
    expect(status()).toBeEmptyDOMElement();
    const limits = button('Limits');
    limits.focus();
    await act(async () => fireEvent.click(limits));
    expect(getConcept).toHaveBeenLastCalledWith(child, expect.any(AbortSignal));
    expect(screen.getByText(detail(child).description)).toBeVisible();
    rerender(<ConceptNeighborhoodView {...props} currentConceptId={root} />);
    expect(getNeighborhood).toHaveBeenCalledTimes(1);
    expect(getConcept).toHaveBeenCalledTimes(2);
    expect(limits).toHaveFocus();
    expect(limits).toHaveAttribute('aria-pressed', 'true');
    expect(button('Calculus')).toHaveAttribute('aria-current', 'step');
    expect(lastCanvas()).toMatchObject({ selectedConceptId: child, currentConceptId: root });
    expect(canvas.mock.calls.every(([p]) => p.graph === graph)).toBe(true);
  });

  it.each(['root', 'neighborhood adapter', 'detail adapter'] as const)(
    'discards pending selection and starts from the root when changing only %s', async (change) => {
      const { props, getConcept, getNeighborhood } = setup();
      const { rerender } = render(<ConceptNeighborhoodView {...props} />);
      await act(async () => {});
      const obsolete = deferred<GraphConceptDetail>();
      getConcept.mockReturnValueOnce(obsolete.promise);
      fireEvent.click(button('Limits'));
      const oldSignal = getConcept.mock.calls[getConcept.mock.calls.length - 1]?.[1];
      const nextRoot = change === 'root' ? other : root;
      const nextGraph: GraphNeighborhood = { nodes: [{ id: nextRoot, title: 'New root' }], edges: [], truncated: false };
      const nextNeighborhood = deferred<GraphNeighborhood>();
      getNeighborhood.mockReturnValueOnce(nextNeighborhood.promise);
      const nextList = vi.fn<GraphNeighborhoodApi['getNeighborhood']>().mockReturnValue(nextNeighborhood.promise);
      const nextDetail = vi.fn<GraphApi['getConcept']>().mockImplementation(async (id) => detail(id));
      rerender(<ConceptNeighborhoodView
        neighborhoodApi={change === 'neighborhood adapter' ? { getNeighborhood: nextList } : props.neighborhoodApi}
        conceptApi={change === 'detail adapter' ? { getConcept: nextDetail } : props.conceptApi}
        rootConceptId={nextRoot}
      />);
      expect(oldSignal?.aborted).toBe(true);
      expect(screen.queryByText(detail(child).description)).not.toBeInTheDocument();
      if (change === 'detail adapter') {
        expect(button('Calculus')).toHaveAttribute('aria-pressed', 'true');
        expect(getNeighborhood).toHaveBeenCalledTimes(1);
        expect(nextDetail.mock.calls).toEqual([[root, expect.any(AbortSignal)]]);
      } else {
        expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();
        await act(async () => nextNeighborhood.resolve(nextGraph));
        expect(button('New root')).toHaveAttribute('aria-pressed', 'true');
        expect(getConcept).toHaveBeenLastCalledWith(nextRoot, expect.any(AbortSignal));
      }
      await act(async () => obsolete.resolve(detail(child)));
      expect(screen.getByText(detail(nextRoot).description)).toBeVisible();
      expect(screen.queryByText(detail(child).description)).not.toBeInTheDocument();
    },
  );

  it('redacts graph and detail failures without letting a detail failure hide the graph', async () => {
    const { props, getConcept, getNeighborhood } = setup();
    getNeighborhood.mockRejectedValueOnce(new Error('private graph diagnostic'));
    const { rerender } = render(<ConceptNeighborhoodView {...props} />);
    await act(async () => {});
    expect(status()).toHaveTextContent('Concept neighborhood unavailable.');
    expect(region()).not.toHaveTextContent('private graph diagnostic');
    expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();
    expect(getConcept).not.toHaveBeenCalled();
    getConcept.mockRejectedValueOnce(new Error('private detail diagnostic'));
    rerender(<ConceptNeighborhoodView {...props} neighborhoodApi={{ getNeighborhood }} />);
    await act(async () => {});
    expect(screen.getByTestId('graph-canvas')).toBeVisible();
    expect(button('Calculus')).toBeVisible();
    expect(screen.getByText('Concept details unavailable.')).toBeVisible();
    expect(region()).not.toHaveTextContent('private');
  });

  it('preserves existing behavior and renders no learner pane when learnerApi is omitted or null', async () => {
    const { props, getNeighborhood, getConcept } = setup();
    const { rerender } = render(<ConceptNeighborhoodView {...props} />);
    await act(async () => {});
    expect(screen.queryByRole('region', { name: 'Learner understanding' })).not.toBeInTheDocument();
    expect(screen.getByText(detail(root).description)).toBeVisible();
    expect(getNeighborhood).toHaveBeenCalledTimes(1);
    expect(getConcept).toHaveBeenCalledTimes(1);

    rerender(<ConceptNeighborhoodView {...props} learnerApi={null} />);
    expect(screen.queryByRole('region', { name: 'Learner understanding' })).not.toBeInTheDocument();
    expect(screen.getByText(detail(root).description)).toBeVisible();
  });

  it('waits for neighborhood ready before reading learner dimensions, drives exact calls from root and outline, shows five qualitative labels, and ignores current markers as selection', async () => {
    const { props, getNeighborhood } = setup();
    const pendingNeighborhood = deferred<GraphNeighborhood>();
    getNeighborhood.mockReturnValueOnce(pendingNeighborhood.promise);

    const pendingLearner = deferred<LearnerQualitative>();
    const getQualitative = vi.fn<LearnerApi['getQualitative']>().mockReturnValueOnce(pendingLearner.promise);

    render(
      <ConceptNeighborhoodView
        {...props}
        learnerApi={{ getQualitative }}
        currentConceptId={child}
      />,
    );

    // 1. While neighborhood is loading, no learner calls are made and currentConceptId is not requested as a selection
    expect(getNeighborhood).toHaveBeenCalledWith(root, undefined, expect.any(AbortSignal));
    expect(getQualitative).not.toHaveBeenCalled();
    const learnerRegion = screen.getByRole('region', { name: 'Learner understanding' });
    expect(within(learnerRegion).getByRole('status')).toHaveTextContent('No concept selected.');

    // 2. Resolve neighborhood -> drives exact learner call for root (not currentConceptId child)
    await act(async () => {
      pendingNeighborhood.resolve(graph);
    });
    expect(getQualitative.mock.calls).toEqual([[root, expect.any(AbortSignal)]]);
    expect(within(learnerRegion).getByRole('status')).toHaveTextContent('Loading learner understanding…');

    // 3. Resolve learner dimensions -> shows actual five qualitative labels and text
    await act(async () => {
      pendingLearner.resolve(qualitative(root));
    });
    expect(within(learnerRegion).getByRole('status')).toBeEmptyDOMElement();
    expect(within(learnerRegion).getByText('Recognition')).toBeVisible();
    expect(within(learnerRegion).getByText('Conceptual intuition')).toBeVisible();
    expect(within(learnerRegion).getByText('Formal derivation')).toBeVisible();
    expect(within(learnerRegion).getByText('Problem solving')).toBeVisible();
    expect(within(learnerRegion).getByText('Retention')).toBeVisible();
    expect(within(learnerRegion).getByText(`Recognizes symbols for ${root}`)).toBeVisible();
    expect(within(learnerRegion).getByText(`Intuition for ${root}`)).toBeVisible();
    expect(within(learnerRegion).getByText('Not applicable')).toBeVisible();
    expect(within(learnerRegion).getByText('Unknown')).toBeVisible();
    expect(within(learnerRegion).getByText(`Retains formulas for ${root}`)).toBeVisible();

    // 4. Outline change drives exact learner call for child
    const pendingChildLearner = deferred<LearnerQualitative>();
    getQualitative.mockReturnValueOnce(pendingChildLearner.promise);
    await act(async () => {
      fireEvent.click(button('Limits'));
    });
    expect(getQualitative).toHaveBeenLastCalledWith(child, expect.any(AbortSignal));
    await act(async () => {
      pendingChildLearner.resolve(qualitative(child));
    });
    expect(within(learnerRegion).getByText(`Recognizes symbols for ${child}`)).toBeVisible();
  });

  it('masks prior ready detail immediately and aborts pending signal or ignores late result across selection and learner adapter change', async () => {
    const { props } = setup();
    const pendingRoot = deferred<LearnerQualitative>();
    const getQualitative = vi.fn<LearnerApi['getQualitative']>().mockReturnValueOnce(pendingRoot.promise);

    const { rerender } = render(
      <ConceptNeighborhoodView {...props} learnerApi={{ getQualitative }} />,
    );
    await act(async () => {
      pendingRoot.resolve(qualitative(root));
    });
    const learnerRegion = screen.getByRole('region', { name: 'Learner understanding' });
    expect(within(learnerRegion).getByText(`Recognizes symbols for ${root}`)).toBeVisible();

    // Selection change:
    const pendingChild = deferred<LearnerQualitative>();
    getQualitative.mockReturnValueOnce(pendingChild.promise);
    fireEvent.click(button('Limits'));

    // Prior detail masked immediately
    expect(within(learnerRegion).queryByText(`Recognizes symbols for ${root}`)).not.toBeInTheDocument();
    expect(within(learnerRegion).getByRole('status')).toHaveTextContent('Loading learner understanding…');

    const childSignal = getQualitative.mock.calls[getQualitative.mock.calls.length - 1]?.[1];
    expect(childSignal?.aborted).toBe(false);

    // Switch selection back to root before child settles:
    const pendingRootAgain = deferred<LearnerQualitative>();
    getQualitative.mockReturnValueOnce(pendingRootAgain.promise);
    fireEvent.click(button('Calculus'));

    // Old pending child signal aborted
    expect(childSignal?.aborted).toBe(true);

    // Child resolves late -> ignored
    await act(async () => {
      pendingChild.resolve(qualitative(child));
    });
    expect(within(learnerRegion).queryByText(`Recognizes symbols for ${child}`)).not.toBeInTheDocument();

    await act(async () => {
      pendingRootAgain.resolve(qualitative(root));
    });
    expect(within(learnerRegion).getByText(`Recognizes symbols for ${root}`)).toBeVisible();

    // Learner adapter change:
    const pendingAdapter2 = deferred<LearnerQualitative>();
    const getQualitative2 = vi.fn<LearnerApi['getQualitative']>().mockReturnValueOnce(pendingAdapter2.promise);

    rerender(
      <ConceptNeighborhoodView
        {...props}
        learnerApi={{ getQualitative: getQualitative2 }}
      />,
    );

    // Prior ready detail masked immediately on adapter change
    expect(within(learnerRegion).queryByText(`Recognizes symbols for ${root}`)).not.toBeInTheDocument();
    expect(within(learnerRegion).getByRole('status')).toHaveTextContent('Loading learner understanding…');
    expect(getQualitative2).toHaveBeenCalledWith(root, expect.any(AbortSignal));

    await act(async () => {
      pendingAdapter2.resolve({
        concept_id: root,
        dimensions: {
          ...qualitative(root).dimensions,
          recognition: { state: 'assessed', description: 'Updated adapter assessment' },
        },
      });
    });
    expect(within(learnerRegion).getByText('Updated adapter assessment')).toBeVisible();
  });

  it('ensures failures of either detail read do not hide the other', async () => {
    const { props, getConcept } = setup();
    const getQualitative = vi.fn<LearnerApi['getQualitative']>();

    // 1. Concept detail fails, learner succeeds
    getConcept.mockRejectedValueOnce(new Error('concept diagnostic'));
    getQualitative.mockResolvedValueOnce(qualitative(root));

    const { rerender } = render(
      <ConceptNeighborhoodView {...props} learnerApi={{ getQualitative }} />,
    );
    await act(async () => {});

    expect(screen.getByText('Concept details unavailable.')).toBeVisible();
    const learnerRegion = screen.getByRole('region', { name: 'Learner understanding' });
    expect(within(learnerRegion).getByText(`Recognizes symbols for ${root}`)).toBeVisible();

    // 2. Learner fails, concept detail succeeds
    getConcept.mockResolvedValueOnce(detail(root));
    getQualitative.mockRejectedValueOnce(new Error('learner diagnostic'));

    rerender(
      <ConceptNeighborhoodView
        {...props}
        conceptApi={{ getConcept }}
        learnerApi={{ getQualitative }}
      />,
    );
    await act(async () => {});

    expect(screen.getByText(detail(root).description)).toBeVisible();
    expect(within(learnerRegion).getByRole('status')).toHaveTextContent('Learner understanding unavailable.');
  });
});
