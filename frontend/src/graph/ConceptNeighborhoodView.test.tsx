import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { GraphNeighborhood, GraphNeighborhoodApi } from '../api/graphNeighborhood';
import type { GraphApi, GraphConceptDetail } from '../api/graph';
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
});
