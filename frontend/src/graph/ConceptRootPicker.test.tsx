import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { GraphConceptPage } from '../api/graph';
import { ConceptRootPicker } from './ConceptRootPicker';

type ConceptItem = GraphConceptPage['items'][number];

const sampleItems: readonly ConceptItem[] = [
  { id: '10000000-0000-0000-0000-000000000001', title: 'Calculus' },
  { id: '10000000-0000-0000-0000-000000000002', title: 'Linear Algebra' },
  { id: '10000000-0000-0000-0000-000000000003', title: 'Probability' },
];

describe('ConceptRootPicker', () => {
  it('renders ordered native concept buttons and selects the exact ID without submitting parent form', () => {
    const onChooseRoot = vi.fn();
    const onSubmit = vi.fn((event) => event.preventDefault());

    render(
      <form onSubmit={onSubmit}>
        <ConceptRootPicker
          items={sampleItems}
          rootConceptId={null}
          onChooseRoot={onChooseRoot}
        />
      </form>,
    );

    const region = screen.getByRole('region', { name: 'Choose a graph starting concept' });
    expect(region).toBeVisible();
    expect(
      within(region).getByRole('heading', { level: 2, name: 'Choose a graph starting concept' }),
    ).toBeVisible();

    const list = within(region).getByRole('list');
    const buttons = within(list).getAllByRole('button');
    expect(buttons).toHaveLength(3);
    expect(buttons.map((b) => b.textContent)).toEqual([
      'Calculus',
      'Linear Algebra',
      'Probability',
    ]);

    for (const button of buttons) {
      expect(button).toBeInstanceOf(HTMLButtonElement);
      expect(button).toHaveAttribute('type', 'button');
      expect(button).toHaveAttribute('aria-pressed', 'false');
    }

    fireEvent.click(buttons[1]);
    expect(onChooseRoot).toHaveBeenCalledTimes(1);
    expect(onChooseRoot).toHaveBeenCalledWith(sampleItems[1].id);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('handles controlled press marker, preserves button identity and focus on root updates, and handles off-page and null roots', () => {
    const onChooseRoot = vi.fn();
    const { rerender } = render(
      <ConceptRootPicker
        items={sampleItems}
        rootConceptId={sampleItems[1].id}
        onChooseRoot={onChooseRoot}
      />,
    );

    const button0 = screen.getByRole('button', { name: 'Calculus' });
    const button1 = screen.getByRole('button', { name: 'Linear Algebra' });
    const button2 = screen.getByRole('button', { name: 'Probability' });

    expect(button0).toHaveAttribute('aria-pressed', 'false');
    expect(button1).toHaveAttribute('aria-pressed', 'true');
    expect(button2).toHaveAttribute('aria-pressed', 'false');

    const marker = screen.getByText('Graph root');
    expect(marker).toBeVisible();
    expect(within(button1).queryByText('Graph root')).toBeNull();

    button1.focus();
    expect(button1).toHaveFocus();

    // Rerender with different root concept
    rerender(
      <ConceptRootPicker
        items={sampleItems}
        rootConceptId={sampleItems[0].id}
        onChooseRoot={onChooseRoot}
      />,
    );

    const button1After = screen.getByRole('button', { name: 'Linear Algebra' });
    expect(button1After).toBe(button1);
    expect(button1After).toHaveFocus();
    expect(button1After).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('button', { name: 'Calculus' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('Graph root')).toBeVisible();

    // Off-page root ID
    rerender(
      <ConceptRootPicker
        items={sampleItems}
        rootConceptId="99999999-9999-9999-9999-999999999999"
        onChooseRoot={onChooseRoot}
      />,
    );

    for (const button of screen.getAllByRole('button')) {
      expect(button).toHaveAttribute('aria-pressed', 'false');
    }
    expect(screen.queryByText('Graph root')).not.toBeInTheDocument();

    // Null root ID
    rerender(
      <ConceptRootPicker
        items={sampleItems}
        rootConceptId={null}
        onChooseRoot={onChooseRoot}
      />,
    );

    for (const button of screen.getAllByRole('button')) {
      expect(button).toHaveAttribute('aria-pressed', 'false');
    }
    expect(screen.queryByText('Graph root')).not.toBeInTheDocument();
    expect(onChooseRoot).not.toHaveBeenCalled();
  });

  it('binds each region to its own visible heading across multiple instances', () => {
    render(
      <>
        <ConceptRootPicker
          items={sampleItems}
          rootConceptId={null}
          onChooseRoot={vi.fn()}
        />
        <ConceptRootPicker
          items={sampleItems}
          rootConceptId={null}
          onChooseRoot={vi.fn()}
        />
      </>,
    );

    const regions = screen.getAllByRole('region', { name: 'Choose a graph starting concept' });
    expect(regions).toHaveLength(2);

    const headings = screen.getAllByRole('heading', {
      level: 2,
      name: 'Choose a graph starting concept',
    });
    expect(headings).toHaveLength(2);

    expect(headings[0].id).toBeTruthy();
    expect(headings[1].id).toBeTruthy();
    expect(headings[0].id).not.toBe(headings[1].id);

    expect(regions[0]).toHaveAttribute('aria-labelledby', headings[0].id);
    expect(regions[1]).toHaveAttribute('aria-labelledby', headings[1].id);
  });

  it('shows fixed guidance without buttons or list when items is empty', () => {
    const onChooseRoot = vi.fn();
    render(
      <ConceptRootPicker
        items={[]}
        rootConceptId={null}
        onChooseRoot={onChooseRoot}
      />,
    );

    const region = screen.getByRole('region', { name: 'Choose a graph starting concept' });
    expect(region).toBeVisible();
    expect(
      within(region).getByRole('heading', { level: 2, name: 'Choose a graph starting concept' }),
    ).toBeVisible();

    expect(screen.getByText('No concepts on this page.')).toBeVisible();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
  });

  it('treats titles as literal text and labels blank or whitespace legacy titles with fallback without exposing IDs', () => {
    const literalMarkupTitle = '<strong>Vectors & Tensors</strong>';
    const items: readonly ConceptItem[] = [
      { id: '10000000-0000-0000-0000-000000000010', title: literalMarkupTitle },
      { id: '10000000-0000-0000-0000-000000000020', title: '   \t  ' },
      { id: '10000000-0000-0000-0000-000000000030', title: '' },
    ];

    render(
      <ConceptRootPicker
        items={items}
        rootConceptId={null}
        onChooseRoot={vi.fn()}
      />,
    );

    const markupButton = screen.getByRole('button', { name: literalMarkupTitle });
    expect(markupButton.textContent).toBe(literalMarkupTitle);
    expect(markupButton.querySelector('strong')).toBeNull();

    const fallbackButtons = screen.getAllByRole('button', { name: 'Untitled concept' });
    expect(fallbackButtons).toHaveLength(2);

    for (const item of items) {
      expect(screen.queryByText(item.id)).not.toBeInTheDocument();
    }
  });
});
