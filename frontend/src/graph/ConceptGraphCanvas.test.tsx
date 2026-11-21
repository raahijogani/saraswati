import { StrictMode } from 'react';
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type cytoscape from 'cytoscape';
import { ConceptGraphCanvas } from './ConceptGraphCanvas';
import { projectGraphElements, type GraphElementInput } from './graphElements';

const construct = vi.hoisted(() => vi.fn<(options: cytoscape.CytoscapeOptions) => unknown>());
vi.mock('cytoscape', () => ({ default: construct }));

const a = '11111111-1111-4111-8111-111111111111';
const b = '22222222-2222-4222-8222-222222222222';
const graph: GraphElementInput = {
  nodes: [{ id: a, title: 'Foundation' }, { id: b, title: 'Target' }],
  edges: [{ id: '33333333-3333-4333-8333-333333333333', source_concept_id: a,
    target_concept_id: b, edge_type: 'prerequisite_of' }],
};
const empty: GraphElementInput = { nodes: [], edges: [] };

function makeCore(options: cytoscape.CytoscapeOptions) {
  const projected = options.elements as ReturnType<typeof projectGraphElements>;
  const classes = new Map(projected.map(({ data }) => [data.id, new Set<string>()]));
  return {
    classes,
    destroy: vi.fn(),
    batch: vi.fn((callback: () => void) => callback()),
    elements: () => ({ removeClass: (names: string) => {
      for (const set of classes.values()) for (const name of names.split(' ')) set.delete(name);
    } }),
    getElementById: (id: string) => ({ addClass: (name: string) => classes.get(id)?.add(name) }),
  };
}

function options(index: number) { return construct.mock.calls[index][0]; }
function core(index: number) { return construct.mock.results[index].value as ReturnType<typeof makeCore>; }

beforeEach(() => { construct.mockReset().mockImplementation(makeCore); });

describe('ConceptGraphCanvas', () => {
  it('uses the dedicated hidden, unfocusable host with static layout and disabled user interaction', () => {
    const { container } = render(<ConceptGraphCanvas graph={graph} />);
    const wrapper = container.firstElementChild!;
    expect(wrapper).toHaveAttribute('aria-hidden', 'true');
    expect(wrapper.querySelector('[tabindex], button, a[href], input')).toBeNull();
    expect(wrapper).not.toHaveAttribute('tabindex');
    expect(construct.mock.calls).toEqual([[expect.objectContaining({
      container: wrapper.firstElementChild,
      elements: projectGraphElements(graph),
      layout: { name: 'breadthfirst', directed: true, animate: false },
      userPanningEnabled: false, userZoomingEnabled: false, boxSelectionEnabled: false,
      autoungrabify: true, autounselectify: true,
    })]]);
  });

  it('uses CMU, bounded labels, directed edge arrows and a distinct combined marker', () => {
    render(<ConceptGraphCanvas graph={graph} />);
    expect(options(0).style).toEqual([
      expect.objectContaining({ selector: 'node', style: expect.objectContaining({
        'font-family': 'CMU Serif', label: 'data(label)', 'text-wrap': 'ellipsis',
      }) }),
      expect.objectContaining({ selector: 'node.is-selected', style: expect.objectContaining({ 'border-color': '#ff9e64' }) }),
      expect.objectContaining({ selector: 'node.is-current', style: expect.objectContaining({ 'background-color': '#ff9e64' }) }),
      expect.objectContaining({ selector: 'node.is-selected.is-current', style: expect.objectContaining({ 'border-color': '#c0caf5' }) }),
      expect.objectContaining({ selector: 'edge', style: expect.objectContaining({
        'font-family': 'CMU Serif', label: 'data(edgeType)', 'target-arrow-shape': 'triangle',
      }) }),
    ]);
  });

  it('changes only markers on the existing core, without creating nodes for unknown IDs', () => {
    const { rerender } = render(<ConceptGraphCanvas graph={graph} selectedConceptId={a} />);
    const active = core(0);
    expect(active.classes.get(`concept:${a}`)).toEqual(new Set(['is-selected']));
    rerender(<ConceptGraphCanvas graph={graph} selectedConceptId={b} currentConceptId={b} />);
    expect(construct).toHaveBeenCalledTimes(1);
    expect(active.batch).toHaveBeenCalled();
    expect(active.classes.get(`concept:${a}`)).toEqual(new Set());
    expect(active.classes.get(`concept:${b}`)).toEqual(new Set(['is-selected', 'is-current']));
    rerender(<ConceptGraphCanvas graph={graph} selectedConceptId="missing" />);
    expect(construct).toHaveBeenCalledTimes(1);
    expect(active.classes.has('concept:missing')).toBe(false);
    expect(active.classes.get(`concept:${b}`)).toEqual(new Set());
  });

  it('replaces and destroys exact cores, and keeps the host through an empty graph', () => {
    const { rerender, unmount } = render(<ConceptGraphCanvas graph={graph} />);
    const host = options(0).container;
    rerender(<ConceptGraphCanvas graph={{ ...graph }} />);
    expect(core(0).destroy).toHaveBeenCalledTimes(1);
    expect(options(1).container).toBe(host);
    rerender(<ConceptGraphCanvas graph={empty} />);
    expect(core(1).destroy).toHaveBeenCalledTimes(1);
    expect(construct).toHaveBeenCalledTimes(2);
    expect(host).toBeInTheDocument();
    const message = screen.getByText('No concepts to display.');
    expect(host?.nextElementSibling).toBe(message);
    rerender(<ConceptGraphCanvas graph={graph} />);
    expect(options(2).container).toBe(host);
    expect(message).not.toBeInTheDocument();
    unmount();
    expect(core(2).destroy).toHaveBeenCalledTimes(1);
  });

  it('destroys the discarded StrictMode setup, then the replay on unmount', () => {
    const { unmount } = render(<StrictMode><ConceptGraphCanvas graph={graph} /></StrictMode>);
    expect(construct).toHaveBeenCalledTimes(2);
    expect(core(0).destroy).toHaveBeenCalledTimes(1);
    expect(core(1).destroy).not.toHaveBeenCalled();
    unmount();
    expect(core(1).destroy).toHaveBeenCalledTimes(1);
    expect(core(0).destroy).toHaveBeenCalledTimes(1);
  });

  it('recovers on replacement after a failed constructor and cleans up the recovered core', () => {
    construct.mockImplementationOnce(() => { throw new Error('private render failure'); });
    const { rerender, unmount } = render(<ConceptGraphCanvas graph={graph} />);
    const message = screen.getByText('Graph visualization unavailable.');
    const failedHost = options(0).container;
    expect(failedHost).toBeInTheDocument();
    expect(failedHost?.nextElementSibling).toBe(message);
    expect(screen.queryByText('private render failure')).not.toBeInTheDocument();
    rerender(<ConceptGraphCanvas graph={graph} selectedConceptId={a} />);
    expect(message).toBeInTheDocument();
    expect(construct).toHaveBeenCalledTimes(1);
    rerender(<ConceptGraphCanvas graph={{ ...graph }} selectedConceptId={a} />);
    expect(construct).toHaveBeenCalledTimes(2);
    expect(options(1).container).toBe(failedHost);
    expect(message).not.toBeInTheDocument();
    expect(core(1).classes.get(`concept:${a}`)).toEqual(new Set(['is-selected']));
    unmount();
    expect(core(1).destroy).toHaveBeenCalledTimes(1);
  });
});
