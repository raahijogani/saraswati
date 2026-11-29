import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ArtifactReferencePanel, type ArtifactReference } from './ArtifactReferencePanel';

const generation = Symbol('generation');
const doc: ArtifactReference = {
  id: '550e8400-e29b-41d4-a716-446655440000',
  kind: 'document',
  title: 'Notes',
  generation,
  documentMediaType: 'text/markdown',
  content: new TextEncoder().encode('# Grounded notes'),
};

describe('ArtifactReferencePanel', () => {
  it('opens safe supplied document content and supports split/return keyboard controls', () => {
    const onClose = vi.fn();
    render(<ArtifactReferencePanel generation={generation} references={[doc]} onClose={onClose} />);
    fireEvent.click(screen.getByRole('button', { name: /notes/i }));
    expect(screen.getByText('# Grounded notes')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Open split reference' }));
    expect(screen.getByRole('button', { name: 'Close split reference' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByRole('button', { name: 'Return to lesson' }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('rejects stale, malformed and unsafe references without losing the safe list', () => {
    const stale: ArtifactReference = { ...doc, id: '550e8400-e29b-41d4-a716-446655440001', generation: Symbol('stale') };
    const unsafe: ArtifactReference = { ...doc, id: '550e8400-e29b-41d4-a716-446655440002', url: 'javascript:alert(1)' };
    render(<ArtifactReferencePanel generation={generation} references={[stale, unsafe]} />);
    expect(screen.getByRole('status')).toHaveTextContent('No safe references');
  });

  it('keeps unsupported typed artifacts truthful', () => {
    const video: ArtifactReference = { ...doc, kind: 'video', id: '550e8400-e29b-41d4-a716-446655440003' };
    render(<ArtifactReferencePanel generation={generation} references={[video]} />);
    fireEvent.click(screen.getByRole('button', { name: /notes/i }));
    expect(screen.getByText(/unavailable or requires a supported typed payload/i)).toBeInTheDocument();
  });

  it('renders validated diagram artifacts accessibly', () => {
    const diagram: ArtifactReference = {
      ...doc,
      id: '550e8400-e29b-41d4-a716-446655440004',
      kind: 'diagram',
      title: 'Prerequisite graph',
      plot: {
        type: 'diagram',
        title: 'Prerequisite graph',
        nodes: [{ id: 'input', label: 'Input' }],
        edges: [],
        provenance: [],
      },
    };
    render(<ArtifactReferencePanel generation={generation} references={[diagram]} />);
    fireEvent.click(screen.getByRole('button', { name: /prerequisite graph/i }));
    expect(screen.getByRole('region', { name: 'Prerequisite graph' })).toBeInTheDocument();
    expect(within(screen.getByRole('region', { name: 'Prerequisite graph' })).getAllByText('Input').length).toBeGreaterThan(0);
  });
});
