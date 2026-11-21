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

  it('leaves pending and allows a new check after a malformed probe result', async () => {
    const probe = vi.fn<typeof import('../api/connection').probeBackendConnection>()
      .mockResolvedValueOnce(null as unknown as BackendProbeResult)
      .mockResolvedValue({ state: 'live', origin: 'http://127.0.0.1:8000' });
    render(<BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={probe} onUseOrigin={vi.fn()} />);
    const check = screen.getByRole('button', { name: 'Check connection' });
    await act(async () => { fireEvent.click(check); });
    expect(screen.getByRole('status')).toHaveTextContent('Unexpected backend response.');
    expect(check).toBeEnabled();
    await act(async () => { fireEvent.click(check); });
    expect(screen.getByRole('button', { name: 'Use this backend' })).toBeInTheDocument();
  });

  describe('explicit backend origin adoption (onUseOrigin)', () => {
    type ProbeFn = typeof import('../api/connection').probeBackendConnection;

    function deferredProbe() {
      let resolve!: (res: BackendProbeResult) => void;
      let reject!: (err: unknown) => void;
      let signal: AbortSignal | undefined;
      const fn = vi.fn<ProbeFn>((_url, opts) => {
        signal = opts?.signal;
        return new Promise<BackendProbeResult>((res, rej) => {
          resolve = res;
          reject = rej;
        });
      });
      return {
        fn,
        resolve: (res: BackendProbeResult) => act(async () => resolve(res)),
        reject: (err: unknown) => act(async () => reject(err)),
        get signal() {
          return signal;
        },
      };
    }

    const checkBtn = () => screen.getByRole('button', { name: /check connection/i });
    const useBtn = () => screen.queryByRole('button', { name: 'Use this backend' });
    const statusEl = () => screen.getByRole('status');
    const originInput = () => screen.getByLabelText(/backend origin/i);

    it('handles canonical adoption and native submit without auto-adoption', async () => {
      const probe = vi.fn<ProbeFn>().mockResolvedValue({
        state: 'live',
        origin: 'http://localhost:8000',
      });
      const onUseOrigin = vi.fn();
      render(
        <BackendConnectionForm
          initialOrigin="http://localhost:8000/"
          probe={probe}
          onUseOrigin={onUseOrigin}
        />,
      );

      expect(useBtn()).toBeNull();
      fireEvent.click(checkBtn());
      await act(async () => {});

      expect(statusEl()).toHaveTextContent('Backend responded.');
      const button = useBtn();
      expect(button).toBeInTheDocument();
      expect(button).toHaveAttribute('type', 'button');
      expect(onUseOrigin).not.toHaveBeenCalled();

      // Native form submit does not adopt candidate; it clears candidate and starts a new check
      fireEvent.submit(originInput().closest('form')!);
      expect(onUseOrigin).not.toHaveBeenCalled();
      expect(useBtn()).toBeNull();
      expect(statusEl()).toHaveTextContent('Checking backend connection…');

      await act(async () => {});
      expect(useBtn()).toBeInTheDocument();

      // Explicit click adopts canonical origin string
      fireEvent.click(useBtn()!);
      expect(onUseOrigin).toHaveBeenCalledTimes(1);
      expect(onUseOrigin).toHaveBeenCalledWith('http://localhost:8000');
      expect(useBtn()).toBeNull();
      expect(statusEl()).toHaveTextContent('Backend responded.');
    });

    it.each([
      {
        name: 'mismatched probe origin',
        draft: 'http://127.0.0.1:8000',
        result: { state: 'live', origin: 'http://127.0.0.1:9000' } satisfies BackendProbeResult,
        expectedStatus: 'Unexpected backend response.',
      },
      {
        name: 'noncanonical probe response',
        draft: 'http://127.0.0.1:8000',
        result: { state: 'live', origin: 'http://127.0.0.1:8000/' } as unknown as BackendProbeResult,
        expectedStatus: 'Unexpected backend response.',
      },
      {
        name: 'invalid draft / normalizer throw',
        draft: 'ftp://invalid-scheme',
        result: { state: 'live', origin: 'http://127.0.0.1:8000' } satisfies BackendProbeResult,
        expectedStatus: 'Unexpected backend response.',
      },
      {
        name: 'probe failure unreachable',
        draft: 'http://127.0.0.1:8000',
        result: { state: 'failed', code: 'unreachable' } satisfies BackendProbeResult,
        expectedStatus: 'Backend did not respond.',
      },
      {
        name: 'probe failure configuration',
        draft: 'http://127.0.0.1:8000',
        result: { state: 'failed', code: 'configuration' } satisfies BackendProbeResult,
        expectedStatus: 'Enter a valid backend origin.',
      },
    ])('rejects $name without offering candidate', async ({ draft, result, expectedStatus }) => {
      const probe = vi.fn<ProbeFn>().mockResolvedValue(result);
      const onUseOrigin = vi.fn();
      render(
        <BackendConnectionForm
          initialOrigin={draft}
          probe={probe}
          onUseOrigin={onUseOrigin}
        />,
      );

      fireEvent.click(checkBtn());
      await act(async () => {});

      expect(statusEl()).toHaveTextContent(expectedStatus);
      expect(useBtn()).toBeNull();
      expect(onUseOrigin).not.toHaveBeenCalled();
    });

    it('handles callback throw, latest callback updates, and reentrant safety', async () => {
      const probe = vi.fn<ProbeFn>().mockResolvedValue({
        state: 'live',
        origin: 'http://127.0.0.1:8000',
      });

      // 1. Latest callback prop update
      const cb1 = vi.fn();
      const cb2 = vi.fn();
      const { rerender } = render(
        <BackendConnectionForm
          initialOrigin="http://127.0.0.1:8000"
          probe={probe}
          onUseOrigin={cb1}
        />,
      );

      fireEvent.click(checkBtn());
      await act(async () => {});

      rerender(
        <BackendConnectionForm
          initialOrigin="http://127.0.0.1:8000"
          probe={probe}
          onUseOrigin={cb2}
        />,
      );

      fireEvent.click(useBtn()!);
      expect(cb1).not.toHaveBeenCalled();
      expect(cb2).toHaveBeenCalledWith('http://127.0.0.1:8000');
      expect(useBtn()).toBeNull();

      // 2. Normal callback throw displays neutral message and requires new probe
      const throwingCb = vi.fn().mockImplementation(() => {
        throw new Error('Sensitive DB credentials');
      });
      rerender(
        <BackendConnectionForm
          initialOrigin="http://127.0.0.1:8000"
          probe={probe}
          onUseOrigin={throwingCb}
        />,
      );

      fireEvent.click(checkBtn());
      await act(async () => {});

      fireEvent.click(useBtn()!);
      expect(statusEl()).toHaveTextContent('Could not use this backend.');
      expect(statusEl().textContent).not.toContain('Sensitive DB credentials');
      expect(useBtn()).toBeNull();

      // 3. Reentry prevention (clicking use button inside callback)
      let capturedBtn: HTMLElement | null = null;
      const reentrantCb = vi.fn().mockImplementation(() => {
        if (capturedBtn) fireEvent.click(capturedBtn);
      });
      rerender(
        <BackendConnectionForm
          initialOrigin="http://127.0.0.1:8000"
          probe={probe}
          onUseOrigin={reentrantCb}
        />,
      );

      fireEvent.click(checkBtn());
      await act(async () => {});
      capturedBtn = useBtn();
      fireEvent.click(capturedBtn!);
      expect(reentrantCb).toHaveBeenCalledTimes(1);

      // 4. Reentrant callback that starts a new check then throws must not overwrite pending check
      const deferred = deferredProbe();
      const reentrantCheckAndThrowCb = vi.fn().mockImplementation(() => {
        fireEvent.click(checkBtn());
        throw new Error('Throw after starting new check');
      });
      rerender(
        <BackendConnectionForm
          initialOrigin="http://127.0.0.1:8000"
          probe={deferred.fn}
          onUseOrigin={reentrantCheckAndThrowCb}
        />,
      );

      fireEvent.click(checkBtn());
      await deferred.resolve({ state: 'live', origin: 'http://127.0.0.1:8000' });
      expect(useBtn()).toBeInTheDocument();

      fireEvent.click(useBtn()!);
      expect(reentrantCheckAndThrowCb).toHaveBeenCalledTimes(1);
      expect(statusEl()).toHaveTextContent('Checking backend connection…');

      await deferred.resolve({ state: 'live', origin: 'http://127.0.0.1:8000' });
      expect(statusEl()).toHaveTextContent('Backend responded.');
      expect(useBtn()).toBeInTheDocument();
    });

    it('clears candidate on edit away and keeps cleared on edit back until reprobed', async () => {
      const probe = vi.fn<ProbeFn>().mockResolvedValue({
        state: 'live',
        origin: 'http://127.0.0.1:8000',
      });
      const onUseOrigin = vi.fn();
      render(
        <BackendConnectionForm
          initialOrigin="http://127.0.0.1:8000"
          probe={probe}
          onUseOrigin={onUseOrigin}
        />,
      );

      fireEvent.click(checkBtn());
      await act(async () => {});
      expect(useBtn()).toBeInTheDocument();

      // Edit away
      fireEvent.change(originInput(), { target: { value: 'http://127.0.0.1:8001' } });
      expect(useBtn()).toBeNull();
      expect(statusEl()).toHaveTextContent('Check whether the backend responds.');

      // Edit back to original accepted draft
      fireEvent.change(originInput(), { target: { value: 'http://127.0.0.1:8000' } });
      expect(useBtn()).toBeNull();
      expect(statusEl()).toHaveTextContent('Check whether the backend responds.');

      // Reprobe
      fireEvent.click(checkBtn());
      await act(async () => {});
      expect(useBtn()).toBeInTheDocument();

      fireEvent.click(useBtn()!);
      expect(onUseOrigin).toHaveBeenCalledWith('http://127.0.0.1:8000');
    });

    it('handles pending and ready probe-scope changes across A→B→A and late settlement', async () => {
      const probeA1 = deferredProbe();
      const probeB = vi.fn<ProbeFn>().mockResolvedValue({ state: 'failed', code: 'unreachable' });
      const probeA = vi.fn<ProbeFn>()
        .mockImplementationOnce(probeA1.fn)
        .mockResolvedValue({ state: 'live', origin: 'http://127.0.0.1:8000' });
      const onUseOrigin = vi.fn();

      const { rerender } = render(
        <BackendConnectionForm
          initialOrigin="http://127.0.0.1:8000"
          probe={probeA}
          onUseOrigin={onUseOrigin}
        />,
      );

      // 1. Pending probe scope change
      fireEvent.click(checkBtn());
      expect(statusEl()).toHaveTextContent('Checking backend connection…');
      expect(probeA1.signal?.aborted).toBe(false);

      // Probe identity changes to B
      rerender(
        <BackendConnectionForm
          initialOrigin="http://127.0.0.1:8000"
          probe={probeB}
          onUseOrigin={onUseOrigin}
        />,
      );
      expect(probeA1.signal?.aborted).toBe(true);
      expect(statusEl()).toHaveTextContent('Check whether the backend responds.');

      // Reuse the exact A reference: an older A generation cannot publish.
      rerender(
        <BackendConnectionForm
          initialOrigin="http://127.0.0.1:8000"
          probe={probeA}
          onUseOrigin={onUseOrigin}
        />,
      );
      expect(statusEl()).toHaveTextContent('Check whether the backend responds.');

      // Late resolution of probeA1 is ignored
      await probeA1.resolve({ state: 'live', origin: 'http://127.0.0.1:8000' });
      expect(statusEl()).toHaveTextContent('Check whether the backend responds.');
      expect(useBtn()).toBeNull();

      // A new check on the current A generation succeeds.
      fireEvent.click(checkBtn());
      await act(async () => {});
      expect(statusEl()).toHaveTextContent('Backend responded.');
      expect(useBtn()).toBeInTheDocument();

      // 2. Ready probe scope change: switching probe clears/masks candidate to idle
      rerender(
        <BackendConnectionForm
          initialOrigin="http://127.0.0.1:8000"
          probe={probeB}
          onUseOrigin={onUseOrigin}
        />,
      );
      expect(statusEl()).toHaveTextContent('Check whether the backend responds.');
      expect(useBtn()).toBeNull();
    });

    it('clears candidate on Cancel and ignores late settlement', async () => {
      const probe2 = deferredProbe();
      const probe = vi.fn<ProbeFn>()
        .mockResolvedValueOnce({ state: 'live', origin: 'http://127.0.0.1:8000' })
        .mockImplementation(probe2.fn);
      const onUseOrigin = vi.fn();
      render(<BackendConnectionForm initialOrigin="http://127.0.0.1:8000" probe={probe} onUseOrigin={onUseOrigin} />);

      // Probe 1 completes live -> candidate available
      fireEvent.click(checkBtn());
      await act(async () => {});
      expect(useBtn()).toBeInTheDocument();

      // Starting another check on the same probe clears the candidate.
      fireEvent.click(checkBtn());
      expect(useBtn()).toBeNull();
      expect(statusEl()).toHaveTextContent('Checking backend connection…');

      // Cancel probe 2
      fireEvent.click(screen.getByRole('button', { name: /cancel/i }));
      expect(probe2.signal?.aborted).toBe(true);
      expect(statusEl()).toHaveTextContent('Connection check canceled.');
      expect(useBtn()).toBeNull();

      // Late resolution of probe 2 ignored
      await probe2.resolve({ state: 'live', origin: 'http://127.0.0.1:8000' });
      expect(statusEl()).toHaveTextContent('Connection check canceled.');
      expect(useBtn()).toBeNull();
      expect(onUseOrigin).not.toHaveBeenCalled();
    });
  });
});
