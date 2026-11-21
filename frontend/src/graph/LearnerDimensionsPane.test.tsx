import { describe, expect, it } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { LearnerDimensionsPane, type LearnerDimensionsPaneState } from './LearnerDimensionsPane';

const reasoning = '  Compare definitions.\nThen inspect <img src="example"> and **notation**.  ';
const ready = {
  status: 'ready',
  dimensions: {
    retention: { state: 'assessed', description: 'Recalls symbols after a delay.' },
    problem_solving: { state: 'not_applicable', description: 'Not probed for this concept.' },
    formal_derivation: { state: 'unknown', description: ' \n\t ' },
    conceptual_intuition: { state: 'unknown', description: 'Initial observation only.' },
    recognition: { state: 'assessed', description: reasoning },
  },
} as const satisfies LearnerDimensionsPaneState;

describe('LearnerDimensionsPane', () => {
  it('uses independent visible heading labels for each instance', () => {
    render(<><LearnerDimensionsPane state={ready} /><LearnerDimensionsPane state={ready} /></>);
    const ids = screen.getAllByRole('region', { name: 'Learner understanding' }).map((region) => {
      const heading = within(region).getByRole('heading', { name: 'Learner understanding', level: 2 });
      expect(heading).toBeVisible();
      expect(heading.id).not.toBe('');
      expect(region).toHaveAttribute('aria-labelledby', heading.id);
      return heading.id;
    });
    expect(ids).toHaveLength(2);
    expect(new Set(ids).size).toBe(2);
  });

  it('shows exactly the ordered terms, state labels and supplied literal descriptions', () => {
    const { container } = render(<LearnerDimensionsPane state={ready} />);
    const entries = [...container.querySelectorAll('dl > div')];
    expect(entries.map((entry) => [
      entry.querySelector('dt')?.textContent,
      entry.querySelector('dd > span')?.textContent,
      entry.querySelector('dd > p')?.textContent ?? null,
    ])).toEqual([
      ['Recognition', 'Assessed', reasoning],
      ['Conceptual intuition', 'Unknown', 'Initial observation only.'],
      ['Formal derivation', 'Unknown', null],
      ['Problem solving', 'Not applicable', 'Not probed for this concept.'],
      ['Retention', 'Assessed', 'Recalls symbols after a delay.'],
    ]);
    expect(entries[0].querySelector('p')).toHaveClass('whitespace-pre-wrap');
    expect(container.querySelector('img, strong, a, button')).toBeNull();
  });

  it('keeps status outside busy content and removes ready descriptions immediately in each non-ready state', () => {
    const { container, rerender } = render(<LearnerDimensionsPane state={ready} />);
    const status = screen.getByRole('status');
    expect(status).toHaveAttribute('aria-live', 'polite');
    const transitions = [
      ['loading', 'Loading learner understanding…'],
      ['unavailable', 'Learner understanding unavailable.'],
      ['unselected', 'No concept selected.'],
    ] as const;
    for (const [next, message] of transitions) {
      rerender(<LearnerDimensionsPane state={ready} />);
      expect(status).toBeEmptyDOMElement();
      expect(container.querySelector('dl')).not.toBeNull();
      rerender(<LearnerDimensionsPane state={{ status: next }} />);
      expect(screen.getByRole('status')).toBe(status);
      expect(status.textContent).toBe(message);
      expect(status.closest('[aria-busy="true"]')).toBeNull();
      expect(Boolean(container.querySelector('[aria-busy="true"]'))).toBe(next === 'loading');
      expect(container.querySelector('dl')).toBeNull();
      expect(container.textContent).not.toContain(reasoning);
    }
  });
});
