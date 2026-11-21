import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { GraphApi, GraphConceptPage } from '../api/graph';
import { ConceptCatalogPanel } from './ConceptCatalogPanel';

type Api = Pick<GraphApi, 'listConcepts'>;
const p1: GraphConceptPage = {
  items: [{ id: '11111111-1111-1111-1111-111111111111', title: 'Calculus' }, { id: '22222222-2222-2222-2222-222222222222', title: 'Algebra' }],
  next_cursor: 'c2',
};
const p2: GraphConceptPage = {
  items: [{ id: '33333333-3333-3333-3333-333333333333', title: 'Topology' }],
  next_cursor: null,
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  return { promise: new Promise<T>((res) => { resolve = res; }), resolve };
}

describe('ConceptCatalogPanel', () => {
  it('renders named controls, queries first page with limit 50, forwards root, and avoids auto actions', async () => {
    const listConcepts = vi.fn<Api['listConcepts']>().mockResolvedValueOnce(p1);
    const onChooseRoot = vi.fn();
    render(<ConceptCatalogPanel api={{ listConcepts }} rootConceptId={p1.items[0].id} onChooseRoot={onChooseRoot} />);

    const region = screen.getByRole('region', { name: 'Concept catalog' });
    expect(within(region).getByRole('heading', { level: 2, name: 'Concept catalog' })).toBeVisible();

    const nav = screen.getByRole('navigation', { name: 'Concept catalog pages' });
    const first = within(nav).getByRole('button', { name: 'First page' });
    const next = within(nav).getByRole('button', { name: 'Next page' });
    expect(first).toHaveAttribute('type', 'button');
    expect(next).toHaveAttribute('type', 'button');
    expect(first).toHaveAttribute('aria-disabled', 'true');
    expect(next).toHaveAttribute('aria-disabled', 'true');
    const status = screen.getByRole('status');
    expect(status).toHaveTextContent('Loading concept catalog…');
    expect(status.closest('[aria-busy="true"]')).toBeNull();
    expect(screen.queryByRole('region', { name: 'Choose a graph starting concept' })).toBeNull();
    fireEvent.click(first);
    fireEvent.click(next);
    expect(listConcepts).toHaveBeenCalledWith({ limit: 50 }, expect.any(AbortSignal));
    expect(onChooseRoot).not.toHaveBeenCalled();

    await act(async () => {});
    expect(screen.getByRole('status')).toBe(status);
    expect(status).toBeEmptyDOMElement();
    expect(screen.getByRole('region', { name: 'Choose a graph starting concept' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Calculus' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('Graph root')).toBeVisible();
    expect(first).toHaveAttribute('aria-disabled', 'true');
    expect(next).toHaveAttribute('aria-disabled', 'false');
    expect(listConcepts).toHaveBeenCalledTimes(1);
    expect(onChooseRoot).not.toHaveBeenCalled();
  });

  it('navigates explicit pages with limit 50, keeps focus identity across transitions, and selects item', async () => {
    const listConcepts = vi.fn<Api['listConcepts']>().mockResolvedValueOnce(p1).mockResolvedValueOnce(p2).mockResolvedValueOnce(p1);
    const onChooseRoot = vi.fn();
    render(<ConceptCatalogPanel api={{ listConcepts }} rootConceptId={null} onChooseRoot={onChooseRoot} />);
    await act(async () => {});

    fireEvent.click(screen.getByRole('button', { name: 'Algebra' }));
    expect(onChooseRoot).toHaveBeenCalledWith(p1.items[1].id);

    const next = screen.getByRole('button', { name: 'Next page' });
    next.focus();
    expect(next).toHaveFocus();
    fireEvent.click(next);
    expect(next).toHaveFocus();
    expect(next).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('button', { name: 'First page' })).toHaveAttribute('aria-disabled', 'false');

    await act(async () => {});
    expect(next).toHaveFocus();
    expect(screen.getByRole('button', { name: 'Next page' })).toBe(next);
    expect(listConcepts).toHaveBeenLastCalledWith({ limit: 50, cursor: 'c2' }, expect.any(AbortSignal));
    expect(screen.getByRole('button', { name: 'Topology' })).toBeVisible();
    expect(next).toHaveAttribute('aria-disabled', 'true');

    const first = screen.getByRole('button', { name: 'First page' });
    first.focus();
    fireEvent.click(first);
    expect(first).toHaveFocus();
    await act(async () => {});
    expect(first).toHaveFocus();
    expect(listConcepts).toHaveBeenLastCalledWith({ limit: 50 }, expect.any(AbortSignal));
    expect(screen.getByRole('button', { name: 'Calculus' })).toBeVisible();
    expect(first).toHaveAttribute('aria-disabled', 'true');
  });

  it('handles ready-empty semantics and guards against final and self cursors', async () => {
    const emptyPage: GraphConceptPage = { items: [], next_cursor: null };
    const listConcepts = vi.fn<Api['listConcepts']>().mockResolvedValueOnce(emptyPage);
    const { unmount } = render(<ConceptCatalogPanel api={{ listConcepts }} rootConceptId={null} onChooseRoot={vi.fn()} />);
    await act(async () => {});

    expect(screen.getByRole('status')).toBeEmptyDOMElement();
    expect(screen.getByText('No concepts on this page.')).toBeVisible();
    const next = screen.getByRole('button', { name: 'Next page' });
    expect(next).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(next);
    expect(listConcepts).toHaveBeenCalledTimes(1);
    unmount();

    const loopApi: Api = {
      listConcepts: vi.fn<Api['listConcepts']>()
        .mockResolvedValueOnce({ items: [{ id: 'x1', title: 'One' }], next_cursor: 'loop' })
        .mockResolvedValueOnce({ items: [{ id: 'x2', title: 'Two' }], next_cursor: 'loop' }),
    };
    render(<ConceptCatalogPanel api={loopApi} rootConceptId={null} onChooseRoot={vi.fn()} />);
    await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
    await act(async () => {});

    const loopNext = screen.getByRole('button', { name: 'Next page' });
    expect(loopNext).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(loopNext);
    expect(loopApi.listConcepts).toHaveBeenCalledTimes(2);
  });

  it('resets immediately on adapter change including A->B->A and drops late results', async () => {
    const obsolete = deferred<GraphConceptPage>();
    const listA = vi.fn<Api['listConcepts']>().mockResolvedValue(p1).mockResolvedValueOnce(p1)
      .mockReturnValueOnce(obsolete.promise);
    const listB = vi.fn<Api['listConcepts']>().mockResolvedValue(p2);
    const apiA = { listConcepts: listA };
    const apiB = { listConcepts: listB };
    const props = { rootConceptId: null, onChooseRoot: vi.fn() };
    const { rerender } = render(<ConceptCatalogPanel api={apiA} {...props} />);
    await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
    const [query, oldSignal] = listA.mock.calls[1];
    expect(query).toEqual({ limit: 50, cursor: 'c2' });

    rerender(<ConceptCatalogPanel api={apiB} {...props} />);
    expect(oldSignal?.aborted).toBe(true);
    expect(listB.mock.calls).toEqual([[{ limit: 50 }, expect.any(AbortSignal)]]);
    expect(screen.queryByRole('button', { name: 'Calculus' })).not.toBeInTheDocument();
    await act(async () => {});
    expect(screen.getByRole('button', { name: 'Topology' })).toBeVisible();

    rerender(<ConceptCatalogPanel api={apiA} {...props} />);
    expect(listA).toHaveBeenCalledTimes(3);
    expect(listA).toHaveBeenLastCalledWith({ limit: 50 }, expect.any(AbortSignal));
    expect(screen.queryByRole('button', { name: 'Topology' })).not.toBeInTheDocument();
    await act(async () => {});
    expect(screen.getByRole('button', { name: 'Calculus' })).toBeVisible();
    await act(async () => obsolete.resolve(p2));
    expect(screen.getByRole('button', { name: 'Calculus' })).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Topology' })).not.toBeInTheDocument();
    expect(props.onChooseRoot).not.toHaveBeenCalled();
  });

  it('handles diagnostic-free failure on later page with recovery via First page and persistent focus', async () => {
    const listConcepts = vi.fn<Api['listConcepts']>()
      .mockResolvedValueOnce(p1)
      .mockRejectedValueOnce(new Error('private DB connection error at /var/run/secret.sock'))
      .mockResolvedValueOnce(p1);
    render(<ConceptCatalogPanel api={{ listConcepts }} rootConceptId={null} onChooseRoot={vi.fn()} />);
    await act(async () => {});

    const next = screen.getByRole('button', { name: 'Next page' });
    next.focus();
    fireEvent.click(next);
    await act(async () => {});

    expect(screen.getByRole('status')).toHaveTextContent('Concept catalog unavailable.');
    expect(screen.queryByText(/private DB connection/i)).toBeNull();
    expect(screen.queryByText(/secret\.sock/i)).toBeNull();
    expect(screen.queryByRole('region', { name: 'Choose a graph starting concept' })).toBeNull();
    expect(next).toHaveAttribute('aria-disabled', 'true');
    expect(next).toHaveFocus();

    const first = screen.getByRole('button', { name: 'First page' });
    expect(first).toHaveAttribute('aria-disabled', 'false');
    fireEvent.click(first);
    await act(async () => {});

    expect(listConcepts).toHaveBeenLastCalledWith({ limit: 50 }, expect.any(AbortSignal));
    expect(screen.getByRole('status')).toBeEmptyDOMElement();
    expect(screen.getByRole('button', { name: 'Calculus' })).toBeVisible();
    expect(first).toHaveAttribute('aria-disabled', 'true');
  });
});
