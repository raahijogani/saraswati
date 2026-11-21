import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ConceptGraphOutline } from './ConceptGraphOutline';
import type { GraphElementInput } from './graphElements';

type GraphEdge = GraphElementInput['edges'][number];
const nodes = ['Foundation', 'Left', 'Right', 'Result', 'Isolated'].map((title, index) => ({
  title, id: `10000000-0000-0000-0000-00000000000${index}`,
}));
const [foundation, left, right, result, isolated] = nodes;
const edge = (
  index: number, source: typeof foundation, target: typeof foundation, edge_type: GraphEdge['edge_type'],
): GraphEdge => ({
  id: `20000000-0000-0000-0000-00000000000${index}`,
  source_concept_id: source.id, target_concept_id: target.id, edge_type,
});
const diamond: GraphElementInput = {
  nodes,
  edges: [edge(0, foundation, left, 'prerequisite_of'), edge(1, foundation, right, 'generalizes'),
    edge(2, left, result, 'implies'), edge(3, right, result, 'applied_in')],
};
const relationships = () => screen.getByRole('region', { name: 'Selected concept relationships' });
const rows = () => within(relationships()).getAllByRole('listitem');

describe('ConceptGraphOutline', () => {
  it('renders ordered native concept buttons and selects the exact ID without submitting the form', () => {
    const select = vi.fn();
    const submit = vi.fn((event) => event.preventDefault());
    render(<form onSubmit={submit}><ConceptGraphOutline graph={diamond} onSelectConcept={select} /></form>);
    const region = screen.getByRole('region', { name: 'Graph concepts' });
    expect(within(region).getByRole('heading', { level: 2, name: 'Graph concepts' })).toBeVisible();
    const buttons = within(within(region).getByRole('list')).getAllByRole('button');
    expect(buttons.map((button) => button.textContent)).toEqual(nodes.map((node) => node.title));
    for (const button of buttons) {
      expect(button).toBeInstanceOf(HTMLButtonElement);
      expect(button).toHaveAttribute('type', 'button');
      expect(button).toHaveAttribute('aria-pressed', 'false');
      expect(button).not.toHaveAttribute('aria-current');
    }
    fireEvent.click(buttons[1]);
    expect(select.mock.calls).toEqual([[left.id]]);
    expect(submit).not.toHaveBeenCalled();
  });

  it('updates independent selection and current markers without moving focus or replacing the button', () => {
    const onSelectConcept = vi.fn();
    const { rerender } = render(<ConceptGraphOutline graph={diamond} selectedConceptId={left.id}
      currentConceptId={right.id} onSelectConcept={onSelectConcept} />);
    const leftButton = screen.getByRole('button', { name: 'Left' });
    const rightButton = screen.getByRole('button', { name: 'Right' });
    expect(leftButton).toHaveAttribute('aria-pressed', 'true');
    expect(leftButton).not.toHaveAttribute('aria-current');
    expect(rightButton).toHaveAttribute('aria-pressed', 'false');
    expect(rightButton).toHaveAttribute('aria-current', 'step');
    leftButton.focus();
    rerender(<ConceptGraphOutline graph={diamond} selectedConceptId={left.id}
      currentConceptId={left.id} onSelectConcept={onSelectConcept} />);
    expect(screen.getByRole('button', { name: 'Left' })).toBe(leftButton);
    expect(leftButton).toHaveFocus();
    expect(leftButton).toHaveAttribute('aria-pressed', 'true');
    expect(leftButton).toHaveAttribute('aria-current', 'step');
    expect(rightButton).not.toHaveAttribute('aria-current');
    expect(screen.getByText('Selected')).toBeVisible();
    expect(screen.getByText('Current')).toBeVisible();
    expect(onSelectConcept).not.toHaveBeenCalled();
  });

  it('treats titles as literal text and labels a legacy blank title without showing its UUID', () => {
    const title = '<strong>Vectors & spaces</strong>';
    const graph: GraphElementInput = {
      nodes: [{ ...left, title }, { ...right, title: ' \t ' }], edges: [edge(0, left, right, 'implies')],
    };
    render(<ConceptGraphOutline graph={graph} selectedConceptId={left.id} onSelectConcept={vi.fn()} />);
    const button = screen.getByRole('button', { name: title });
    expect(button.textContent).toBe(title);
    expect(button.querySelector('strong')).toBeNull();
    expect(screen.getByRole('button', { name: 'Untitled concept' })).toBeVisible();
    expect(rows()[0].textContent).toBe(`${title} → to Untitled concept — Implies`);
  });

  it('binds each region to its own visible heading across multiple instances', () => {
    render(<><ConceptGraphOutline graph={diamond} onSelectConcept={vi.fn()} />
      <ConceptGraphOutline graph={diamond} onSelectConcept={vi.fn()} /></>);
    const ids: string[] = [];
    for (const region of screen.getAllByRole('region', { name: 'Graph concepts' })) {
      const heading = within(region).getByRole('heading', { level: 2 });
      const sub = within(region).getByRole('region', { name: 'Selected concept relationships' });
      const subheading = within(sub).getByRole('heading', { level: 3 });
      expect(region).toHaveAttribute('aria-labelledby', heading.id);
      expect(sub).toHaveAttribute('aria-labelledby', subheading.id);
      ids.push(heading.id, subheading.id);
    }
    expect(new Set(ids).size).toBe(4);
  });

  it('shows no controls for empty input and truthful guidance for absent or isolated selections', () => {
    const onSelectConcept = vi.fn();
    const { rerender } = render(<ConceptGraphOutline graph={{ nodes: [], edges: [] }} onSelectConcept={onSelectConcept} />);
    expect(screen.getByText('No concepts to display.')).toBeVisible();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Selected concept relationships' })).not.toBeInTheDocument();
    rerender(<ConceptGraphOutline graph={diamond} onSelectConcept={onSelectConcept} />);
    expect(within(relationships()).getByText('Select a concept to see its relationships.')).toBeVisible();
    rerender(<ConceptGraphOutline graph={diamond} selectedConceptId="missing" onSelectConcept={onSelectConcept} />);
    expect(within(relationships()).getByText('Select a concept to see its relationships.')).toBeVisible();
    expect(within(relationships()).queryByRole('list')).not.toBeInTheDocument();
    rerender(<ConceptGraphOutline graph={diamond} selectedConceptId={isolated.id} onSelectConcept={onSelectConcept} />);
    expect(within(relationships()).getByText('No relationships in this view.')).toBeVisible();
    expect(within(relationships()).queryByRole('list')).not.toBeInTheDocument();
  });

  it('lists only incident diamond edges in order; the arrow has a spoken equivalent', () => {
    render(<ConceptGraphOutline graph={diamond} selectedConceptId={left.id} onSelectConcept={vi.fn()} />);
    expect(rows().map((row) => row.textContent)).toEqual([
      'Foundation → to Left — Prerequisite of', 'Left → to Result — Implies',
    ]);
    expect(within(rows()[0]).getByText('→')).toHaveAttribute('aria-hidden', 'true');
    expect(within(rows()[0]).getByText('to')).toHaveClass('sr-only');
  });

  it('retains parallel types, reverse direction and a self endpoint once', () => {
    const graph: GraphElementInput = { ...diamond, edges: [
      edge(0, left, right, 'prerequisite_of'), edge(1, left, right, 'implies'),
      edge(2, right, left, 'derived_from'), edge(3, left, left, 'generalizes'),
      edge(4, left, right, 'analogous_to'), edge(5, left, right, 'applied_in'),
    ] };
    render(<ConceptGraphOutline graph={graph} selectedConceptId={left.id} onSelectConcept={vi.fn()} />);
    expect(rows().map((row) => row.textContent)).toEqual([
      'Left → to Right — Prerequisite of', 'Left → to Right — Implies', 'Right → to Left — Derived from',
      'Left → to Left — Generalizes', 'Left → to Right — Analogous to', 'Left → to Right — Applied in',
    ]);
  });
});
