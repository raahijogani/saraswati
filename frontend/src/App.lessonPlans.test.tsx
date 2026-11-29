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

const planId = 'b1111111-2222-3333-4444-555555555555';
const targetConceptId = 'c1111111-2222-3333-4444-555555555555';
const lessonPlanFixture = {
  items: [
    {
      id: planId,
      title: 'Introduction to Calculus',
      target_concept_id: targetConceptId,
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

describe('App lesson plans catalog', () => {
  it('loads catalog only on explicit open, selects plan locally, retains focus on close, and preserves selection on reopen', async () => {
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${remoteOrigin}/health`:
          return Response.json({ status: 'ok' });
        case `${remoteOrigin}/api/v1/auth/login`:
          return Response.json(session);
        case `${remoteOrigin}/api/v1/lesson-plans?limit=50`:
          return Response.json(lessonPlanFixture);
        case `${remoteOrigin}/api/v1/artifacts?limit=24&lesson_plan_id=${planId}`:
          return Response.json({ items: [], next_cursor: null });
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    const { container } = render(<App />);

    // 1. Zero requests before account check
    expect(fetcher).not.toHaveBeenCalled();

    // Signed-out shell DOM labels and placeholder content
    expect(
      screen.getByText('No lesson plans yet. Request a topic below to begin.'),
    ).toBeInTheDocument();
    expect(screen.getByText('Empty placeholder')).toBeInTheDocument();
    const placeholder = container.querySelector('[data-focus-target="lesson-plans-placeholder"]');
    expect(placeholder).toBeInTheDocument();
    expect(placeholder?.tagName.toLowerCase()).toBe('div');
    expect(placeholder).toHaveAttribute('data-focus-target-order', '1');
    expect(screen.queryByRole('button', { name: /lesson plans/i })).not.toBeInTheDocument();
    expect(screen.getByText('Startup: No lesson plan selected')).toBeInTheDocument();

    // Signed-out focus panels exist in order
    expect(container.querySelector('[data-focus-panel="lesson-plans"]')).toHaveAttribute(
      'data-focus-panel-order',
      '1',
    );
    expect(container.querySelector('[data-focus-panel="knowledge-graph"]')).toHaveAttribute(
      'data-focus-panel-order',
      '2',
    );
    expect(container.querySelector('[data-focus-panel="learning-inputs"]')).toHaveAttribute(
      'data-focus-panel-order',
      '3',
    );

    // 2. Explicit connection check, adoption, and login
    await adoptAndSignIn(remoteOrigin);

    // Only /health and /login were requested; NO lesson plan calls issued
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('button', { name: 'Introduction to Calculus' })).not.toBeInTheDocument();

    // Authenticated left pane: shows native button "Open lesson plans" with lesson-plans-placeholder focus id
    const toggleButton = screen.getByRole('button', { name: 'Open lesson plans' });
    expect(toggleButton).toHaveAttribute('aria-expanded', 'false');
    expect(toggleButton).toHaveAttribute('data-focus-target', 'lesson-plans-placeholder');
    expect(toggleButton).toHaveAttribute('data-focus-target-order', '1');
    // Ensure placeholder div is gone; exactly one lesson-plans-placeholder target exists
    expect(container.querySelectorAll('[data-focus-target="lesson-plans-placeholder"]')).toHaveLength(1);
    expect(screen.getByText('Startup: No lesson plan selected')).toBeInTheDocument();

    // 3. Explicitly open lesson plans catalog
    await click('Open lesson plans');

    // Exactly one GET request to /api/v1/lesson-plans?limit=50 with Bearer authorization
    expect(fetcher).toHaveBeenCalledTimes(3);
    const [catalogUrl, catalogInit] = fetcher.mock.calls[2];
    expect(catalogUrl).toBe(`${remoteOrigin}/api/v1/lesson-plans?limit=50`);
    expect(catalogInit?.method).toBe('GET');
    expect(new Headers(catalogInit?.headers).get('Authorization')).toBe(
      `Bearer ${session.access_token}`,
    );

    // Button label updated to "Close lesson plans" with aria-expanded="true"
    expect(toggleButton).toHaveTextContent('Close lesson plans');
    expect(toggleButton).toHaveAttribute('aria-expanded', 'true');

    // Left pane allows scroll when open
    const leftPane = container.querySelector('[data-focus-panel="lesson-plans"]');
    expect(leftPane?.className).toContain('overflow-y-auto');

    // Item rendered as native button
    const itemButton = screen.getByRole('button', { name: 'Introduction to Calculus' });
    expect(itemButton).toBeInTheDocument();
    expect(itemButton.tagName.toLowerCase()).toBe('button');

    // No implicit selection yet
    expect(screen.queryByText('Selected')).not.toBeInTheDocument();
    expect(itemButton).not.toHaveAttribute('aria-current');
    expect(screen.getByText('Startup: No lesson plan selected')).toBeInTheDocument();

    // 4. Select catalog item locally
    await act(async () => {
      fireEvent.click(itemButton);
    });

    // Selection loads generation-scoped artifact metadata
    expect(fetcher).toHaveBeenCalledTimes(4);

    // Selection composes the teaching workspace and current-position/graph panels,
    // but neither opens the graph nor introduces an implicit graph read.
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Teaching and assessment workspace' })).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Current position and lesson-plan graph' })).toBeVisible();
    expect(screen.getByText('Current lesson position is unavailable; no active teaching position is reported.')).toBeVisible();
    const teachingPanel = container.querySelector('[data-focus-panel="teaching"]');
    const graphPanel = container.querySelector('[data-focus-panel="lesson-plan-graph"]');
    expect(teachingPanel).toHaveAttribute('data-focus-panel-order', '2');
    expect(graphPanel).toHaveAttribute('data-focus-panel-order', '3');
    expect(container.querySelector('[data-focus-panel="learning-inputs"]')).toHaveAttribute(
      'data-focus-panel-order',
      '4',
    );
    expect(teachingPanel?.className).toContain('focus:ring-accent');
    expect(graphPanel?.className).toContain('focus:ring-accent');
    expect(screen.getByRole('button', { name: 'Open lesson-plan graph' })).toHaveAttribute(
      'data-focus-target',
      'lesson-plan-graph-toggle',
    );
    expect(screen.getByRole('button', { name: 'Open lesson-plan graph' })).toHaveAttribute(
      'data-focus-target-order',
      '1',
    );
    expect(screen.getByRole('button', { name: 'Open lesson-plan graph' }).className).toContain(
      'focus-visible:ring-accent',
    );
    expect(screen.getByText('The plan graph has not been loaded. Open it to request the accepted plan graph.')).toBeVisible();

    // Selected marker displayed on accepted panel item
    expect(screen.getByText('Selected')).toBeInTheDocument();
    expect(itemButton).toHaveAttribute('aria-current', 'true');

    // Header reflects selection with truthful short status
    expect(screen.getByText('Lesson plan selected')).toBeInTheDocument();
    expect(screen.queryByText('Startup: No lesson plan selected')).not.toBeInTheDocument();

    // 5. Closing unmounts catalog, retains button focus, and preserves selection state
    itemButton.focus();
    expect(itemButton).toHaveFocus();

    await click('Close lesson plans');
    expect(screen.queryByRole('button', { name: 'Introduction to Calculus' })).not.toBeInTheDocument();
    expect(screen.queryByText('Selected')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Open lesson plans' })).toBe(toggleButton);
    expect(toggleButton).toHaveAttribute('aria-expanded', 'false');
    expect(document.activeElement).toBe(toggleButton);
    expect(screen.getByText('Lesson plan selected')).toBeInTheDocument();

    // 6. Explicit reopen within same handle preserves selection marker
    await click('Open lesson plans');
    expect(fetcher).toHaveBeenCalledTimes(5);
    expect(fetcher.mock.calls[4][0]).toBe(`${remoteOrigin}/api/v1/lesson-plans?limit=50`);
    const reopenedItem = screen.getByRole('button', { name: 'Introduction to Calculus' });
    expect(reopenedItem).toBeInTheDocument();
    expect(reopenedItem).toHaveAttribute('aria-current', 'true');
    expect(screen.getByText('Selected')).toBeInTheDocument();
    expect(screen.getByText('Lesson plan selected')).toBeInTheDocument();
  });

  it('aborts pending catalog request on close and settles stale response without displaying or reopening', async () => {
    const deferredCatalog = deferredResponse();
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${localOrigin}/health`:
          return Response.json({ status: 'ok' });
        case `${localOrigin}/api/v1/auth/login`:
          return Response.json(session);
        case `${localOrigin}/api/v1/lesson-plans?limit=50`:
          return deferredCatalog.promise;
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(localOrigin);

    // Open lesson plans; request is captured and pending
    await click('Open lesson plans');
    expect(fetcher).toHaveBeenCalledTimes(3);
    const [, catalogInit] = fetcher.mock.calls[2];
    const signal = catalogInit?.signal as AbortSignal;
    expect(signal).toBeDefined();
    expect(signal.aborted).toBe(false);

    // Close while request is still pending
    await click('Close lesson plans');
    expect(signal.aborted).toBe(true);

    // Settle actual stale response (ignoring abort)
    await act(async () => {
      deferredCatalog.resolve(Response.json(lessonPlanFixture));
    });

    // Catalog remains unmounted, item not rendered, button remains closed
    expect(screen.queryByRole('button', { name: 'Introduction to Calculus' })).not.toBeInTheDocument();
    const openBtn = screen.getByRole('button', { name: 'Open lesson plans' });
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
        case `${localOrigin}/api/v1/lesson-plans?limit=50`:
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

    await click('Open lesson plans');
    const [, catalogInit] = fetcher.mock.calls[2];
    const signal = catalogInit?.signal as AbortSignal;
    expect(signal.aborted).toBe(false);

    // Sign out while catalog request is pending
    openSettings();
    await click('Sign out');
    expect(signal.aborted).toBe(true);

    // Settle actual stale response
    await act(async () => {
      deferredCatalog.resolve(Response.json(lessonPlanFixture));
    });

    // Signed-out placeholder is restored; no catalog or stale item displayed
    expect(screen.getByText('No lesson plans yet. Request a topic below to begin.')).toBeInTheDocument();
    expect(screen.getByText('Empty placeholder')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /lesson plans/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Introduction to Calculus' })).not.toBeInTheDocument();
    expect(screen.getByText('Startup: No lesson plan selected')).toBeInTheDocument();
  });

  it('isolates live artifact references to the selected plan generation', async () => {
    const planOne = planId;
    const planTwo = 'd1111111-2222-3333-4444-555555555555';
    const artifactPage = (kind: string) => Response.json({
      items: [{
        artifact_id: 'e1111111-2222-3333-4444-555555555555',
        byte_size: 12,
        concept_id: null,
        created_at: '2026-11-29T00:00:00Z',
        id: 'f1111111-2222-3333-4444-555555555555',
        kind,
        lesson_plan_id: planTwo,
        media_type: kind === 'document' ? 'text/plain' : 'application/json',
        session_id: null,
        source_type: 'generated',
        updated_at: '2026-11-29T00:00:00Z',
        version: 1,
      }],
      next_cursor: null,
    });
    const deferredOld = deferredResponse();
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${localOrigin}/health`:
          return Response.json({ status: 'ok' });
        case `${localOrigin}/api/v1/auth/login`:
          return Response.json(session);
        case `${localOrigin}/api/v1/lesson-plans?limit=50`:
          return Response.json({
            items: [
              lessonPlanFixture.items[0],
              { id: planTwo, title: 'Linear transformations', target_concept_id: targetConceptId },
            ],
            next_cursor: null,
          });
        case `${localOrigin}/api/v1/artifacts?limit=24&lesson_plan_id=${planOne}`:
          return deferredOld.promise;
        case `${localOrigin}/api/v1/artifacts?limit=24&lesson_plan_id=${planTwo}`:
          return artifactPage('diagram');
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(localOrigin);
    await click('Open lesson plans');
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Introduction to Calculus' }));
    });

    const oldRequest = fetcher.mock.calls.find(([url]) =>
      String(url).includes(`/api/v1/artifacts?limit=24&lesson_plan_id=${planOne}`),
    );
    expect(oldRequest).toBeDefined();
    expect((oldRequest?.[1]?.signal as AbortSignal).aborted).toBe(false);

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Linear transformations' }));
    });
    expect((oldRequest?.[1]?.signal as AbortSignal).aborted).toBe(true);
    expect(await screen.findByRole('button', { name: /Diagram reference/i })).toBeInTheDocument();

    await act(async () => {
      deferredOld.resolve(artifactPage('video'));
    });
    expect(screen.getByRole('button', { name: /Diagram reference/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Video reference/i })).not.toBeInTheDocument();
  });

  it('demonstrates subsequent same-origin sign-in/new handle starts closed, preserves signed-out placeholder, and has no previous selection before explicit open', async () => {
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${localOrigin}/health`:
          return Response.json({ status: 'ok' });
        case `${localOrigin}/api/v1/auth/login`:
          return Response.json(session);
        case `${localOrigin}/api/v1/lesson-plans?limit=50`:
          return Response.json(lessonPlanFixture);
        case `${localOrigin}/api/v1/auth/logout`:
          return new Response(null, { status: 204 });
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(localOrigin);

    // 1. Open lesson plans in first session and select plan
    await click('Open lesson plans');
    const firstItem = screen.getByRole('button', { name: 'Introduction to Calculus' });
    await act(async () => {
      fireEvent.click(firstItem);
    });
    expect(screen.getByText('Selected')).toBeInTheDocument();
    expect(screen.getByText('Lesson plan selected')).toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledTimes(4); // health, login, lesson-plans, artifact metadata

    // 2. Sign out
    openSettings();
    await click('Sign out');
    closeSettings();

    // Signed-out placeholder remains unchanged and selection is reset in header
    expect(screen.getByText('Startup: No lesson plan selected')).toBeInTheDocument();
    expect(screen.getByText('No lesson plans yet. Request a topic below to begin.')).toBeInTheDocument();
    expect(screen.getByText('Empty placeholder')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /lesson plans/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Introduction to Calculus' })).not.toBeInTheDocument();

    // 3. Subsequent sign-in on the SAME origin (new SignedInBackend handle)
    openSettings();
    change('Username', credentials.username);
    change('Password', credentials.password);
    await click('Sign in');
    closeSettings();

    // Shows CLOSED state immediately; did NOT issue lesson plan reads
    const newHandleButton = screen.getByRole('button', { name: 'Open lesson plans' });
    expect(newHandleButton).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('button', { name: 'Introduction to Calculus' })).not.toBeInTheDocument();
    // Fetch calls include artifact metadata after selection: health(1), login1(2),
    // plans1(3), artifacts(4), logout(5), login2(6). No second plans call!
    expect(fetcher).toHaveBeenCalledTimes(6);
    // Header has NO previous selection before explicit open
    expect(screen.getByText('Startup: No lesson plan selected')).toBeInTheDocument();
    expect(screen.queryByText('Lesson plan selected')).not.toBeInTheDocument();

    // 4. Explicit reopen issues catalog read, mounts panel, and has no previous selection
    await click('Open lesson plans');
    expect(fetcher).toHaveBeenCalledTimes(7);
    expect(fetcher.mock.calls[6][0]).toBe(`${localOrigin}/api/v1/lesson-plans?limit=50`);
    const newSessionItem = screen.getByRole('button', { name: 'Introduction to Calculus' });
    expect(newSessionItem).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Close lesson plans' })).toBeInTheDocument();

    // Proves selection was reset on new handle: no Selected badge, no aria-current, header is still default
    expect(screen.queryByText('Selected')).not.toBeInTheDocument();
    expect(newSessionItem).not.toHaveAttribute('aria-current');
    expect(screen.getByText('Startup: No lesson plan selected')).toBeInTheDocument();
  });

  it('submits an explicit planning request through the selected origin and reports the job status', async () => {
    const fetcher = vi.fn<typeof fetch>(async (url, init) => {
      if (url === `${remoteOrigin}/health`) return Response.json({ status: 'ok' });
      if (url === `${remoteOrigin}/api/v1/auth/login`) return Response.json(session);
      if (url === `${remoteOrigin}/api/v1/lesson-plans?limit=50`) {
        return Response.json({ items: [], next_cursor: null });
      }
      if (url === `${remoteOrigin}/api/v1/planning-jobs` && init?.method === 'POST') {
        return Response.json({ status: 'queued' }, { status: 201 });
      }
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(remoteOrigin);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(fetcher.mock.calls.some(([url]) => String(url).includes('/planning-jobs'))).toBe(false);

    await click('Open lesson plans');
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(fetcher.mock.calls[2][0]).toBe(`${remoteOrigin}/api/v1/lesson-plans?limit=50`);

    change('Request a lesson plan topic', '  Differential equations  ');
    await click('Start planning');
    expect(fetcher).toHaveBeenCalledTimes(4);
    const [createUrl, createInit] = fetcher.mock.calls[3];
    expect(createUrl).toBe(`${remoteOrigin}/api/v1/planning-jobs`);
    expect(createInit?.method).toBe('POST');
    expect(JSON.parse(String(createInit?.body))).toEqual({ topic: 'Differential equations' });
    expect(new Headers(createInit?.headers).get('authorization')).toBe(
      `Bearer ${session.access_token}`,
    );
    expect(screen.getByText('Planning job status: queued.')).toBeVisible();
    expect(screen.queryByRole('button', { name: /lesson plan graph/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Differential equations' })).not.toBeInTheDocument();
  });

  it('aborts an in-flight planning request on sign-out and discards a late response', async () => {
    const deferredCreation = deferredResponse();
    const fetcher = vi.fn<typeof fetch>(async (url, init) => {
      if (url === `${localOrigin}/health`) return Response.json({ status: 'ok' });
      if (url === `${localOrigin}/api/v1/auth/login`) return Response.json(session);
      if (url === `${localOrigin}/api/v1/lesson-plans?limit=50`) {
        return Response.json({ items: [], next_cursor: null });
      }
      if (url === `${localOrigin}/api/v1/planning-jobs` && init?.method === 'POST') {
        return deferredCreation.promise;
      }
      if (url === `${localOrigin}/api/v1/auth/logout`) return new Response(null, { status: 204 });
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(localOrigin);
    await click('Open lesson plans');
    change('Request a lesson plan topic', 'Number theory');
    await click('Start planning');
    const createCall = fetcher.mock.calls.find(([url]) => url === `${localOrigin}/api/v1/planning-jobs`);
    expect(createCall).toBeDefined();
    const signal = createCall?.[1]?.signal as AbortSignal;
    expect(signal.aborted).toBe(false);

    openSettings();
    await click('Sign out');
    expect(signal.aborted).toBe(true);
    await act(async () => {
      deferredCreation.resolve(Response.json({ status: 'completed' }, { status: 201 }));
    });
    expect(screen.queryByText('Planning job status: completed.')).not.toBeInTheDocument();
    expect(screen.getByText('No lesson plans yet. Request a topic below to begin.')).toBeInTheDocument();
  });
});
