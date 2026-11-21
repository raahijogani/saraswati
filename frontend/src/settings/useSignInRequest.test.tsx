import { describe, it, expect, vi } from 'vitest';
import { render, renderHook, act, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { flushSync } from 'react-dom';
import { useSignInRequest } from './useSignInRequest';
import { SignInForm } from './SignInForm';
import type { AuthApi, AuthLoginInput, AuthSession } from '../api/auth';

function createDisposableSession(overrides?: Partial<AuthSession>): AuthSession {
  return {
    access_token: 'disposable-fake-token-12345678901234567890123456789012',
    token_type: 'bearer',
    expires_at: '2026-11-21T12:00:00Z',
    user: {
      user_id: '11111111-2222-3333-4444-555555555555',
      username: 'disposable-user',
    },
    ...overrides,
  };
}

describe('useSignInRequest', () => {
  it('returns unavailable when api is null and submit is a no-op', () => {
    const accept = vi.fn<(session: AuthSession) => void>();
    const { result, rerender } = renderHook(
      ({ api }) => useSignInRequest(api, accept),
      { initialProps: { api: null as Pick<AuthApi, 'login'> | null } },
    );

    expect(result.current.status).toBe('unavailable');
    act(() => {
      result.current.submit({ username: 'fake-user', password: 'fake-password' });
    });
    expect(result.current.status).toBe('unavailable');
    expect(accept).not.toHaveBeenCalled();

    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>().mockReturnValue(new Promise(() => {})),
    };
    rerender({ api });
    expect(result.current.status).toBe('idle');

    rerender({ api: null });
    expect(result.current.status).toBe('unavailable');
    act(() => {
      result.current.submit({ username: 'fake-user', password: 'fake-password' });
    });
    expect(api.login).not.toHaveBeenCalled();
  });

  it('preserves exact input identity, receiver binding, and passes owned abort signal', () => {
    let capturedThis: unknown = null;
    let capturedInput: AuthLoginInput | null = null;
    let capturedSignal: AbortSignal | undefined;

    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>(function (this: unknown, input, signal) {
        capturedThis = this;
        capturedInput = input;
        capturedSignal = signal;
        return new Promise<AuthSession>(() => {});
      }),
    };

    const accept = vi.fn<(session: AuthSession) => void>();
    const { result } = renderHook(() => useSignInRequest(api, accept));
    const exactInput: AuthLoginInput = { username: 'test-user', password: 'test-password' };

    act(() => {
      result.current.submit(exactInput);
    });

    expect(result.current.status).toBe('pending');
    expect(api.login).toHaveBeenCalledTimes(1);
    expect(capturedInput).toBe(exactInput);
    expect(capturedThis).toBe(api);
    expect(capturedSignal).toBeInstanceOf(AbortSignal);
    expect(capturedSignal?.aborted).toBe(false);
  });

  it('permits at most one submission per scope across same-tick and reentrant calls', async () => {
    let resolveLogin!: (session: AuthSession) => void;
    const loginPromise = new Promise<AuthSession>((resolve) => {
      resolveLogin = resolve;
    });
    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>().mockReturnValue(loginPromise),
    };

    let hookResult!: { current: ReturnType<typeof useSignInRequest> };
    const accept = vi.fn<(session: AuthSession) => void>(() => {
      hookResult.current.submit({ username: 'reentrant', password: 'reentrant' });
    });

    const { result } = renderHook(() => useSignInRequest(api, accept));
    hookResult = result;

    const input1 = { username: 'user1', password: 'pass1' };
    const input2 = { username: 'user2', password: 'pass2' };

    act(() => {
      result.current.submit(input1);
      result.current.submit(input2);
    });

    expect(api.login).toHaveBeenCalledTimes(1);
    expect(api.login).toHaveBeenCalledWith(input1, expect.any(AbortSignal));
    expect(result.current.status).toBe('pending');

    const session = createDisposableSession();
    await act(async () => {
      resolveLogin(session);
    });

    expect(accept).toHaveBeenCalledTimes(1);
    expect(api.login).toHaveBeenCalledTimes(1);
    expect(result.current.status).toBe('idle');

    const input3 = { username: 'user3', password: 'pass3' };
    act(() => {
      result.current.submit(input3);
    });
    expect(api.login).toHaveBeenCalledTimes(2);
    expect(api.login).toHaveBeenLastCalledWith(input3, expect.any(AbortSignal));
  });

  it('does not clear a newer scope’s in-flight guard when the old acceptance callback returns', async () => {
    const initial = createDisposableSession();
    const input = { username: 'fake-user', password: 'fake-password' };
    const apiA = { login: vi.fn<AuthApi['login']>().mockResolvedValue(initial) };
    const apiB = { login: vi.fn<AuthApi['login']>().mockReturnValue(new Promise<AuthSession>(() => {})) };
    const next = { api: apiB, accept: vi.fn<(session: AuthSession) => void>() };
    const accept = vi.fn<(session: AuthSession) => void>(() => {
      flushSync(() => rerender(next));
      result.current.submit(input);
    });
    const { result, rerender } = renderHook(
      ({ api, accept }) => useSignInRequest(api, accept),
      { initialProps: { api: apiA, accept } },
    );
    await act(async () => result.current.submit(input));
    expect(accept).toHaveBeenCalledWith(initial);
    expect(result.current.status).toBe('pending');
    expect(apiB.login).toHaveBeenCalledTimes(1);
    act(() => result.current.submit(input));
    expect(apiB.login).toHaveBeenCalledTimes(1);
  });

  it('normalizes synchronous throw to failed by settlement and ignores same-tick duplicate', async () => {
    const error = new Error('Sync fail');
    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>(() => {
        throw error;
      }),
    };
    const accept = vi.fn<(session: AuthSession) => void>();
    const { result } = renderHook(() => useSignInRequest(api, accept));
    const input = { username: 'u', password: 'p' };

    await act(async () => {
      result.current.submit(input);
      result.current.submit(input);
    });

    expect(api.login).toHaveBeenCalledTimes(1);
    expect(result.current.status).toBe('failed');
    expect(accept).not.toHaveBeenCalled();

    const session = createDisposableSession();
    vi.mocked(api.login).mockResolvedValueOnce(session);
    await act(async () => {
      result.current.submit(input);
    });
    expect(api.login).toHaveBeenCalledTimes(2);
    expect(accept).toHaveBeenCalledWith(session);
    expect(result.current.status).toBe('idle');
  });

  it('sanitizes asynchronous rejection to failed without leaking errors and permits retry', async () => {
    let rejectLogin!: (err: unknown) => void;
    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>(
        () => new Promise<AuthSession>((_, reject) => { rejectLogin = reject; }),
      ),
    };
    const accept = vi.fn<(session: AuthSession) => void>();
    const { result } = renderHook(() => useSignInRequest(api, accept));
    const input = { username: 'retry-user', password: 'retry-password' };

    act(() => {
      result.current.submit(input);
    });
    expect(result.current.status).toBe('pending');

    await act(async () => {
      rejectLogin(new Error('Internal secret DB failure'));
    });

    expect(result.current.status).toBe('failed');
    expect(accept).not.toHaveBeenCalled();
    expect('error' in result.current).toBe(false);
    expect(JSON.stringify(result.current)).not.toContain('Internal secret');

    const session = createDisposableSession();
    vi.mocked(api.login).mockResolvedValueOnce(session);
    await act(async () => {
      result.current.submit(input);
    });
    expect(api.login).toHaveBeenCalledTimes(2);
    expect(accept).toHaveBeenCalledWith(session);
    expect(result.current.status).toBe('idle');
  });

  it('transitions to failed when synchronous acceptSession throws', async () => {
    const session = createDisposableSession();
    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>().mockResolvedValue(session),
    };
    const accept = vi.fn<(session: AuthSession) => void>(() => {
      throw new Error('Callback boom');
    });
    const { result } = renderHook(() => useSignInRequest(api, accept));

    await act(async () => {
      result.current.submit({ username: 'u', password: 'p' });
    });

    expect(accept).toHaveBeenCalledTimes(1);
    expect(result.current.status).toBe('failed');
  });

  it('ignores late resolve and aborts signal on API replacement across A -> B -> A', async () => {
    let capturedSignalA1: AbortSignal | undefined;
    let resolveLoginA1!: (session: AuthSession) => void;
    const apiA: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>((_input, signal) => {
        capturedSignalA1 = signal;
        return new Promise<AuthSession>((resolve) => { resolveLoginA1 = resolve; });
      }),
    };
    const apiB: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>().mockReturnValue(new Promise(() => {})),
    };
    const accept = vi.fn<(session: AuthSession) => void>();
    const { result, rerender } = renderHook(
      ({ api }) => useSignInRequest(api, accept),
      { initialProps: { api: apiA } },
    );

    act(() => {
      result.current.submit({ username: 'u-a', password: 'p-a' });
    });
    expect(result.current.status).toBe('pending');
    expect(capturedSignalA1?.aborted).toBe(false);

    rerender({ api: apiB });
    expect(capturedSignalA1?.aborted).toBe(true);
    expect(result.current.status).toBe('idle');

    rerender({ api: apiA });
    expect(result.current.status).toBe('idle');

    await act(async () => {
      resolveLoginA1(createDisposableSession());
    });
    expect(accept).not.toHaveBeenCalled();
    expect(result.current.status).toBe('idle');

    const sessionA3 = createDisposableSession({ user: { user_id: '33333333-3333-3333-3333-333333333333', username: 'u-a3' } });
    vi.mocked(apiA.login).mockResolvedValueOnce(sessionA3);
    await act(async () => {
      result.current.submit({ username: 'u-a3', password: 'p-a3' });
    });
    expect(accept).toHaveBeenCalledWith(sessionA3);
    expect(result.current.status).toBe('idle');
  });

  it('ignores actual late reject on API replacement across A -> B -> A', async () => {
    let rejectLoginA1!: (err: unknown) => void;
    const apiA: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>(
        () => new Promise<AuthSession>((_, reject) => { rejectLoginA1 = reject; }),
      ),
    };
    const apiB: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>().mockReturnValue(new Promise(() => {})),
    };
    const accept = vi.fn<(session: AuthSession) => void>();
    const { result, rerender } = renderHook(
      ({ api }) => useSignInRequest(api, accept),
      { initialProps: { api: apiA } },
    );

    act(() => {
      result.current.submit({ username: 'u-a', password: 'p-a' });
    });
    expect(result.current.status).toBe('pending');

    rerender({ api: apiB });
    rerender({ api: apiA });
    expect(result.current.status).toBe('idle');

    await act(async () => {
      rejectLoginA1(new Error('Late network failure'));
    });
    expect(accept).not.toHaveBeenCalled();
    expect(result.current.status).toBe('idle');
  });

  it('ignores late resolve and aborts signal on callback replacement across A -> B -> A', async () => {
    let capturedSignal1: AbortSignal | undefined;
    let resolveLogin1!: (session: AuthSession) => void;
    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>((_input, signal) => {
        capturedSignal1 = signal;
        return new Promise<AuthSession>((resolve) => { resolveLogin1 = resolve; });
      }),
    };
    const cbA = vi.fn<(session: AuthSession) => void>();
    const cbB = vi.fn<(session: AuthSession) => void>();
    const { result, rerender } = renderHook(
      ({ cb }) => useSignInRequest(api, cb),
      { initialProps: { cb: cbA } },
    );

    act(() => {
      result.current.submit({ username: 'u', password: 'p' });
    });
    expect(result.current.status).toBe('pending');
    expect(capturedSignal1?.aborted).toBe(false);

    rerender({ cb: cbB });
    expect(capturedSignal1?.aborted).toBe(true);
    expect(result.current.status).toBe('idle');

    rerender({ cb: cbA });
    expect(result.current.status).toBe('idle');

    await act(async () => {
      resolveLogin1(createDisposableSession());
    });
    expect(cbA).not.toHaveBeenCalled();
    expect(cbB).not.toHaveBeenCalled();
    expect(result.current.status).toBe('idle');
  });

  it('ignores actual late reject on callback replacement across A -> B -> A', async () => {
    let rejectLogin1!: (err: unknown) => void;
    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>(
        () => new Promise<AuthSession>((_, reject) => { rejectLogin1 = reject; }),
      ),
    };
    const cbA = vi.fn<(session: AuthSession) => void>();
    const cbB = vi.fn<(session: AuthSession) => void>();
    const { result, rerender } = renderHook(
      ({ cb }) => useSignInRequest(api, cb),
      { initialProps: { cb: cbA } },
    );

    act(() => {
      result.current.submit({ username: 'u', password: 'p' });
    });
    rerender({ cb: cbB });
    rerender({ cb: cbA });
    expect(result.current.status).toBe('idle');

    await act(async () => {
      rejectLogin1(new Error('Late rejection'));
    });
    expect(cbA).not.toHaveBeenCalled();
    expect(cbB).not.toHaveBeenCalled();
    expect(result.current.status).toBe('idle');
  });

  it('ensures submit captured from an old scope is a no-op after scope replacement', () => {
    const apiA: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>().mockReturnValue(new Promise(() => {})),
    };
    const apiB: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>().mockReturnValue(new Promise(() => {})),
    };
    const accept = vi.fn<(session: AuthSession) => void>();
    const { result, rerender } = renderHook(
      ({ api }) => useSignInRequest(api, accept),
      { initialProps: { api: apiA } },
    );

    const staleSubmit = result.current.submit;
    rerender({ api: apiB });

    act(() => {
      staleSubmit({ username: 'stale', password: 'stale' });
    });

    expect(apiA.login).not.toHaveBeenCalled();
    expect(apiB.login).not.toHaveBeenCalled();
    expect(result.current.status).toBe('idle');
    expect(accept).not.toHaveBeenCalled();
  });

  it('aborts controller on unmount and ignores later settlement', async () => {
    let capturedSignal: AbortSignal | undefined;
    let resolveLogin!: (session: AuthSession) => void;
    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>((_input, signal) => {
        capturedSignal = signal;
        return new Promise<AuthSession>((resolve) => { resolveLogin = resolve; });
      }),
    };
    const accept = vi.fn<(session: AuthSession) => void>();
    const { result, unmount } = renderHook(() => useSignInRequest(api, accept));

    act(() => {
      result.current.submit({ username: 'u', password: 'p' });
    });
    expect(result.current.status).toBe('pending');
    expect(capturedSignal?.aborted).toBe(false);

    unmount();
    expect(capturedSignal?.aborted).toBe(true);

    await act(async () => {
      resolveLogin(createDisposableSession());
    });
    expect(accept).not.toHaveBeenCalled();
  });

  it('operates reliably under React.StrictMode', async () => {
    const session = createDisposableSession();
    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>().mockResolvedValue(session),
    };
    const accept = vi.fn<(session: AuthSession) => void>();
    const { result } = renderHook(() => useSignInRequest(api, accept), {
      wrapper: ({ children }) => <React.StrictMode>{children}</React.StrictMode>,
    });

    expect(result.current.status).toBe('idle');
    await act(async () => {
      result.current.submit({ username: 'strict', password: 'strict' });
    });
    expect(api.login).toHaveBeenCalledTimes(1);
    expect(accept).toHaveBeenCalledWith(session);
    expect(result.current.status).toBe('idle');
  });

  it('integrates with SignInForm and verifies password field is cleared when adapter is invoked', async () => {
    let passwordValueWhenAdapterInvoked = 'unset';
    let resolveLogin!: (session: AuthSession) => void;
    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>((input) => {
        const passElement = screen.getByLabelText('Password') as HTMLInputElement;
        passwordValueWhenAdapterInvoked = passElement.value;
        expect(input.username).toBe('form-user');
        expect(input.password).toBe('form-pass');
        return new Promise<AuthSession>((resolve) => { resolveLogin = resolve; });
      }),
    };
    const accept = vi.fn<(session: AuthSession) => void>();

    function TestIntegration() {
      const { status, submit } = useSignInRequest(api, accept);
      return <SignInForm onSubmit={submit} pending={status === 'pending'} />;
    }

    render(<TestIntegration />);
    const usernameInput = screen.getByLabelText('Username') as HTMLInputElement;
    const passwordInput = screen.getByLabelText('Password') as HTMLInputElement;
    const submitButton = screen.getByRole('button', { name: 'Sign in' });

    fireEvent.change(usernameInput, { target: { value: 'form-user' } });
    fireEvent.change(passwordInput, { target: { value: 'form-pass' } });
    fireEvent.submit(usernameInput.closest('form')!);

    expect(api.login).toHaveBeenCalledTimes(1);
    expect(passwordValueWhenAdapterInvoked).toBe('');
    expect(passwordInput.value).toBe('');
    expect(usernameInput).toBeDisabled();
    expect(passwordInput).toBeDisabled();
    expect(submitButton).toBeDisabled();

    const session = createDisposableSession();
    await act(async () => {
      resolveLogin(session);
    });

    expect(accept).toHaveBeenCalledWith(session);
    expect(usernameInput).toBeEnabled();
    expect(passwordInput).toBeEnabled();
    expect(submitButton).toBeEnabled();
    expect(usernameInput.value).toBe('form-user');
    expect(passwordInput.value).toBe('');
  });

  it('does not leak credentials or tokens in hook return shape', async () => {
    const session = createDisposableSession({
      access_token: 'secret-token-abcdef1234567890abcdef1234567890',
    });
    const api: Pick<AuthApi, 'login'> = {
      login: vi.fn<AuthApi['login']>().mockResolvedValue(session),
    };
    const accept = vi.fn<(session: AuthSession) => void>();
    const { result } = renderHook(() => useSignInRequest(api, accept));

    await act(async () => {
      result.current.submit({ username: 'leak-test', password: 'secret-password' });
    });

    expect(Object.keys(result.current).sort()).toEqual(['status', 'submit']);
    expect(JSON.stringify(result.current)).not.toContain('secret-token');
    expect(JSON.stringify(result.current)).not.toContain('secret-password');
  });
});
