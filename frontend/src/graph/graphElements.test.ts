import { describe, expect, it } from 'vitest';
import type { components } from '../api/generated/v1';
import { projectGraphElements, type GraphElementHighlights } from './graphElements';

const concepts = ['Base', 'Left', 'Right', 'Result'].map((title, index) => ({
  id: `10000000-0000-0000-0000-00000000000${index}`,
  title,
}));
const [base, left, right, result] = concepts;
type EdgeType = components['schemas']['EdgeType'];
const edge = (id: string, source: (typeof concepts)[number], target: (typeof concepts)[number],
  edge_type: EdgeType = 'prerequisite_of') => ({
  id, source_concept_id: source.id, target_concept_id: target.id, edge_type,
});

describe('projectGraphElements', () => {
  it('keeps the nodes-first order and all four directed links in a diamond', () => {
    const edges = [edge(base.id, base, left), edge(left.id, base, right),
      edge(right.id, left, result), edge(result.id, right, result)];
    expect(projectGraphElements({ nodes: concepts, edges })).toEqual([
      ...concepts.map(({ id, title }) => ({
        group: 'nodes', data: { id: `concept:${id}`, conceptId: id, label: title }, classes: '',
      })),
      ...[
        [base.id, base.id, left.id], [left.id, base.id, right.id],
        [right.id, left.id, result.id], [result.id, right.id, result.id],
      ].map(([id, source, target]) => ({
        group: 'edges',
        data: { id: `edge:${id}`, source: `concept:${source}`, target: `concept:${target}`,
          edgeType: 'prerequisite_of' },
      })),
    ]); // Concept and edge UUIDs can coincide without renderer ID collisions.
  });

  it('preserves all six edge types without collapsing parallel typed edges', () => {
    const types = ['prerequisite_of', 'implies', 'derived_from', 'generalizes',
      'analogous_to', 'applied_in'] as const satisfies readonly EdgeType[];
    const edges = types.map((type, index) =>
      edge(`20000000-0000-0000-0000-00000000000${index}`, base, left, type));
    const projected = projectGraphElements({ nodes: [base, left], edges });
    expect(projected.slice(2).map(({ data }) => 'edgeType' in data && data.edgeType)).toEqual(types);
  });

  it('copies only renderer fields into fresh mutable records, preserving labels verbatim', () => {
    const title = '<b>Rich & plain</b> .node#test';
    const node = Object.freeze({ ...base, title, description: 'not a renderer field' });
    const link = Object.freeze({ ...edge(base.id, base, left, 'implies'), weight: 42 });
    const input = Object.freeze({ nodes: Object.freeze([node, Object.freeze({ ...left })]),
      edges: Object.freeze([link]) });
    const first = projectGraphElements(input);
    const second = projectGraphElements(input);
    expect(first).toEqual(second);
    const [projectedNode, , projectedEdge] = first;
    expect(projectedNode).toEqual({ group: 'nodes', classes: '',
      data: { id: `concept:${base.id}`, conceptId: base.id, label: title } });
    expect(projectedEdge).toEqual({ group: 'edges',
      data: { id: `edge:${base.id}`, source: `concept:${base.id}`, target: `concept:${left.id}`,
        edgeType: 'implies' } });
    expect(first).not.toBe(second);
    for (let index = 0; index < first.length; index++) {
      expect(first[index]).not.toBe(second[index]);
      expect(first[index].data).not.toBe(second[index].data);
    }
    if (projectedNode.group !== 'nodes' || projectedEdge.group !== 'edges') throw new Error('Unexpected groups');
    projectedNode.data.label = 'changed';
    projectedEdge.data.edgeType = 'applied_in';
    expect(second[0]).toMatchObject({ data: { label: title } });
    expect(second[2]).toMatchObject({ data: { edgeType: 'implies' } });
    expect(node.title).toBe(title);
    expect(link.edge_type).toBe('implies');
  });

  it.each<[GraphElementHighlights | undefined, string[]]>([
    [undefined, ['', '']],
    [{ selectedConceptId: null, currentConceptId: 'unknown' }, ['', '']],
    [{ selectedConceptId: base.id }, ['is-selected', '']],
    [{ currentConceptId: left.id }, ['', 'is-current']],
    [{ selectedConceptId: base.id, currentConceptId: left.id }, ['is-selected', 'is-current']],
    [{ selectedConceptId: base.id, currentConceptId: base.id }, ['is-selected is-current', '']],
  ])('projects independent selection and current markers for %j', (highlights, expected) => {
    const elements = projectGraphElements({ nodes: [base, left], edges: [edge(base.id, base, left)] }, highlights);
    expect(elements.slice(0, 2).map((el) => 'classes' in el && el.classes)).toEqual(expected);
    expect(elements[2]).not.toHaveProperty('classes');
  });

  it('returns no elements for an empty projection', () => {
    expect(projectGraphElements({ nodes: [], edges: [] }, { selectedConceptId: base.id })).toEqual([]);
  });
});
