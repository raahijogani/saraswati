import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { GraphApi, GraphConceptDetail, GraphConceptPage } from '../api/graph';
import type { GraphNeighborhood, GraphNeighborhoodApi } from '../api/graphNeighborhood';
import type { LearnerApi } from '../api/learner';
import { ConceptGraphWorkspace } from './ConceptGraphWorkspace';

vi.mock('./ConceptGraphCanvas', () => ({
  ConceptGraphCanvas: () => <div data-testid="graph-canvas" />,
}));

const root = { id: '11111111-1111-4111-8111-111111111111', title: 'Calculus' };
const child = { id: '22222222-2222-4222-8222-222222222222', title: 'Limits' };
const other = { id: '33333333-3333-4333-8333-333333333333', title: 'Topology' };
const detail = { ...root, description: 'Qualitative description of the selected root.' };
const page: GraphConceptPage = { items: [root, child], next_cursor: 'page-two' };
const graph: GraphNeighborhood = {
  nodes: [root, child],
  edges: [{
    id: '44444444-4444-4444-8444-444444444444',
    source_concept_id: child.id,
    target_concept_id: root.id,
    edge_type: 'prerequisite_of',
  }],
  truncated: false,
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function adapters() {
  const listConcepts = vi.fn<GraphApi['listConcepts']>().mockResolvedValue(page);
  const getConcept = vi.fn<GraphApi['getConcept']>().mockImplementation(async (id) =>
    id === other.id ? { ...other, description: 'A different concept.' } : detail,
  );
  const getNeighborhood = vi.fn<GraphNeighborhoodApi['getNeighborhood']>().mockImplementation(async (id) =>
    id === other.id ? { nodes: [other], edges: [], truncated: false } : graph,
  );
  return { conceptApi: { listConcepts, getConcept }, neighborhoodApi: { getNeighborhood } };
}

const catalog = () => within(screen.getByRole('region', { name: 'Concept catalog' }));
const choose = (name: string) => catalog().getByRole('button', { name });
const graphControls = () => within(screen.getByRole('region', { name: 'Graph concepts' }));
const flush = () => act(async () => {});

function expectUnselected() {
  expect(screen.getByText('Choose a starting concept to explore its neighborhood.')).toBeVisible();
  expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();
  expect(screen.queryByText('Graph root')).not.toBeInTheDocument();
  expect(screen.queryByText(detail.description)).not.toBeInTheDocument();
}

describe('ConceptGraphWorkspace', () => {
  it('uses neither adapter when either is missing and retains the named heading', () => {
    const a = adapters();
    const { rerender } = render(<ConceptGraphWorkspace {...a} conceptApi={null} />);
    const region = screen.getByRole('region', { name: 'Knowledge graph' });
    const heading = within(region).getByRole('heading', { name: 'Knowledge graph', level: 2 });
    expect(heading).toBeVisible();
    for (const props of [{ ...a, conceptApi: null }, { ...a, neighborhoodApi: null }]) {
      rerender(<ConceptGraphWorkspace {...props} />);
      expect(within(region).getByRole('heading', { level: 2 })).toBe(heading);
      expect(within(region).getByRole('status')).toHaveTextContent('Knowledge graph unavailable.');
      expect(within(region).queryByRole('region')).not.toBeInTheDocument();
    }
    expect(a.conceptApi.listConcepts).not.toHaveBeenCalled();
    expect(a.conceptApi.getConcept).not.toHaveBeenCalled();
    expect(a.neighborhoodApi.getNeighborhood).not.toHaveBeenCalled();
  });

  it('reads only the first catalog page until explicit root selection and keeps focus and a separate current marker', async () => {
    const a = adapters();
    const { rerender } = render(<ConceptGraphWorkspace {...a} currentConceptId={child.id} />);
    await flush();
    expect(catalog().getByRole('navigation', { name: 'Concept catalog pages' })).toBeVisible();
    expect(a.conceptApi.listConcepts.mock.calls).toEqual([[{ limit: 50 }, expect.any(AbortSignal)]]);
    expect(a.conceptApi.getConcept).not.toHaveBeenCalled();
    expect(a.neighborhoodApi.getNeighborhood).not.toHaveBeenCalled();
    expectUnselected();

    const rootButton = choose(root.title);
    rootButton.focus();
    await act(async () => { fireEvent.click(rootButton); });
    expect(rootButton).toHaveFocus();
    expect(rootButton).toHaveAttribute('aria-pressed', 'true');
    expect(a.neighborhoodApi.getNeighborhood.mock.calls).toEqual([[root.id, undefined, expect.any(AbortSignal)]]);
    expect(a.conceptApi.getConcept.mock.calls).toEqual([[root.id, expect.any(AbortSignal)]]);
    expect(screen.getByText(detail.description)).toBeVisible();
    expect(graphControls().getByRole('button', { name: child.title })).toHaveAttribute('aria-current', 'step');
    rerender(<ConceptGraphWorkspace {...a} currentConceptId={root.id} />);
    expect(graphControls().getByRole('button', { name: root.title })).toHaveAttribute('aria-current', 'step');
    expect(a.neighborhoodApi.getNeighborhood).toHaveBeenCalledTimes(1);
    expect(a.conceptApi.getConcept).toHaveBeenCalledTimes(1);
  });

  it('keeps the graph across pagination, preserves the page on a neighborhood-only change, and resets it on a concept adapter change', async () => {
    const a = adapters();
    a.conceptApi.listConcepts.mockResolvedValueOnce(page).mockResolvedValueOnce({ items: [other], next_cursor: null });
    const { rerender } = render(<ConceptGraphWorkspace {...a} />);
    await flush();
    await act(async () => { fireEvent.click(choose(root.title)); });
    await act(async () => { fireEvent.click(choose('Next page')); });
    expect(a.conceptApi.listConcepts).toHaveBeenLastCalledWith({ limit: 50, cursor: 'page-two' }, expect.any(AbortSignal));
    expect(choose(other.title)).toBeVisible();
    expect(a.neighborhoodApi.getNeighborhood).toHaveBeenCalledTimes(1);
    expect(screen.getByText(detail.description)).toBeVisible();

    const b = adapters();
    rerender(<ConceptGraphWorkspace {...a} neighborhoodApi={b.neighborhoodApi} />);
    expect(choose(other.title)).toBeVisible();
    expect(a.conceptApi.listConcepts).toHaveBeenCalledTimes(2);
    expect(b.neighborhoodApi.getNeighborhood).not.toHaveBeenCalled();
    expectUnselected();
    await act(async () => { fireEvent.click(choose(other.title)); });
    expect(b.neighborhoodApi.getNeighborhood).toHaveBeenCalledOnce();
    rerender(<ConceptGraphWorkspace conceptApi={b.conceptApi} neighborhoodApi={b.neighborhoodApi} />);
    expect(b.conceptApi.listConcepts.mock.calls).toEqual([[{ limit: 50 }, expect.any(AbortSignal)]]);
    expect(b.neighborhoodApi.getNeighborhood).toHaveBeenCalledOnce();
    expectUnselected();
    await flush();
    expect(choose(root.title)).toBeVisible();
  });

  it.each(['neighborhood', 'detail'] as const)('aborts the pending %s on scope change and ignores its actual settlement after returning', async (pending) => {
    const a = adapters();
    const oldGraph = deferred<GraphNeighborhood>();
    const oldDetail = deferred<GraphConceptDetail>();
    if (pending === 'neighborhood') a.neighborhoodApi.getNeighborhood.mockReturnValueOnce(oldGraph.promise);
    else a.conceptApi.getConcept.mockReturnValueOnce(oldDetail.promise);
    const { rerender } = render(<ConceptGraphWorkspace {...a} />);
    await flush();
    await act(async () => { fireEvent.click(choose(root.title)); });
    const signal = pending === 'neighborhood'
      ? a.neighborhoodApi.getNeighborhood.mock.calls[0]?.[2]
      : a.conceptApi.getConcept.mock.calls[0]?.[1];
    expect(signal?.aborted).toBe(false);
    const replacement = pending === 'detail' ? { ...a, conceptApi: adapters().conceptApi } : { ...a, neighborhoodApi: null };
    rerender(<ConceptGraphWorkspace {...replacement} />);
    expect(signal?.aborted).toBe(true);
    rerender(<ConceptGraphWorkspace {...a} />);
    expectUnselected();
    await act(async () => {
      if (pending === 'neighborhood') oldGraph.resolve(graph);
      else oldDetail.resolve(detail);
    });
    expectUnselected();
    expect(choose(root.title)).toHaveAttribute('aria-pressed', 'false');
    expect(a.neighborhoodApi.getNeighborhood).toHaveBeenCalledTimes(1);
    expect(a.conceptApi.getConcept).toHaveBeenCalledTimes(pending === 'detail' ? 1 : 0);
  });

  it('passes through the learner adapter and performs no learner read before actual root choice', async () => {
    const a = adapters();
    const getQualitative = vi.fn<LearnerApi['getQualitative']>().mockImplementation(async (id) => ({
      concept_id: id,
      dimensions: {
        recognition: { state: 'assessed', description: `Assessed understanding of ${id}` },
        conceptual_intuition: { state: 'unknown', description: null },
        formal_derivation: { state: 'not_applicable', description: null },
        problem_solving: { state: 'unknown', description: null },
        retention: { state: 'assessed', description: 'Formula retention confirmed' },
      },
    }));
    const learnerApi = { getQualitative };

    const { rerender } = render(
      <ConceptGraphWorkspace {...a} learnerApi={learnerApi} currentConceptId={child.id} />,
    );
    await flush();

    expect(catalog().getByRole('navigation', { name: 'Concept catalog pages' })).toBeVisible();
    expect(getQualitative).not.toHaveBeenCalled();
    expect(within(screen.getByRole('region', { name: 'Learner understanding' })).getByRole('status')).toHaveTextContent('No concept selected.');

    const rootButton = choose(root.title);
    await act(async () => {
      fireEvent.click(rootButton);
    });

    expect(a.neighborhoodApi.getNeighborhood).toHaveBeenCalledWith(root.id, undefined, expect.any(AbortSignal));
    expect(getQualitative).toHaveBeenCalledWith(root.id, expect.any(AbortSignal));
    expect(within(screen.getByRole('region', { name: 'Learner understanding' })).getByText('Recognition')).toBeVisible();
    expect(screen.getByText(`Assessed understanding of ${root.id}`)).toBeVisible();

    rerender(<ConceptGraphWorkspace {...a} learnerApi={null} />);
    expect(screen.queryByRole('region', { name: 'Learner understanding' })).not.toBeInTheDocument();
  });
});
