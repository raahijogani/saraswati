import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import type { AuthSession } from './api/auth';

const localOrigin = 'http://127.0.0.1:8000';
const remoteOrigin = 'https://learning.example.test';
const credentials = { username: 'test-learner', password: 'test-password' };
const session: AuthSession = {
  access_token: 'fake-access-token-012345678901234567890123456789012345',
  expires_at: '2099-01-01T00:00:00Z',
  token_type: 'bearer',
  user: { user_id: '11111111-2222-3333-4444-555555555555', username: credentials.username },
};

const conceptId = 'a1111111-2222-3333-4444-555555555555';
const conceptFixture = {
  items: [
    {
      id: conceptId,
      title: 'Linear Algebra',
    },
  ],
  next_cursor: null,
};

const summary = () => screen.getByText('Backend settings', { selector: 'summary' });
const button = (name: string) => screen.getByRole('button', { name });
const click = async (name: string) => {
  await act(async () => {
    fireEvent.click(button(name));
  });
};
const change = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

function openSettings() {
  const details = summary().closest('details');
  if (!details?.hasAttribute('open')) {
    fireEvent.click(summary());
  }
}

function closeSettings() {
  const details = summary().closest('details');
  if (details?.hasAttribute('open')) {
    fireEvent.click(summary());
  }
}

