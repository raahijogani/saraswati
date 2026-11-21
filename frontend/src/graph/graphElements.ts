import type { components } from '../api/generated/v1';

export interface GraphElementInput {
  readonly nodes: readonly components['schemas']['ConceptSummaryResponse'][];
  readonly edges: readonly components['schemas']['EdgeSummaryResponse'][];
}

export interface GraphElementHighlights {
  readonly selectedConceptId?: string | null;
  readonly currentConceptId?: string | null;
}

export interface GraphRenderNodeData {
  id: string;
  conceptId: string;
  label: string;
}

export interface GraphRenderNodeElement {
  group: 'nodes';
  data: GraphRenderNodeData;
  classes: string;
}

export interface GraphRenderEdgeData {
  id: string;
  source: string;
  target: string;
  edgeType: components['schemas']['EdgeType'];
}

export interface GraphRenderEdgeElement {
  group: 'edges';
  data: GraphRenderEdgeData;
}

export type GraphRenderElement = GraphRenderNodeElement | GraphRenderEdgeElement;

/** Project validated compact graph data; this is not a validation boundary. */
export function projectGraphElements(
  graph: GraphElementInput,
  highlights?: GraphElementHighlights,
): GraphRenderElement[] {
  const selectedConceptId = highlights?.selectedConceptId;
  const currentConceptId = highlights?.currentConceptId;

  const elements: GraphRenderElement[] = [];

  for (const node of graph.nodes) {
    const isSelected = node.id === selectedConceptId;
    const isCurrent = node.id === currentConceptId;

    let classes = '';
    if (isSelected && isCurrent) {
      classes = 'is-selected is-current';
    } else if (isSelected) {
      classes = 'is-selected';
    } else if (isCurrent) {
      classes = 'is-current';
    }

    elements.push({
      group: 'nodes',
      data: {
        id: `concept:${node.id}`,
        conceptId: node.id,
        label: node.title,
      },
      classes,
    });
  }

  for (const edge of graph.edges) {
    elements.push({
      group: 'edges',
      data: {
        id: `edge:${edge.id}`,
        source: `concept:${edge.source_concept_id}`,
        target: `concept:${edge.target_concept_id}`,
        edgeType: edge.edge_type,
      },
    });
  }

  return elements;
}
