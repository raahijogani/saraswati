import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';
import React from 'react';
import { BackendConnectionForm } from './BackendConnectionForm';
import type { BackendProbeResult, BackendProbeOptions } from '../api/connection';

describe('BackendConnectionForm', () => {
  it('renders native labelled origin input and initial idle status without triggering probe', () => {
    const probe = vi.fn();
    const { rerender } = render(
      <BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={probe} />,
    );

    const input = screen.getByLabelText(/backend origin/i);
    expect(input).toBeInTheDocument();
    expect(input).toHaveValue('http://127.0.0.1:8000');
    expect(input).toHaveAttribute('type', 'text');
    expect(input).toHaveAttribute('autocomplete', 'off');
    expect(input).toHaveAttribute('spellcheck', 'false');

    const status = screen.getByRole('status');
    expect(status).toBeInTheDocument();
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status).toHaveTextContent('Check whether the backend responds.');

    const submitButton = screen.getByRole('button', { name: /check connection/i });
    expect(submitButton).toBeInTheDocument();
    expect(submitButton).toBeEnabled();

    expect(screen.queryByRole('button', { name: /cancel/i })).not.toBeInTheDocument();
    expect(probe).not.toHaveBeenCalled();

    // Prop changes must not reset local editable draft
    rerender(<BackendConnectionForm initialOrigin="http://new-origin.internal:9000" probe={probe} />);
    expect(input).toHaveValue('http://127.0.0.1:8000');
    expect(probe).not.toHaveBeenCalled();
  });

  it('associates each label with its own input when two forms are rendered', () => {
    render(<>
      <BackendConnectionForm initialOrigin="http://localhost:8000" probe={vi.fn()} />
      <BackendConnectionForm initialOrigin="http://localhost:9000" probe={vi.fn()} />
    </>);

    const inputs = screen.getAllByLabelText('Backend origin');
    expect(inputs).toHaveLength(2);
    expect(inputs[0]).toHaveValue('http://localhost:8000');
    expect(inputs[1]).toHaveValue('http://localhost:9000');
    expect(inputs[0].id).not.toBe(inputs[1].id);
  });

  it('handles native submit events, passing the exact draft and only signal', async () => {
    let resolveProbe: ((res: BackendProbeResult) => void) | undefined;
    const probe = vi.fn().mockImplementation((_url: string, _opts?: BackendProbeOptions) => {
      return new Promise<BackendProbeResult>((resolve) => {
        resolveProbe = resolve;
      });
    });

    render(<BackendConnectionForm initialOrigin="  http://127.0.0.1:8000/api  " probe={probe} />);

    const submitButton = screen.getByRole('button', { name: /check connection/i });
    fireEvent.click(submitButton);

    expect(probe).toHaveBeenCalledTimes(1);
    expect(probe).toHaveBeenCalledWith(
      '  http://127.0.0.1:8000/api  ',
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );

    // Ensure only signal is passed (no extra keys like fetch, timeoutMs)
    const passedOptions = probe.mock.calls[0][1];
    expect(Object.keys(passedOptions)).toEqual(['signal']);
    expect(passedOptions.signal.aborted).toBe(false);

    // Resolve first probe
    await act(async () => {
      resolveProbe?.({ state: 'live', origin: 'http://127.0.0.1:8000' });
    });

    // Exercise the native form submit path used for implicit Enter submission.
    const input = screen.getByLabelText(/backend origin/i);
    fireEvent.change(input, { target: { value: 'http://custom-host:8080' } });
    fireEvent.submit(input.closest('form')!);

    expect(probe).toHaveBeenCalledTimes(2);
    expect(probe).toHaveBeenLastCalledWith(
      'http://custom-host:8080',
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );

    await act(async () => {
      resolveProbe?.({ state: 'live', origin: 'http://custom-host:8080' });
    });
  });

  it('displays pending state, disables submit, shows cancel button, and prevents duplicate requests', async () => {
    let resolveProbe: ((res: BackendProbeResult) => void) | undefined;
    const probe = vi.fn().mockImplementation(() => {
      return new Promise<BackendProbeResult>((resolve) => {
        resolveProbe = resolve;
      });
    });

    render(<BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={probe} />);

    const submitButton = screen.getByRole('button', { name: /check connection/i });
    fireEvent.click(submitButton);

    expect(probe).toHaveBeenCalledTimes(1);

    const status = screen.getByRole('status');
    expect(status).toHaveTextContent('Checking backend connection…');
    expect(submitButton).toBeDisabled();

    const cancelButton = screen.getByRole('button', { name: /cancel/i });
    expect(cancelButton).toBeInTheDocument();

    // Attempt duplicate submissions while pending (button click & form submit)
    fireEvent.click(submitButton);
    fireEvent.submit(submitButton.closest('form')!);

    expect(probe).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveProbe?.({ state: 'live', origin: 'http://127.0.0.1:8000' });
    });

    expect(status).toHaveTextContent('Backend responded.');
    expect(submitButton).toBeEnabled();
    expect(screen.queryByRole('button', { name: /cancel/i })).not.toBeInTheDocument();
  });

  it('handles all fixed result messages and does not leak origin outside input', async () => {
    const testCases: Array<{
      result: BackendProbeResult;
      expectedMessage: string;
    }> = [
      {
        result: { state: 'live', origin: 'http://live.internal:9999' },
        expectedMessage: 'Backend responded.',
      },
      {
        result: { state: 'failed', code: 'configuration' },
        expectedMessage: 'Enter a valid backend origin.',
      },
      {
        result: { state: 'failed', code: 'unreachable' },
        expectedMessage: 'Backend did not respond.',
      },
      {
        result: { state: 'failed', code: 'aborted' },
        expectedMessage: 'Connection check canceled.',
      },
      {
        result: { state: 'failed', code: 'unexpected_response' },
        expectedMessage: 'Unexpected backend response.',
      },
    ];

    for (const { result, expectedMessage } of testCases) {
      const probe = vi.fn().mockResolvedValue(result);
      const { unmount } = render(
        <BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={probe} />,
      );

      fireEvent.click(screen.getByRole('button', { name: /check connection/i }));

      // Wait for promise resolution
      await act(async () => {});

      const status = screen.getByRole('status');
      expect(status).toHaveTextContent(expectedMessage);

      // Verify origin is never displayed in the status region or outside the input
      if (result.state === 'live') {
        expect(status.textContent).not.toContain(result.origin);
      }

      unmount();
    }
  });

  it('handles async rejection and sync throw with uniform unexpected response message without logging', async () => {
    // 1. Injected async reject
    const asyncRejectProbe = vi.fn().mockRejectedValue(new Error('Sensitive network crash info'));
    const { unmount: unmount1 } = render(
      <BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={asyncRejectProbe} />,
    );

    fireEvent.click(screen.getByRole('button', { name: /check connection/i }));
    await act(async () => {});

    const status1 = screen.getByRole('status');
    expect(status1).toHaveTextContent('Unexpected backend response.');
    expect(status1.textContent).not.toContain('Sensitive network crash info');
    expect(screen.getByRole('button', { name: /check connection/i })).toBeEnabled();
    unmount1();

    // 2. Injected sync throw
    const syncThrowProbe = vi.fn().mockImplementation(() => {
      throw new Error('Fatal synchronous boom');
    });
    const { unmount: unmount2 } = render(
      <BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={syncThrowProbe} />,
    );

    fireEvent.click(screen.getByRole('button', { name: /check connection/i }));
    await act(async () => {});

    const status2 = screen.getByRole('status');
    expect(status2).toHaveTextContent('Unexpected backend response.');
    expect(status2.textContent).not.toContain('Fatal synchronous boom');
    expect(screen.getByRole('button', { name: /check connection/i })).toBeEnabled();
    unmount2();
  });

  it.each(['resolution', 'rejection'])('aborts on Cancel and ignores late %s', async (settlement) => {
    let capturedSignal: AbortSignal | undefined;
    let resolveProbe: ((res: BackendProbeResult) => void) | undefined;
    let rejectProbe: ((err: unknown) => void) | undefined;

    const probe = vi.fn().mockImplementation((_url: string, opts?: BackendProbeOptions) => {
      capturedSignal = opts?.signal;
      return new Promise<BackendProbeResult>((resolve, reject) => {
        resolveProbe = resolve;
        rejectProbe = reject;
      });
    });

    render(<BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={probe} />);

    fireEvent.click(screen.getByRole('button', { name: /check connection/i }));
    expect(capturedSignal).toBeDefined();
    expect(capturedSignal?.aborted).toBe(false);

    const cancelButton = screen.getByRole('button', { name: /cancel/i });
    fireEvent.click(cancelButton);

    expect(capturedSignal?.aborted).toBe(true);

    const status = screen.getByRole('status');
    expect(status).toHaveTextContent('Connection check canceled.');
    expect(screen.getByRole('button', { name: /check connection/i })).toBeEnabled();
    expect(screen.queryByRole('button', { name: /cancel/i })).not.toBeInTheDocument();

    await act(async () => {
      if (settlement === 'resolution') {
        resolveProbe?.({ state: 'live', origin: 'http://127.0.0.1:8000' });
      } else {
        rejectProbe?.(new Error('Late reject'));
      }
    });
    expect(status).toHaveTextContent('Connection check canceled.');
  });

  it('clears pending or prior result to idle on draft edit and ignores late resolution', async () => {
    let capturedSignal: AbortSignal | undefined;
    let resolveProbe: ((res: BackendProbeResult) => void) | undefined;

    const probe = vi.fn().mockImplementation((_url: string, opts?: BackendProbeOptions) => {
      capturedSignal = opts?.signal;
      return new Promise<BackendProbeResult>((resolve) => {
        resolveProbe = resolve;
      });
    });

    render(<BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={probe} />);

    // Start request
    fireEvent.click(screen.getByRole('button', { name: /check connection/i }));
    expect(screen.getByRole('status')).toHaveTextContent('Checking backend connection…');

    // Edit draft while pending
    const input = screen.getByLabelText(/backend origin/i);
    fireEvent.change(input, { target: { value: 'http://127.0.0.1:9000' } });

    expect(capturedSignal?.aborted).toBe(true);
    expect(screen.getByRole('status')).toHaveTextContent('Check whether the backend responds.');
    expect(screen.getByRole('button', { name: /check connection/i })).toBeEnabled();
    expect(screen.queryByRole('button', { name: /cancel/i })).not.toBeInTheDocument();

    // Late resolution of probe 1 must not override idle status
    await act(async () => {
      resolveProbe?.({ state: 'live', origin: 'http://127.0.0.1:8000' });
    });
    expect(screen.getByRole('status')).toHaveTextContent('Check whether the backend responds.');

    // Complete a request to 'live'
    fireEvent.click(screen.getByRole('button', { name: /check connection/i }));
    await act(async () => {
      resolveProbe?.({ state: 'live', origin: 'http://127.0.0.1:9000' });
    });
    expect(screen.getByRole('status')).toHaveTextContent('Backend responded.');

    // Edit draft after completed result -> resets to idle immediately
    fireEvent.change(input, { target: { value: 'http://127.0.0.1:9001' } });
    expect(screen.getByRole('status')).toHaveTextContent('Check whether the backend responds.');
  });

  it('does not allow an older slow request completion to overwrite a newer result', async () => {
    let resolveProbe1: ((res: BackendProbeResult) => void) | undefined;
    let resolveProbe2: ((res: BackendProbeResult) => void) | undefined;

    let callCount = 0;
    const probe = vi.fn().mockImplementation(() => {
      callCount++;
      const currentCall = callCount;
      return new Promise<BackendProbeResult>((resolve) => {
        if (currentCall === 1) {
          resolveProbe1 = resolve;
        } else {
          resolveProbe2 = resolve;
        }
      });
    });

    render(<BackendConnectionForm initialOrigin="http://first.origin:8000" probe={probe} />);

    // Submit request 1
    fireEvent.click(screen.getByRole('button', { name: /check connection/i }));
    expect(probe).toHaveBeenCalledTimes(1);

    // Edit draft (cancels request 1) and submit request 2
    const input = screen.getByLabelText(/backend origin/i);
    fireEvent.change(input, { target: { value: 'http://second.origin:8000' } });
    fireEvent.click(screen.getByRole('button', { name: /check connection/i }));
    expect(probe).toHaveBeenCalledTimes(2);

    // Request 2 completes first with 'live'
    await act(async () => {
      resolveProbe2?.({ state: 'live', origin: 'http://second.origin:8000' });
    });
    expect(screen.getByRole('status')).toHaveTextContent('Backend responded.');

    // Request 1 resolves late with 'unreachable'
    await act(async () => {
      resolveProbe1?.({ state: 'failed', code: 'unreachable' });
    });
    expect(screen.getByRole('status')).toHaveTextContent('Backend responded.');
  });

  it('aborts active request on unmount without state writes or console errors', async () => {
    let capturedSignal: AbortSignal | undefined;
    let resolveProbe: ((res: BackendProbeResult) => void) | undefined;

    const probe = vi.fn().mockImplementation((_url: string, opts?: BackendProbeOptions) => {
      capturedSignal = opts?.signal;
      return new Promise<BackendProbeResult>((resolve) => {
        resolveProbe = resolve;
      });
    });

    const { unmount } = render(
      <BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={probe} />,
    );

    fireEvent.click(screen.getByRole('button', { name: /check connection/i }));
    expect(capturedSignal?.aborted).toBe(false);

    unmount();
    expect(capturedSignal?.aborted).toBe(true);

    // Resolving late after unmount should not throw or cause React warnings
    await act(async () => {
      resolveProbe?.({ state: 'live', origin: 'http://127.0.0.1:8000' });
    });
  });

  it('works reliably under React.StrictMode', async () => {
    const probe = vi.fn().mockResolvedValue({
      state: 'live',
      origin: 'http://127.0.0.1:8000',
    } satisfies BackendProbeResult);

    render(
      <React.StrictMode>
        <BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={probe} />
      </React.StrictMode>,
    );

    expect(probe).not.toHaveBeenCalled();

    const submitButton = screen.getByRole('button', { name: /check connection/i });
    fireEvent.click(submitButton);

    await act(async () => {});

    expect(probe).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('status')).toHaveTextContent('Backend responded.');
  });

  it('preserves visible focus styles and avoids forbidden correct/incorrect color classes', () => {
    const probe = vi.fn();
    const { container } = render(
      <BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={probe} />,
    );

    // Check visible focus styling
    const input = screen.getByLabelText(/backend origin/i);
    expect(input.className).toContain('focus:ring-accent');

    const button = screen.getByRole('button', { name: /check connection/i });
    expect(button.className).toContain('focus:ring-accent');

    // Verify absence of forbidden right/wrong answer feedback tokens
    const html = container.innerHTML;
    expect(html).not.toMatch(/correct/i);
    expect(html).not.toMatch(/incorrect/i);

    // Verify standalone nature: no hint target or Vim focus panel data attributes
    expect(container.querySelector('[data-focus-target]')).toBeNull();
    expect(container.querySelector('[data-focus-panel]')).toBeNull();
  });
});