function deferredResponse() {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

async function adoptAndSignIn(origin: string) {
  openSettings();
  change('Backend origin', origin);
  await click('Check connection');
  await click('Use this backend');
  change('Username', credentials.username);
  change('Password', credentials.password);
  await click('Sign in');
  closeSettings();
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('App concept graph', () => {
  it('loads the authenticated catalog only on open and does not choose a root', async () => {
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${remoteOrigin}/health`:
          return Response.json({ status: 'ok' });
        case `${remoteOrigin}/api/v1/auth/login`:
          return Response.json(session);
        case `${remoteOrigin}/api/v1/graph/concepts?limit=50`:
          return Response.json(conceptFixture);
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    const { container } = render(<App />);

    // 1. Zero requests before account check
    expect(fetcher).not.toHaveBeenCalled();

    // Signed-out shell DOM labels and placeholder
    expect(
      screen.getByText(
        'Knowledge graph overview is empty. Select or create a lesson plan to visualize concepts and learner mastery.',
      ),
    ).toBeInTheDocument();
    const placeholder = container.querySelector('[data-focus-target="knowledge-graph-canvas"]');
    expect(placeholder).toBeInTheDocument();
    expect(placeholder).toHaveTextContent('[ Graph canvas placeholder ]');
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();

    // 2. Explicit connection check, adoption, and login
    await adoptAndSignIn(remoteOrigin);

    // Only /health and /login were requested; NO graph calls issued
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('region', { name: 'Concept catalog' })).not.toBeInTheDocument();

    // Authenticated center pane: shows native button "Open concept graph" with knowledge-graph-canvas focus id
    const toggleButton = screen.getByRole('button', { name: 'Open concept graph' });
    expect(toggleButton).toHaveAttribute('aria-expanded', 'false');
    expect(toggleButton).toHaveAttribute('data-focus-target', 'knowledge-graph-canvas');
    expect(toggleButton).toHaveAttribute('data-focus-target-order', '1');
    // Ensure placeholder is gone; exactly one knowledge-graph-canvas target exists
    expect(container.querySelectorAll('[data-focus-target="knowledge-graph-canvas"]')).toHaveLength(1);

    // 3. Explicitly open concept graph
    await click('Open concept graph');

    // Exactly one GET request to /api/v1/graph/concepts?limit=50 with Bearer authorization
    expect(fetcher).toHaveBeenCalledTimes(3);
    const [graphUrl, graphInit] = fetcher.mock.calls[2];
    expect(graphUrl).toBe(`${remoteOrigin}/api/v1/graph/concepts?limit=50`);
    expect(graphInit?.method).toBe('GET');
    expect(new Headers(graphInit?.headers).get('Authorization')).toBe(
      `Bearer ${session.access_token}`,
    );

    // Button label updated to "Close concept graph" with aria-expanded="true"
    expect(toggleButton).toHaveTextContent('Close concept graph');
    expect(toggleButton).toHaveAttribute('aria-expanded', 'true');

    // Literal catalog item rendered as native button
    const catalogItem = screen.getByRole('button', { name: 'Linear Algebra' });
    expect(catalogItem).toBeInTheDocument();
    expect(catalogItem.tagName.toLowerCase()).toBe('button');

    // No implicit root or deeper neighborhood reads until user chooses a concept
    expect(
      screen.getByText('Choose a starting concept to explore its neighborhood.'),
    ).toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledTimes(3);

    // 4. Closing unmounts workspace, retains button focus, and toggles back
    toggleButton.focus();
    expect(document.activeElement).toBe(toggleButton);

    await click('Close concept graph');
    expect(screen.queryByRole('button', { name: 'Linear Algebra' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Open concept graph' })).toBe(toggleButton);
    expect(toggleButton).toHaveAttribute('aria-expanded', 'false');
    expect(document.activeElement).toBe(toggleButton);
  });

  it('aborts pending catalog request on close and settles stale response without displaying or reopening', async () => {
    const deferredCatalog = deferredResponse();
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${localOrigin}/health`:
          return Response.json({ status: 'ok' });
        case `${localOrigin}/api/v1/auth/login`:
          return Response.json(session);
        case `${localOrigin}/api/v1/graph/concepts?limit=50`:
          return deferredCatalog.promise;
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(localOrigin);

    // Open concept graph; request is captured and pending
    await click('Open concept graph');
    expect(fetcher).toHaveBeenCalledTimes(3);
    const [, graphInit] = fetcher.mock.calls[2];
    const signal = graphInit?.signal as AbortSignal;
    expect(signal).toBeDefined();
    expect(signal.aborted).toBe(false);

    // Close while request is still pending
    await click('Close concept graph');
    expect(signal.aborted).toBe(true);

    // Settle actual stale response (ignoring abort)
    await act(async () => {
      deferredCatalog.resolve(Response.json(conceptFixture));
    });

    // Workspace remains unmounted, catalog item not rendered, button remains closed
    expect(screen.queryByRole('button', { name: 'Linear Algebra' })).not.toBeInTheDocument();
    const openBtn = screen.getByRole('button', { name: 'Open concept graph' });
    expect(openBtn).toHaveAttribute('aria-expanded', 'false');
  });

  it('aborts pending catalog request on sign-out and settles stale response without displaying', async () => {
    const deferredCatalog = deferredResponse();
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${localOrigin}/health`:
          return Response.json({ status: 'ok' });
        case `${localOrigin}/api/v1/auth/login`:
          return Response.json(session);
        case `${localOrigin}/api/v1/graph/concepts?limit=50`:
          return deferredCatalog.promise;
        case `${localOrigin}/api/v1/auth/logout`:
          return new Response(null, { status: 204 });
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(localOrigin);

    await click('Open concept graph');
    const [, graphInit] = fetcher.mock.calls[2];
    const signal = graphInit?.signal as AbortSignal;
    expect(signal.aborted).toBe(false);

    // Sign out while catalog request is pending
    openSettings();
    await click('Sign out');
    expect(signal.aborted).toBe(true);

    // Settle actual stale response
    await act(async () => {
      deferredCatalog.resolve(Response.json(conceptFixture));
    });

    // Signed-out placeholder is restored; no workspace or stale concept displayed
    expect(screen.getByText('[ Graph canvas placeholder ]')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Linear Algebra' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();
  });

  it('demonstrates subsequent same-origin sign-in/new handle starts closed, preserves signed-out placeholder, and requires explicit reopen', async () => {
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${localOrigin}/health`:
          return Response.json({ status: 'ok' });
        case `${localOrigin}/api/v1/auth/login`:
          return Response.json(session);
        case `${localOrigin}/api/v1/graph/concepts?limit=50`:
          return Response.json(conceptFixture);
        case `${localOrigin}/api/v1/auth/logout`:
          return new Response(null, { status: 204 });
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(localOrigin);

    // 1. Open concept graph in first session
    await click('Open concept graph');
    expect(screen.getByRole('button', { name: 'Linear Algebra' })).toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledTimes(3); // health, login, concepts

    // 2. Sign out
    openSettings();
    await click('Sign out');
    closeSettings();

    // Signed-out placeholder remains unchanged
    expect(
      screen.getByText(
        'Knowledge graph overview is empty. Select or create a lesson plan to visualize concepts and learner mastery.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByText('[ Graph canvas placeholder ]')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Linear Algebra' })).not.toBeInTheDocument();

    // 3. Subsequent sign-in on the SAME origin (new SignedInBackend handle)
    openSettings();
    change('Username', credentials.username);
    change('Password', credentials.password);
    await click('Sign in');
    closeSettings();

    // Shows CLOSED state immediately; did NOT issue graph reads
    const newHandleButton = screen.getByRole('button', { name: 'Open concept graph' });
    expect(newHandleButton).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('button', { name: 'Linear Algebra' })).not.toBeInTheDocument();
    // Fetch calls should be 5: health(1), login1(2), concepts1(3), logout(4), login2(5). No second concepts call!
    expect(fetcher).toHaveBeenCalledTimes(5);

    // 4. Explicit reopen issues graph read and mounts workspace
    await click('Open concept graph');
    expect(fetcher).toHaveBeenCalledTimes(6);
    expect(fetcher.mock.calls[5][0]).toBe(`${localOrigin}/api/v1/graph/concepts?limit=50`);
    expect(screen.getByRole('button', { name: 'Linear Algebra' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Close concept graph' })).toBeInTheDocument();
  });
});
