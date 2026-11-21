import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { SignInForm } from './SignInForm';
import type { AuthLoginInput } from '../api/auth';

describe('SignInForm', () => {
  it('renders native labelled username and password fields with masking and unique IDs across 2 instances', () => {
    const onSubmit1 = vi.fn();
    const onSubmit2 = vi.fn();

    render(
      <>
        <SignInForm onSubmit={onSubmit1} />
        <SignInForm onSubmit={onSubmit2} />
      </>,
    );

    const usernameInputs = screen.getAllByLabelText('Username');
    const passwordInputs = screen.getAllByLabelText('Password');

    expect(usernameInputs).toHaveLength(2);
    expect(passwordInputs).toHaveLength(2);

    // Verify IDs are distinct across instances and fields
    expect(usernameInputs[0].id).toBeTruthy();
    expect(usernameInputs[1].id).toBeTruthy();
    expect(passwordInputs[0].id).toBeTruthy();
    expect(passwordInputs[1].id).toBeTruthy();

    expect(usernameInputs[0].id).not.toBe(usernameInputs[1].id);
    expect(passwordInputs[0].id).not.toBe(passwordInputs[1].id);
    expect(usernameInputs[0].id).not.toBe(passwordInputs[0].id);
    expect(usernameInputs[1].id).not.toBe(passwordInputs[1].id);

    // Verify username field specifications
    const usernameInput = usernameInputs[0] as HTMLInputElement;
    expect(usernameInput).toHaveAttribute('type', 'text');
    expect(usernameInput).toHaveAttribute('name', 'username');
    expect(usernameInput).toHaveAttribute('autocomplete', 'username');
    expect(usernameInput).toHaveAttribute('autocapitalize', 'none');
    expect(usernameInput).toHaveAttribute('spellcheck', 'false');
    expect(usernameInput).toBeRequired();
    expect(usernameInput).toBeEnabled();
    expect(usernameInput.value).toBe('');

    // Verify password field masking and specifications
    const passwordInput = passwordInputs[0] as HTMLInputElement;
    expect(passwordInput).toHaveAttribute('type', 'password');
    expect(passwordInput).toHaveAttribute('name', 'password');
    expect(passwordInput).toHaveAttribute('autocomplete', 'current-password');
    expect(passwordInput).toHaveAttribute('spellcheck', 'false');
    expect(passwordInput).toBeRequired();
    expect(passwordInput).toBeEnabled();
    expect(passwordInput.value).toBe('');

    // Verify submit button
    const buttons = screen.getAllByRole('button', { name: 'Sign in' });
    expect(buttons).toHaveLength(2);
    expect(buttons[0]).toBeEnabled();

    // Verify status region is always present
    const statuses = screen.getAllByRole('status');
    expect(statuses).toHaveLength(2);
    expect(statuses[0]).toHaveAttribute('aria-live', 'polite');
    expect(statuses[0]).toHaveTextContent('');

    expect(onSubmit1).not.toHaveBeenCalled();
    expect(onSubmit2).not.toHaveBeenCalled();
  });

  it('handles native submit, passing exact verbatim inputs and clearing password synchronously before callback', () => {
    let passwordValueDuringCallback: string | null = null;
    let usernameValueDuringCallback: string | null = null;

    const onSubmit = vi.fn().mockImplementation((_input: AuthLoginInput) => {
      const passInput = screen.getByLabelText('Password') as HTMLInputElement;
      const userInput = screen.getByLabelText('Username') as HTMLInputElement;
      passwordValueDuringCallback = passInput.value;
      usernameValueDuringCallback = userInput.value;
    });

    render(<SignInForm onSubmit={onSubmit} />);

    const usernameInput = screen.getByLabelText('Username') as HTMLInputElement;
    const passwordInput = screen.getByLabelText('Password') as HTMLInputElement;
    const form = usernameInput.closest('form')!;

    // Verbatim inputs with spaces and mixed case - must not be trimmed or case-modified
    const verbatimUser = '  TestUser_Placeholder  ';
    const verbatimPass = '  P@ssw0rd_Secret!#  ';

    fireEvent.change(usernameInput, { target: { value: verbatimUser } });
    fireEvent.change(passwordInput, { target: { value: verbatimPass } });

    expect(usernameInput.value).toBe(verbatimUser);
    expect(passwordInput.value).toBe(verbatimPass);

    fireEvent.submit(form);

    expect(onSubmit).toHaveBeenCalledTimes(1);

    // Verbatim payload passed
    expect(onSubmit).toHaveBeenCalledWith({
      username: verbatimUser,
      password: verbatimPass,
    });

    // Object contains strictly only username and password
    const passedPayload = onSubmit.mock.calls[0][0];
    expect(Object.keys(passedPayload).sort()).toEqual(['password', 'username']);
    expect(Reflect.ownKeys(passedPayload).sort()).toEqual(['password', 'username']);

    // Password was cleared synchronously BEFORE callback execution
    expect(passwordValueDuringCallback).toBe('');
    expect(passwordInput.value).toBe('');

    // Username retained verbatim during callback and after submission
    expect(usernameValueDuringCallback).toBe(verbatimUser);
    expect(usernameInput.value).toBe(verbatimUser);
  });

  it('retains controlled username and permits next submission with re-entered password', () => {
    const onSubmit = vi.fn();
    render(<SignInForm onSubmit={onSubmit} />);

    const usernameInput = screen.getByLabelText('Username') as HTMLInputElement;
    const passwordInput = screen.getByLabelText('Password') as HTMLInputElement;
    const form = usernameInput.closest('form')!;

    fireEvent.change(usernameInput, { target: { value: 'retained-user' } });
    fireEvent.change(passwordInput, { target: { value: 'first-pass' } });
    fireEvent.submit(form);

    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenLastCalledWith({
      username: 'retained-user',
      password: 'first-pass',
    });
    expect(usernameInput.value).toBe('retained-user');
    expect(passwordInput.value).toBe('');

    // Re-enter only password and submit again
    fireEvent.change(passwordInput, { target: { value: 'second-pass' } });
    fireEvent.submit(form);

    expect(onSubmit).toHaveBeenCalledTimes(2);
    expect(onSubmit).toHaveBeenLastCalledWith({
      username: 'retained-user',
      password: 'second-pass',
    });
    expect(usernameInput.value).toBe('retained-user');
    expect(passwordInput.value).toBe('');
  });

  it('guards against empty or partial submission and does not invoke callback', () => {
    const onSubmit = vi.fn();
    render(<SignInForm onSubmit={onSubmit} />);

    const usernameInput = screen.getByLabelText('Username') as HTMLInputElement;
    const passwordInput = screen.getByLabelText('Password') as HTMLInputElement;
    const form = usernameInput.closest('form')!;

    // Case 1: both empty
    fireEvent.submit(form);
    expect(onSubmit).not.toHaveBeenCalled();

    // Case 2: username provided, password empty
    fireEvent.change(usernameInput, { target: { value: 'user-only' } });
    fireEvent.submit(form);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(usernameInput.value).toBe('user-only');

    // Case 3: password provided, username empty
    fireEvent.change(usernameInput, { target: { value: '' } });
    fireEvent.change(passwordInput, { target: { value: 'pass-only' } });
    fireEvent.submit(form);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(passwordInput.value).toBe('pass-only');
  });

  it('handles parent pending transitions without side effects or losing controlled username', () => {
    const onSubmit = vi.fn();
    const { rerender } = render(<SignInForm onSubmit={onSubmit} pending={false} />);

    const usernameInput = screen.getByLabelText('Username') as HTMLInputElement;
    const passwordInput = screen.getByLabelText('Password') as HTMLInputElement;
    const submitButton = screen.getByRole('button', { name: 'Sign in' });
    const form = usernameInput.closest('form')!;

    expect(usernameInput).toBeEnabled();
    expect(passwordInput).toBeEnabled();
    expect(submitButton).toBeEnabled();

    fireEvent.change(usernameInput, { target: { value: 'transition-user' } });
    fireEvent.change(passwordInput, { target: { value: 'transition-pass' } });

    // Transition to pending = true
    rerender(<SignInForm onSubmit={onSubmit} pending={true} />);

    expect(usernameInput).toBeDisabled();
    expect(passwordInput).toBeDisabled();
    expect(submitButton).toBeDisabled();
    expect(usernameInput.value).toBe('transition-user');
    expect(passwordInput.value).toBe('transition-pass');

    // Attempted submission while pending must not invoke callback or clear password
    fireEvent.submit(form);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(passwordInput.value).toBe('transition-pass');

    // Transition back to pending = false
    rerender(<SignInForm onSubmit={onSubmit} pending={false} />);

    expect(usernameInput).toBeEnabled();
    expect(passwordInput).toBeEnabled();
    expect(submitButton).toBeEnabled();
    expect(usernameInput.value).toBe('transition-user');
    expect(passwordInput.value).toBe('transition-pass');

    // Submission when re-enabled
    fireEvent.submit(form);
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith({
      username: 'transition-user',
      password: 'transition-pass',
    });
    expect(passwordInput.value).toBe('');
    expect(usernameInput.value).toBe('transition-user');
  });

  it('ensures no password retention in DOM or state after success or synchronous throw', () => {
    // 1. Success case
    const onSubmitSuccess = vi.fn();
    const { unmount: unmountSuccess } = render(<SignInForm onSubmit={onSubmitSuccess} />);

    const userInput1 = screen.getByLabelText('Username') as HTMLInputElement;
    const passInput1 = screen.getByLabelText('Password') as HTMLInputElement;
    fireEvent.change(userInput1, { target: { value: 'user-succ' } });
    fireEvent.change(passInput1, { target: { value: 'pass-succ' } });
    fireEvent.submit(userInput1.closest('form')!);

    expect(passInput1.value).toBe('');
    unmountSuccess();

    // 2. Synchronous throw case
    const onSubmitThrow = vi.fn().mockImplementation(() => {
      throw new Error('Immediate sync throw');
    });
    const { unmount: unmountThrow } = render(<SignInForm onSubmit={onSubmitThrow} />);

    const userInput2 = screen.getByLabelText('Username') as HTMLInputElement;
    const passInput2 = screen.getByLabelText('Password') as HTMLInputElement;
    fireEvent.change(userInput2, { target: { value: 'user-throw' } });
    fireEvent.change(passInput2, { target: { value: 'pass-throw' } });
    fireEvent.submit(userInput2.closest('form')!);

    expect(passInput2.value).toBe('');
    unmountThrow();
  });

  it('surfaces fixed neutral error on synchronous callback throw without leaking credentials or raw error, and clears on next input or valid submit', () => {
    const onSubmit = vi.fn().mockImplementation(() => {
      throw new Error('Sensitive raw database message with user-secret and pass-secret');
    });

    render(<SignInForm onSubmit={onSubmit} />);

    const usernameInput = screen.getByLabelText('Username') as HTMLInputElement;
    const passwordInput = screen.getByLabelText('Password') as HTMLInputElement;
    const form = usernameInput.closest('form')!;
    const status = screen.getByRole('status');

    fireEvent.change(usernameInput, { target: { value: 'sensitive-user' } });
    fireEvent.change(passwordInput, { target: { value: 'sensitive-pass' } });
    fireEvent.submit(form);

    // Neutral message displayed
    expect(status).toHaveTextContent('Sign-in request could not be started.');

    // Verifies no sensitive info or raw error is surfaced
    expect(status.textContent).not.toContain('Sensitive raw database message');
    expect(status.textContent).not.toContain('sensitive-user');
    expect(status.textContent).not.toContain('sensitive-pass');

    // Controls remain usable
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled();
    expect(passwordInput.value).toBe('');

    // Clear on next password input
    fireEvent.change(passwordInput, { target: { value: 'new-attempt-pass' } });
    expect(status).toHaveTextContent('');

    // Trigger error again
    fireEvent.submit(form);
    expect(status).toHaveTextContent('Sign-in request could not be started.');

    // Clear on next username input
    fireEvent.change(usernameInput, { target: { value: 'updated-sensitive-user' } });
    expect(status).toHaveTextContent('');

    // Trigger error again
    fireEvent.change(passwordInput, { target: { value: 'another-pass' } });
    fireEvent.submit(form);
    expect(status).toHaveTextContent('Sign-in request could not be started.');

    // Clear on valid submit (when callback does not throw)
    onSubmit.mockImplementationOnce(() => {});
    fireEvent.change(passwordInput, { target: { value: 'valid-reentry-pass' } });
    // Password input changed, status cleared
    expect(status).toHaveTextContent('');
    fireEvent.submit(form);
    expect(status).toHaveTextContent('');
  });

  it('executes submit callback exactly once under React.StrictMode and prevents duplicate submission', () => {
    const onSubmit = vi.fn();

    render(
      <React.StrictMode>
        <SignInForm onSubmit={onSubmit} />
      </React.StrictMode>,
    );

    const usernameInput = screen.getByLabelText('Username') as HTMLInputElement;
    const passwordInput = screen.getByLabelText('Password') as HTMLInputElement;
    const form = usernameInput.closest('form')!;

    fireEvent.change(usernameInput, { target: { value: 'strict-user' } });
    fireEvent.change(passwordInput, { target: { value: 'strict-pass' } });

    // Submit form
    fireEvent.submit(form);

    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith({
      username: 'strict-user',
      password: 'strict-pass',
    });

    // Immediate second submit without re-entering password must not call onSubmit again
    fireEvent.submit(form);
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it('preserves approved visual tokens, focus styling, and avoids forbidden tokens', () => {
    const { container } = render(<SignInForm onSubmit={vi.fn()} />);

    const usernameInput = screen.getByLabelText('Username');
    const passwordInput = screen.getByLabelText('Password');
    const submitButton = screen.getByRole('button', { name: 'Sign in' });

    // Focus rings
    expect(usernameInput.className).toContain('focus:ring-accent');
    expect(passwordInput.className).toContain('focus:ring-accent');
    expect(submitButton.className).toContain('focus:ring-accent');

    // Typography
    expect(container.querySelector('form')?.className).toContain('font-serif');

    // No forbidden right/wrong answer feedback tokens
    const html = container.innerHTML;
    expect(html).not.toMatch(/correct/i);
    expect(html).not.toMatch(/incorrect/i);

    // Standalone nature: no global keyboard listener or hint attributes
    expect(container.querySelector('[data-focus-target]')).toBeNull();
    expect(container.querySelector('[data-focus-panel]')).toBeNull();
  });
});
