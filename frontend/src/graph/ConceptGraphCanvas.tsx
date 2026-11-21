import { useEffect, useRef, useState } from 'react';
import cytoscape from 'cytoscape';
import { projectGraphElements, type GraphElementInput } from './graphElements';

export interface ConceptGraphCanvasProps {
  /** Preserve graph identity for highlight-only updates. */
  readonly graph: GraphElementInput;
  readonly selectedConceptId?: string | null;
  readonly currentConceptId?: string | null;
}

const EMPTY_GRAPH_MESSAGE = 'No concepts to display.';
const ERROR_GRAPH_MESSAGE = 'Graph visualization unavailable.';

/**
 * Cytoscape stylesheet using only design token colors (#1a1b26, #c0caf5, #ff9e64)
 * and CMU Serif typography, with static selectors only.
 */
const CYTOSCAPE_STYLESHEET: cytoscape.StylesheetJson = [
  {
    selector: 'node',
    style: {
      'label': 'data(label)',
      'color': '#c0caf5',
      'background-color': '#1a1b26',
      'border-color': '#c0caf5',
      'border-width': 1,
      'font-family': 'CMU Serif',
      'font-size': 12,
      'text-valign': 'center',
      'text-halign': 'center',
      'shape': 'roundrectangle',
      'width': 148,
      'height': 34,
      'text-wrap': 'ellipsis',
      'text-max-width': '132px',
    },
  },
  {
    selector: 'node.is-selected',
    style: {
      'border-color': '#ff9e64',
      'border-width': 2,
    },
  },
  {
    selector: 'node.is-current',
    style: {
      'background-color': '#ff9e64',
      'color': '#1a1b26',
    },
  },
  {
    selector: 'node.is-selected.is-current',
    style: {
      'border-color': '#c0caf5',
    },
  },
  {
    selector: 'edge',
    style: {
      'curve-style': 'bezier',
      'target-arrow-shape': 'triangle',
      'target-arrow-color': '#c0caf5',
      'line-color': '#c0caf5',
      'width': 1,
      'label': 'data(edgeType)',
      'color': '#c0caf5',
      'font-family': 'CMU Serif',
      'font-size': 10,
      'text-rotation': 'autorotate',
      'text-background-color': '#1a1b26',
      'text-background-opacity': 1,
      'text-background-padding': '2px',
    },
  },
];

/** Supplementary, noninteractive visual; pair it with accessible concept and relationship controls. */
export function ConceptGraphCanvas({
  graph,
  selectedConceptId,
  currentConceptId,
}: ConceptGraphCanvasProps): JSX.Element {
  const containerRef = useRef<HTMLDivElement>(null);
  const cyRef = useRef<cytoscape.Core | null>(null);
  const [initError, setInitError] = useState(false);

  // Core initialization effect dependent ONLY on graph identity
  useEffect(() => {
    setInitError(false);

    if (graph.nodes.length === 0) {
      cyRef.current = null;
      return;
    }

    const container = containerRef.current;
    if (!container) {
      return;
    }

    let cy: cytoscape.Core;
    try {
      cy = cytoscape({
        container,
        elements: projectGraphElements(graph),
        layout: {
          name: 'breadthfirst',
          directed: true,
          animate: false,
        },
        userPanningEnabled: false,
        userZoomingEnabled: false,
        boxSelectionEnabled: false,
        autoungrabify: true,
        autounselectify: true,
        style: CYTOSCAPE_STYLESHEET,
      });
      cyRef.current = cy;
    } catch {
      setInitError(true);
      return;
    }

    return () => {
      if (cyRef.current === cy) {
        cyRef.current = null;
      }
      cy.destroy();
    };
  }, [graph]);

  // Highlight update effect dependent on graph identity and highlight IDs
  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) {
      return;
    }

    cy.batch(() => {
      cy.elements().removeClass('is-selected is-current');
      if (selectedConceptId) {
        cy.getElementById(`concept:${selectedConceptId}`).addClass('is-selected');
      }
      if (currentConceptId) {
        cy.getElementById(`concept:${currentConceptId}`).addClass('is-current');
      }
    });
  }, [graph, selectedConceptId, currentConceptId]);

  let overlayMessage: string | null = null;
  if (graph.nodes.length === 0) {
    overlayMessage = EMPTY_GRAPH_MESSAGE;
  } else if (initError) {
    overlayMessage = ERROR_GRAPH_MESSAGE;
  }

  return (
    <div
      className="relative h-full w-full min-h-[16rem] bg-background font-serif"
      aria-hidden="true"
    >
      <div
        ref={containerRef}
        className="h-full w-full min-h-[16rem]"
      />
      {overlayMessage && (
        <div className="absolute inset-0 flex items-center justify-center bg-background text-foreground font-serif text-sm">
          {overlayMessage}
        </div>
      )}
    </div>
  );
}
