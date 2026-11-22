import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { isTauri, invoke } from '@tauri-apps/api/core';
import App from './App';
import type { AuthSession } from './api/auth';
import { createBackendTransport } from './api/backendTransport';
import { probeBackendConnection } from './api/connection';
import type { NativeBackendInvokeArgs } from './api/nativeTransport';

vi.mock('@tauri-apps/api/core', () => ({
  isTauri: vi.fn(),
  invoke: vi.fn(),
}));

const candidateOrigin = 'https://native.learning.example.test';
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
const notice = () => screen.getByRole('status', { name: 'Account activity' });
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

describe('Native backend renderer integration', () => {
  let fetchMock: ReturnType<typeof vi.fn>;
  const isTauriMock = vi.mocked(isTauri);
  const invokeMock = vi.mocked(invoke);

  beforeEach(() => {
    fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    isTauriMock.mockReturnValue(true);
    invokeMock.mockReset();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('executes full native lifecycle: check connection, adopt, sign in, open concept graph, and sign out with zero fetch', async () => {
    // 1. Two distinct origins: fake origin and page origin
    expect(candidateOrigin).not.toBe(window.location.origin);

    // Wire native server reply envelopes and typed data
    invokeMock.mockImplementation(async (cmd, args) => {
      if (cmd !== 'backend_request') {
        throw new Error(`Unexpected command: ${cmd}`);
      }
      const invokeArgs = args as unknown as NativeBackendInvokeArgs;
      if (invokeArgs.origin !== candidateOrigin) {
        throw new Error(`Unexpected origin: ${invokeArgs.origin}`);
      }

      switch (invokeArgs.operation.kind) {
        case 'health':
          return { kind: 'json', value: { status: 'ok' } };
        case 'login':
          return { kind: 'json', value: session };
        case 'concept_catalog':
          return { kind: 'json', value: conceptFixture };
        case 'logout':
          return { kind: 'no_content' };
        default:
          throw new Error(`Unexpected operation: ${(invokeArgs.operation as { kind: string }).kind}`);
      }
    });

    render(<App />);

    // Zero invoke and zero fetch at render
    expect(invokeMock).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByText('[ Graph canvas placeholder ]')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();

    // 2. Explicit Check connection
    openSettings();
    change('Backend origin', candidateOrigin);
    await click('Check connection');

    expect(invokeMock).toHaveBeenCalledTimes(1);
    expect(invokeMock).toHaveBeenNthCalledWith(1, 'backend_request', {
      origin: candidateOrigin,
      operation: { kind: 'health' },
      auth: { kind: 'none' },
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByText('Backend responded.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Use this backend' })).toBeInTheDocument();

    // 3. Use this backend (does not issue request)
    await click('Use this backend');
    expect(invokeMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByText(candidateOrigin, { selector: 'dd' })).toBeInTheDocument();
    expect(screen.getByLabelText('Password')).toBeInTheDocument();

    // 4. Fill fake credentials, Sign in
    change('Username', credentials.username);
    change('Password', credentials.password);
    await click('Sign in');

    expect(invokeMock).toHaveBeenCalledTimes(2);
    expect(invokeMock).toHaveBeenNthCalledWith(2, 'backend_request', {
      origin: candidateOrigin,
      operation: { kind: 'login' },
      auth: {
        kind: 'login',
        username: credentials.username,
        password: credentials.password,
      },
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByText(credentials.username, { selector: 'dd' })).toBeInTheDocument();

    closeSettings();

    // 5. Explicit Open concept graph
    const openGraphButton = screen.getByRole('button', { name: 'Open concept graph' });
    expect(openGraphButton).toHaveAttribute('aria-expanded', 'false');
    await click('Open concept graph');

    expect(invokeMock).toHaveBeenCalledTimes(3);
    expect(invokeMock).toHaveBeenNthCalledWith(3, 'backend_request', {
      origin: candidateOrigin,
      operation: { kind: 'concept_catalog', limit: 50 },
      auth: {
        kind: 'bearer',
        token: session.access_token,
      },
    });
    expect(fetchMock).not.toHaveBeenCalled();

    // Verify graph projection success
    expect(openGraphButton).toHaveAttribute('aria-expanded', 'true');
    expect(openGraphButton).toHaveTextContent('Close concept graph');
    expect(screen.getByRole('button', { name: 'Linear Algebra' })).toBeInTheDocument();
    expect(screen.getByText('Choose a starting concept to explore its neighborhood.')).toBeInTheDocument();

    // 6. Sign out
    openSettings();
    await click('Sign out');

    expect(invokeMock).toHaveBeenCalledTimes(4);
    expect(invokeMock).toHaveBeenNthCalledWith(4, 'backend_request', {
      origin: candidateOrigin,
      operation: { kind: 'logout' },
      auth: {
        kind: 'bearer',
        token: session.access_token,
      },
    });
    expect(fetchMock).not.toHaveBeenCalled();

    // Verify sign-out outcome
    expect(notice().textContent).toBe('Signed out.');
    expect(screen.queryByRole('button', { name: 'Linear Algebra' })).not.toBeInTheDocument();
    expect(screen.getByText('[ Graph canvas placeholder ]')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /concept graph/i })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByText('Signed in as')).not.toBeInTheDocument();

    // Total: zero fetch throughout
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('maps structured invoke failure on explicit health probe to truthful UI failure without retry or browser fetch', async () => {
    invokeMock.mockRejectedValue({
      code: 'unavailable',
      status: 503,
      retry_after_seconds: null,
    });

    render(<App />);
    expect(invokeMock).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();

    openSettings();
    change('Backend origin', candidateOrigin);
    await click('Check connection');

    expect(invokeMock).toHaveBeenCalledTimes(1);
    expect(invokeMock).toHaveBeenNthCalledWith(1, 'backend_request', {
      origin: candidateOrigin,
      operation: { kind: 'health' },
      auth: { kind: 'none' },
    });
    expect(fetchMock).not.toHaveBeenCalled();

    // Truthful UI failure: "Backend did not respond."
    expect(screen.getByText('Backend did not respond.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Use this backend' })).not.toBeInTheDocument();
  });

  it.each(['fetch', 'timeout'] as const)('rejects a browser-only %s override before network I/O', async (kind) => {
    const fetchOverride = vi.fn();
    const override = kind === 'fetch' ? { fetch: fetchOverride } : { timeoutMs: 5000 };

    await expect(Promise.resolve().then(() => createBackendTransport({
      baseUrl: candidateOrigin,
      ...override,
    }))).rejects.toMatchObject({ code: 'configuration', message: 'Configuration error' });
    await expect(probeBackendConnection(candidateOrigin, override)).resolves.toEqual({
      state: 'failed',
      code: 'configuration',
    });
    expect(invokeMock).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(fetchOverride).not.toHaveBeenCalled();
  });
});
