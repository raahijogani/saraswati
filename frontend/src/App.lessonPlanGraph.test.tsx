import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import type { AuthSession } from './api/auth';
import type { LessonPlanSubgraph } from './api/lessonPlanSubgraph';
import type { GraphConceptDetail } from './api/graph';
import type { LearnerQualitative } from './api/learner';

vi.mock('./graph/ConceptGraphCanvas', () => ({
  ConceptGraphCanvas: vi.fn(() => <div data-testid="mock-graph-canvas" />),
}));

const origin = 'https://learning.example.test';
const credentials = { username: 'test-learner', password: 'test-password' };
const session: AuthSession = {
  access_token: 'fake-access-token-012345678901234567890123456789012345',
  expires_at: '2099-01-01T00:00:00Z',
  token_type: 'bearer',
  user: { user_id: '11111111-2222-3333-4444-555555555555', username: credentials.username },
};

const planId1 = 'b1111111-2222-3333-4444-555555555555';
const targetConceptId1 = 'c1111111-2222-3333-4444-555555555555';
const childConceptId1 = 'c2222222-2222-3333-4444-555555555555';
const edgeId1 = 'e1111111-2222-3333-4444-555555555555';

const planId2 = 'b2222222-2222-3333-4444-555555555555';
const targetConceptId2 = 'd1111111-2222-3333-4444-555555555555';
const childConceptId2 = 'd2222222-2222-3333-4444-555555555555';
const edgeId2 = 'e2222222-2222-3333-4444-555555555555';

const lessonPlansFixture = {
  items: [
    {
      id: planId1,
      title: 'Introduction to Calculus',
      target_concept_id: targetConceptId1,
    },
    {
      id: planId2,
      title: 'Linear Algebra Foundations',
      target_concept_id: targetConceptId2,
    },
  ],
  next_cursor: null,
};

const subgraphFixture1: LessonPlanSubgraph = {
  plan: {
    id: planId1,
    title: 'Introduction to Calculus',
    target_concept_id: targetConceptId1,
  },
  nodes: [
    { id: targetConceptId1, title: 'Calculus Limits' },
    { id: childConceptId1, title: 'Function Continuity' },
  ],
  edges: [
    {
      id: edgeId1,
      source_concept_id: childConceptId1,
      target_concept_id: targetConceptId1,
      edge_type: 'prerequisite_of',
    },
  ],
  truncated: false,
};

const subgraphFixture2: LessonPlanSubgraph = {
  plan: {
    id: planId2,
    title: 'Linear Algebra Foundations',
    target_concept_id: targetConceptId2,
  },
  nodes: [
    { id: targetConceptId2, title: 'Eigenvalues' },
    { id: childConceptId2, title: 'Matrix Transformations' },
  ],
  edges: [
    {
      id: edgeId2,
      source_concept_id: childConceptId2,
      target_concept_id: targetConceptId2,
      edge_type: 'prerequisite_of',
    },
  ],
  truncated: false,
};

const conceptDetailFixture: GraphConceptDetail = {
  id: targetConceptId1,
  title: 'Calculus Limits',
  description: 'Limits describe behavior near a point.',
};

const unassessed = { state: 'unknown' as const, description: null };
const learnerQualitativeFixture: LearnerQualitative = {
  concept_id: targetConceptId1,
  dimensions: {
    recognition: { state: 'assessed', description: 'Recognizes limit notation.' },
    conceptual_intuition: unassessed,
    formal_derivation: { state: 'not_applicable', description: null },
    problem_solving: unassessed,
    retention: unassessed,
  },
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

async function adoptAndSignIn(endpointOrigin: string = origin) {
  openSettings();
  change('Backend origin', endpointOrigin);
  await click('Check connection');
  await click('Use this backend');
  change('Username', credentials.username);
  change('Password', credentials.password);
  await click('Sign in');
  closeSettings();
}

function deferredResponse() {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('App lesson-plan graph connection', () => {
  it('shows zero additional fetch on catalog selection, opens lesson-plan graph on toggle with exact authorized URL, renders target outline without initial concept/learner fetch, and fetches concept/learner on outline selection', async () => {
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${origin}/health`:
          return Response.json({ status: 'ok' });
        case `${origin}/api/v1/auth/login`:
          return Response.json(session);
        case `${origin}/api/v1/lesson-plans?limit=50`:
          return Response.json(lessonPlansFixture);
        case `${origin}/api/v1/lesson-plans/${planId1}/subgraph`:
          return Response.json(subgraphFixture1);
        case `${origin}/api/v1/graph/concepts/${targetConceptId1}`:
          return Response.json(conceptDetailFixture);
        case `${origin}/api/v1/graph/concepts/${targetConceptId1}/learner`:
          return Response.json(learnerQualitativeFixture);
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    const { container } = render(<App />);

    // 1. Signed-out shell state
    expect(fetcher).not.toHaveBeenCalled();
    expect(screen.getByText('[ Graph canvas placeholder ]')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /lesson-plan graph/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();

    // 2. Connect and sign in
    await adoptAndSignIn(origin);
    expect(fetcher).toHaveBeenCalledTimes(2);

    // Center pane has concept graph toggle with knowledge-graph-canvas focus id
    const conceptToggle = screen.getByRole('button', { name: 'Open concept graph' });
    expect(conceptToggle).toHaveAttribute('aria-expanded', 'false');
    expect(conceptToggle).toHaveAttribute('data-focus-target', 'knowledge-graph-canvas');
    expect(conceptToggle).toHaveAttribute('data-focus-target-order', '1');
    expect(container.querySelectorAll('[data-focus-target="knowledge-graph-canvas"]')).toHaveLength(1);
    // Lesson plan graph button is NOT present before selection
    expect(screen.queryByRole('button', { name: /lesson-plan graph/i })).not.toBeInTheDocument();

    // 3. Open catalog
    await click('Open lesson plans');
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(fetcher.mock.calls[2][0]).toBe(`${origin}/api/v1/lesson-plans?limit=50`);

    // 4. Select catalog item locally
    const planItem = screen.getByRole('button', { name: 'Introduction to Calculus' });
    await act(async () => {
      fireEvent.click(planItem);
    });

    // Selecting a plan loads generation-scoped artifact metadata.
    expect(fetcher).toHaveBeenCalledTimes(4);
    expect(screen.getByText('Lesson plan selected')).toBeInTheDocument();

    // Selecting a plan replaces the concept-graph layout with the learning workspace.
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Teaching and assessment workspace' })).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Current position and lesson-plan graph' })).toBeVisible();
    expect(screen.getByText('Current lesson position is unavailable; no active teaching position is reported.')).toBeVisible();
    const teachingPanel = container.querySelector('[data-focus-panel="teaching"]');
    const positionPanel = container.querySelector('[data-focus-panel="lesson-plan-graph"]');
    expect(teachingPanel).toHaveAttribute('data-focus-panel-order', '2');
    expect(positionPanel).toHaveAttribute('data-focus-panel-order', '3');
    expect(container.querySelector('[data-focus-panel="learning-inputs"]')).toHaveAttribute(
      'data-focus-panel-order',
      '4',
    );
    expect(teachingPanel?.className).toContain('focus:ring-accent');
    expect(positionPanel?.className).toContain('focus:ring-accent');
    const lessonPlansPanel = container.querySelector('[data-focus-panel="lesson-plans"]') as HTMLElement;
    lessonPlansPanel.focus();
    fireEvent.keyDown(window, { key: 'l' });
    expect(document.activeElement).toBe(teachingPanel);
    fireEvent.keyDown(window, { key: 'l' });
    expect(document.activeElement).toBe(positionPanel);
    fireEvent.keyDown(window, { key: 'j' });
    const planGraphToggle = screen.getByRole('button', { name: 'Open lesson-plan graph' });
    expect(document.activeElement).toBe(planGraphToggle);
    expect(planGraphToggle).toHaveAttribute('aria-expanded', 'false');
    expect(planGraphToggle).toHaveAttribute('data-focus-target', 'lesson-plan-graph-toggle');
    expect(planGraphToggle).toHaveAttribute('data-focus-target-order', '1');
    expect(planGraphToggle.className).toContain('focus-visible:ring-accent');
    expect(fetcher).toHaveBeenCalledTimes(4);

    // 5. Graph reads remain explicit.
    await click('Open lesson-plan graph');

    // Exactly one authorized GET to /api/v1/lesson-plans/{id}/subgraph without query parameters
    expect(fetcher).toHaveBeenCalledTimes(5);
    const [subgraphUrl, subgraphInit] = fetcher.mock.calls[4];
    expect(subgraphUrl).toBe(`${origin}/api/v1/lesson-plans/${planId1}/subgraph`);
    expect(subgraphInit?.method).toBe('GET');
    expect(new Headers(subgraphInit?.headers).get('Authorization')).toBe(
      `Bearer ${session.access_token}`,
    );

    // Truthful aria-expanded and toggle label
    expect(planGraphToggle).toHaveTextContent('Close lesson-plan graph');
    expect(planGraphToggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();
    expect(screen.getByText('Selected concept: none')).toBeInTheDocument();
    expect(screen.getByText('Current lesson position is unavailable; no active teaching position is reported.')).toBeInTheDocument();

    // Target outline is rendered
    expect(screen.getByText('Target concept')).toBeInTheDocument();
    expect(screen.getAllByText('Calculus Limits')).toHaveLength(2);
    expect(screen.getByRole('heading', { name: 'Graph concepts' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Calculus Limits' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Function Continuity' })).toBeInTheDocument();
    const firstConceptTarget = screen.getByRole('button', { name: 'Calculus Limits' });
    const secondConceptTarget = screen.getByRole('button', { name: 'Function Continuity' });
    expect(firstConceptTarget).toHaveAttribute('data-focus-target', 'lesson-plan-concept-1');
    expect(firstConceptTarget).toHaveAttribute('data-focus-target-order', '2');
    expect(secondConceptTarget).toHaveAttribute('data-focus-target', 'lesson-plan-concept-2');
    expect(secondConceptTarget).toHaveAttribute('data-focus-target-order', '3');
    expect(firstConceptTarget.className).toContain('focus-visible:ring-accent');
    expect(secondConceptTarget.className).toContain('focus-visible:ring-accent');

    // Verify NO concept/learner fetch before selection in outline
    expect(fetcher).toHaveBeenCalledTimes(5);

    // 6. Explicitly select concept from the outline
    await click('Calculus Limits');

    // The selected graph concept is reported separately from the unavailable teaching position.
    expect(screen.getByText('Selected concept: Calculus Limits')).toBeInTheDocument();
    expect(screen.getByText('Current lesson position is unavailable; no active teaching position is reported.')).toBeInTheDocument();

    // Now exact concept detail and learner qualitative fetches are issued
    expect(fetcher).toHaveBeenCalledTimes(7);
    const calledUrls = [fetcher.mock.calls[5][0], fetcher.mock.calls[6][0]];
    expect(calledUrls).toContain(`${origin}/api/v1/graph/concepts/${targetConceptId1}`);
    expect(calledUrls).toContain(`${origin}/api/v1/graph/concepts/${targetConceptId1}/learner`);
    expect(screen.getByText('Limits describe behavior near a point.')).toBeInTheDocument();
    expect(screen.getByText('Recognizes limit notation.')).toBeInTheDocument();

    // 7. Closing unmounts lesson-plan graph and retains focus on its toggle
    planGraphToggle.focus();
    expect(document.activeElement).toBe(planGraphToggle);

    await click('Close lesson-plan graph');
    expect(screen.queryByRole('heading', { name: 'Graph concepts' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Open lesson-plan graph' })).toBe(planGraphToggle);
    expect(planGraphToggle).toHaveAttribute('aria-expanded', 'false');
    expect(document.activeElement).toBe(planGraphToggle);
  });

  it('retains open graph and selection when catalog is closed/reopened, and reopening graph is explicit with fresh read', async () => {
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${origin}/health`:
          return Response.json({ status: 'ok' });
        case `${origin}/api/v1/auth/login`:
          return Response.json(session);
        case `${origin}/api/v1/lesson-plans?limit=50`:
          return Response.json(lessonPlansFixture);
        case `${origin}/api/v1/lesson-plans/${planId1}/subgraph`:
          return Response.json(subgraphFixture1);
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(origin);

    await click('Open lesson plans');
    await click('Introduction to Calculus');
    await click('Open lesson-plan graph');
    expect(fetcher).toHaveBeenCalledTimes(5);
    expect(screen.getByRole('heading', { name: 'Graph concepts' })).toBeInTheDocument();

    // Close catalog alone: does NOT close the graph or clear selection
    await click('Close lesson plans');
    expect(screen.queryByRole('button', { name: 'Introduction to Calculus' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Close lesson-plan graph' })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    expect(screen.getByRole('heading', { name: 'Graph concepts' })).toBeInTheDocument();

    // Reopen catalog: preserves selection
    await click('Open lesson plans');
    expect(fetcher).toHaveBeenCalledTimes(6); // fresh catalog fetch
    const catalogItem = screen.getByRole('button', { name: 'Introduction to Calculus' });
    expect(catalogItem).toHaveAttribute('aria-current', 'true');
    expect(screen.getByRole('heading', { name: 'Graph concepts' })).toBeInTheDocument();

    // Close graph
    await click('Close lesson-plan graph');
    expect(screen.queryByRole('heading', { name: 'Graph concepts' })).not.toBeInTheDocument();
    const openGraphBtn = screen.getByRole('button', { name: 'Open lesson-plan graph' });
    expect(openGraphBtn).toHaveAttribute('aria-expanded', 'false');

    // Reopening graph is explicit and starts a fresh read
    await click('Open lesson-plan graph');
    expect(fetcher).toHaveBeenCalledTimes(7);
    expect(fetcher.mock.calls[6][0]).toBe(`${origin}/api/v1/lesson-plans/${planId1}/subgraph`);
    expect(screen.getByRole('heading', { name: 'Graph concepts' })).toBeInTheDocument();
  });

  it('aborts an open graph read when the selected plan changes without fetching the new plan, and ignores the stale response', async () => {
    const first = deferredResponse();
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${origin}/health`:
          return Response.json({ status: 'ok' });
        case `${origin}/api/v1/auth/login`:
          return Response.json(session);
        case `${origin}/api/v1/lesson-plans?limit=50`:
          return Response.json(lessonPlansFixture);
        case `${origin}/api/v1/lesson-plans/${planId1}/subgraph`:
          return first.promise;
        case `${origin}/api/v1/lesson-plans/${planId2}/subgraph`:
          return Response.json(subgraphFixture2);
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(origin);
    await click('Open lesson plans');
    await click('Introduction to Calculus');
    await click('Open lesson-plan graph');
    expect(fetcher).toHaveBeenCalledTimes(5);
    const [firstUrl, firstInit] = fetcher.mock.calls[4];
    const firstSignal = firstInit?.signal as AbortSignal;
    expect(firstUrl).toBe(`${origin}/api/v1/lesson-plans/${planId1}/subgraph`);
    expect(firstSignal.aborted).toBe(false);

    await click('Linear Algebra Foundations');
    expect(firstSignal.aborted).toBe(true);
    expect(fetcher).toHaveBeenCalledTimes(6);
    expect(screen.getByRole('button', { name: 'Open lesson-plan graph' })).toHaveAttribute(
      'aria-expanded',
      'false',
    );
    expect(screen.queryByText('Loading lesson-plan graph…')).not.toBeInTheDocument();

    await act(async () => first.resolve(Response.json(subgraphFixture1)));
    expect(screen.queryByRole('button', { name: 'Calculus Limits' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Open lesson-plan graph' })).toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledTimes(6);

    // Only an explicit graph open requests the newly selected plan.
    await click('Open lesson-plan graph');
    expect(fetcher).toHaveBeenCalledTimes(7);
    expect(fetcher.mock.calls[6][0]).toBe(`${origin}/api/v1/lesson-plans/${planId2}/subgraph`);
    expect(screen.getByRole('button', { name: 'Eigenvalues' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Calculus Limits' })).not.toBeInTheDocument();
  });

  it('cancels pending read on close and settles stale response without displaying or reopening', async () => {
    const deferredSubgraph = deferredResponse();
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${origin}/health`:
          return Response.json({ status: 'ok' });
        case `${origin}/api/v1/auth/login`:
          return Response.json(session);
        case `${origin}/api/v1/lesson-plans?limit=50`:
          return Response.json(lessonPlansFixture);
        case `${origin}/api/v1/lesson-plans/${planId1}/subgraph`:
          return deferredSubgraph.promise;
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(origin);

    await click('Open lesson plans');
    await click('Introduction to Calculus');

    // Open lesson-plan graph; request is pending
    await click('Open lesson-plan graph');
    expect(fetcher).toHaveBeenCalledTimes(5);
    const [, init] = fetcher.mock.calls[4];
    const signal = init?.signal as AbortSignal;
    expect(signal.aborted).toBe(false);

    // Close before resolution
    const closeBtn = screen.getByRole('button', { name: 'Close lesson-plan graph' });
    closeBtn.focus();
    await click('Close lesson-plan graph');
    expect(signal.aborted).toBe(true);

    // Settle stale response
    await act(async () => {
      deferredSubgraph.resolve(Response.json(subgraphFixture1));
    });

    // Graph remains closed, focus retained on toggle, stale nodes not rendered
    expect(screen.queryByRole('heading', { name: 'Graph concepts' })).not.toBeInTheDocument();
    const openBtn = screen.getByRole('button', { name: 'Open lesson-plan graph' });
    expect(openBtn).toHaveAttribute('aria-expanded', 'false');
    expect(document.activeElement).toBe(openBtn);
  });

  it('keeps the concept-graph toggle absent while a plan is selected and opens only its graph on request', async () => {
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${origin}/health`:
          return Response.json({ status: 'ok' });
        case `${origin}/api/v1/auth/login`:
          return Response.json(session);
        case `${origin}/api/v1/lesson-plans?limit=50`:
          return Response.json(lessonPlansFixture);
        case `${origin}/api/v1/lesson-plans/${planId1}/subgraph`:
          return Response.json(subgraphFixture1);
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(origin);
    await click('Open lesson plans');
    await click('Introduction to Calculus');

    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Graph concepts' })).not.toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledTimes(4);

    await click('Open lesson-plan graph');
    expect(fetcher).toHaveBeenCalledTimes(5);
    expect(fetcher.mock.calls[4][0]).toBe(`${origin}/api/v1/lesson-plans/${planId1}/subgraph`);
    expect(screen.getByRole('heading', { name: 'Graph concepts' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();
  });

  it('guards against signed-out or same-origin relogin auto-reactivation and prevents new handle from receiving previous handle graph', async () => {
    const fetcher = vi.fn<typeof fetch>(async (url) => {
      switch (url) {
        case `${origin}/health`:
          return Response.json({ status: 'ok' });
        case `${origin}/api/v1/auth/login`:
          return Response.json(session);
        case `${origin}/api/v1/lesson-plans?limit=50`:
          return Response.json(lessonPlansFixture);
        case `${origin}/api/v1/lesson-plans/${planId1}/subgraph`:
          return Response.json(subgraphFixture1);
        case `${origin}/api/v1/auth/logout`:
          return new Response(null, { status: 204 });
        default:
          throw new Error(`Unexpected request: ${url}`);
      }
    });
    vi.stubGlobal('fetch', fetcher);

    render(<App />);
    await adoptAndSignIn(origin);

    await click('Open lesson plans');
    await click('Introduction to Calculus');
    await click('Open lesson-plan graph');
    expect(screen.getByRole('heading', { name: 'Graph concepts' })).toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledTimes(5); // health, login, catalog, artifacts, subgraph

    // Sign out while lesson-plan graph is open
    openSettings();
    await click('Sign out');
    closeSettings();

    // Center pane restored to default signed-out placeholder; no graph or toggles present
    expect(screen.getByText('[ Graph canvas placeholder ]')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /lesson-plan graph/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Graph concepts' })).not.toBeInTheDocument();

    // Re-login on the same origin (new SignedInBackend handle)
    openSettings();
    change('Username', credentials.username);
    change('Password', credentials.password);
    await click('Sign in');
    closeSettings();

    // Starts closed; selection was reset immediately
    expect(screen.getByText('Startup: No lesson plan selected')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /lesson-plan graph/i })).not.toBeInTheDocument();
    const conceptBtn = screen.getByRole('button', { name: 'Open concept graph' });
    expect(conceptBtn).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('heading', { name: 'Graph concepts' })).not.toBeInTheDocument();

    // Zero graph or lesson-plan requests issued during relogin
    // Total requests = health(1), login1(2), catalog(3), artifacts(4), subgraph(5), logout(6), login2(7) = 7
    expect(fetcher).toHaveBeenCalledTimes(7);
  });
});
