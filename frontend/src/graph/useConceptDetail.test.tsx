import { describe, it, expect, vi } from 'vitest';
import React, { useState } from 'react';
import { render, screen, act } from '@testing-library/react';
import { useConceptDetail } from './useConceptDetail';
import type { GraphApi, GraphConceptDetail } from '../api/graph';
import type { ConceptDetailPaneState } from './ConceptDetailPane';

interface Deferred<T> {
  readonly promise: Promise<T>;
  resolve(value: T): void;
  reject(reason?: unknown): void;
}

function createDeferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const FAKE_CONCEPT_A: GraphConceptDetail = {
  id: 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11',
  title: 'Linear Independence',
  description: 'A set of vectors is linearly independent if no vector is a linear combination of the others.',
};

const FAKE_CONCEPT_B: GraphConceptDetail = {
  id: 'b1ffcd00-0d1c-5fa9-cc7e-7cc0ce491b22',
  title: 'Eigenvalues',
  description: 'A scalar associated with a linear transformation.',
};

interface TestHarnessProps {
  readonly api: Pick<GraphApi, 'getConcept'> | null;
  readonly conceptId: string | null;
  readonly onRender?: (state: ConceptDetailPaneState) => void;
}

function TestHarness({ api, conceptId, onRender }: TestHarnessProps): JSX.Element {
  const state = useConceptDetail(api, conceptId);
  onRender?.(state);

  return (
    <div data-testid="container">
      <div data-testid="status">{state.status}</div>
      {state.status === 'ready' && <div data-testid="title">{state.concept.title}</div>}
    </div>
  );
}

describe('useConceptDetail', () => {
  describe('zero calls without complete selection', () => {
    it('returns unselected and makes 0 calls when conceptId is null and api is null', () => {
      const renderStates: ConceptDetailPaneState[] = [];
      render(<TestHarness api={null} conceptId={null} onRender={(s) => renderStates.push(s)} />);

      expect(screen.getByTestId('status')).toHaveTextContent('unselected');
      expect(renderStates).toEqual([{ status: 'unselected' }]);
    });

    it('returns unselected and makes 0 calls when conceptId is null and api is provided', () => {
      const getConcept = vi.fn();
      const api: Pick<GraphApi, 'getConcept'> = { getConcept };

      const renderStates: ConceptDetailPaneState[] = [];
      render(<TestHarness api={api} conceptId={null} onRender={(s) => renderStates.push(s)} />);

      expect(screen.getByTestId('status')).toHaveTextContent('unselected');
      expect(getConcept).not.toHaveBeenCalled();
      expect(renderStates).toEqual([{ status: 'unselected' }]);
    });

    it('returns unavailable and makes 0 calls when conceptId is selected but api is null', () => {
      const renderStates: ConceptDetailPaneState[] = [];
      render(
        <TestHarness
          api={null}
          conceptId="a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"
          onRender={(s) => renderStates.push(s)}
        />,
      );

      expect(screen.getByTestId('status')).toHaveTextContent('unavailable');
      expect(renderStates).toEqual([{ status: 'unavailable' }]);
    });
  });

  describe('receiver, exact id and fresh signals', () => {
    it('calls getConcept with exact method receiver, exact id, and an unaborted signal', async () => {
      const captured: {
        receiver: unknown;
        id: string | null;
        signal: AbortSignal | undefined;
      } = {
        receiver: null,
        id: null,
        signal: undefined,
      };

      const deferred = createDeferred<GraphConceptDetail>();

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept(this: unknown, id: string, signal?: AbortSignal) {
          captured.receiver = this;
          captured.id = id;
          captured.signal = signal;
          return deferred.promise;
        },
      };

      render(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />);

      expect(captured.receiver).toBe(api);
      expect(captured.id).toBe(FAKE_CONCEPT_A.id);
      expect(captured.signal).toBeInstanceOf(AbortSignal);
      expect(captured.signal?.aborted).toBe(false);

      await act(async () => {
        deferred.resolve(FAKE_CONCEPT_A);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_A.title);
    });

    it('passes fresh distinct signals on consecutive requests', async () => {
      const signals: AbortSignal[] = [];
      const deferreds = [createDeferred<GraphConceptDetail>(), createDeferred<GraphConceptDetail>()];
      let callCount = 0;

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept(_id: string, signal?: AbortSignal) {
          if (signal) {
            signals.push(signal);
          }
          const current = deferreds[callCount];
          callCount += 1;
          return current.promise;
        },
      };

      const { rerender } = render(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />);
      expect(signals).toHaveLength(1);
      expect(signals[0].aborted).toBe(false);

      await act(async () => {
        deferreds[0].resolve(FAKE_CONCEPT_A);
      });

      rerender(<TestHarness api={api} conceptId={FAKE_CONCEPT_B.id} />);
      expect(signals).toHaveLength(2);
      expect(signals[1]).not.toBe(signals[0]);
      expect(signals[0].aborted).toBe(true);
      expect(signals[1].aborted).toBe(false);

      await act(async () => {
        deferreds[1].resolve(FAKE_CONCEPT_B);
      });
    });
  });

  describe('immediate loading observed during render on selection/API change', () => {
    it('observes loading immediately during render on initial selection before effect flush', () => {
      const deferred = createDeferred<GraphConceptDetail>();
      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: () => deferred.promise,
      };

      const renderStates: ConceptDetailPaneState[] = [];
      render(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} onRender={(s) => renderStates.push(s)} />);

      expect(renderStates.length).toBeGreaterThanOrEqual(1);
      expect(renderStates[0]).toEqual({ status: 'loading' });
    });

    it('observes loading immediately during render on selection change without showing prior ready concept', async () => {
      const deferredA = createDeferred<GraphConceptDetail>();
      const deferredB = createDeferred<GraphConceptDetail>();

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: (id) => (id === FAKE_CONCEPT_A.id ? deferredA.promise : deferredB.promise),
      };

      const renderStates: ConceptDetailPaneState[] = [];
      const { rerender } = render(
        <TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} onRender={(s) => renderStates.push(s)} />,
      );

      await act(async () => {
        deferredA.resolve(FAKE_CONCEPT_A);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      const countBeforeChange = renderStates.length;

      // Changing conceptId must immediately evaluate to loading in the synchronous render pass
      rerender(<TestHarness api={api} conceptId={FAKE_CONCEPT_B.id} onRender={(s) => renderStates.push(s)} />);

      const firstRenderAfterChange = renderStates[countBeforeChange];
      expect(firstRenderAfterChange).toEqual({ status: 'loading' });
      expect(screen.getByTestId('status')).toHaveTextContent('loading');

      await act(async () => {
        deferredB.resolve(FAKE_CONCEPT_B);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_B.title);
    });

    it('observes loading immediately during render on API adapter change for same concept ID', async () => {
      const deferred1 = createDeferred<GraphConceptDetail>();
      const deferred2 = createDeferred<GraphConceptDetail>();

      const api1 = { getConcept: vi.fn<GraphApi['getConcept']>(() => deferred1.promise) };
      const api2: Pick<GraphApi, 'getConcept'> = {
        getConcept: () => deferred2.promise,
      };

      const renderStates: ConceptDetailPaneState[] = [];
      const { rerender } = render(
        <TestHarness api={api1} conceptId={FAKE_CONCEPT_A.id} onRender={(s) => renderStates.push(s)} />,
      );

      await act(async () => {
        deferred1.resolve(FAKE_CONCEPT_A);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      const countBeforeChange = renderStates.length;

      rerender(<TestHarness api={api2} conceptId={FAKE_CONCEPT_A.id} onRender={(s) => renderStates.push(s)} />);

      const firstRenderAfterChange = renderStates[countBeforeChange];
      expect(firstRenderAfterChange).toEqual({ status: 'loading' });
      expect(screen.getByTestId('status')).toHaveTextContent('loading');
      expect(api1.getConcept.mock.calls[0][1]?.aborted).toBe(true);

      await act(async () => {
        deferred2.resolve(FAKE_CONCEPT_A);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
    });
  });

  describe('success, fixed current failure and sync throw', () => {
    it('transitions to ready with concept detail on successful resolution', async () => {
      const deferred = createDeferred<GraphConceptDetail>();
      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: () => deferred.promise,
      };

      render(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />);
      expect(screen.getByTestId('status')).toHaveTextContent('loading');

      await act(async () => {
        deferred.resolve(FAKE_CONCEPT_A);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_A.title);
    });

    it('transitions to fixed unavailable with zero diagnostic data on asynchronous rejection', async () => {
      const deferred = createDeferred<GraphConceptDetail>();
      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: () => deferred.promise,
      };

      let finalState: ConceptDetailPaneState | undefined;
      render(
        <TestHarness
          api={api}
          conceptId={FAKE_CONCEPT_A.id}
          onRender={(s) => {
            finalState = s;
          }}
        />,
      );

      await act(async () => {
        deferred.reject(new Error('Sensitive database credentials or network dump'));
      });

      expect(screen.getByTestId('status')).toHaveTextContent('unavailable');
      expect(finalState).toEqual({ status: 'unavailable' });
      expect(Object.keys(finalState ?? {})).toEqual(['status']);
    });

    it('transitions to fixed unavailable with zero diagnostic data on synchronous throw', async () => {
      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: () => {
          throw new TypeError('Synchronous failure during request preparation');
        },
      };

      let finalState: ConceptDetailPaneState | undefined;
      render(
        <TestHarness
          api={api}
          conceptId={FAKE_CONCEPT_A.id}
          onRender={(s) => {
            finalState = s;
          }}
        />,
      );

      await act(async () => {});

      expect(screen.getByTestId('status')).toHaveTextContent('unavailable');
      expect(finalState).toEqual({ status: 'unavailable' });
      expect(Object.keys(finalState ?? {})).toEqual(['status']);
    });
  });

  describe('A -> B -> A sequence and aborts', () => {
    it('never shows stale A when switching to B or back to A, and aborts previous signals', async () => {
      const deferredA1 = createDeferred<GraphConceptDetail>();
      const deferredB = createDeferred<GraphConceptDetail>();
      const deferredA2 = createDeferred<GraphConceptDetail>();

      const signals: Record<string, AbortSignal> = {};

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: (id, signal) => {
          if (signal) {
            if (id === FAKE_CONCEPT_A.id && !signals['A1']) {
              signals['A1'] = signal;
              return deferredA1.promise;
            }
            if (id === FAKE_CONCEPT_B.id) {
              signals['B'] = signal;
              return deferredB.promise;
            }
            if (id === FAKE_CONCEPT_A.id) {
              signals['A2'] = signal;
              return deferredA2.promise;
            }
          }
          return Promise.reject(new Error('unexpected'));
        },
      };

      const renderStates: ConceptDetailPaneState[] = [];
      const { rerender } = render(
        <TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} onRender={(s) => renderStates.push(s)} />,
      );

      expect(signals['A1']).toBeDefined();
      expect(signals['A1'].aborted).toBe(false);

      await act(async () => {
        deferredA1.resolve(FAKE_CONCEPT_A);
      });
      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_A.title);

      // Switch to B
      const markAfterA1 = renderStates.length;
      rerender(<TestHarness api={api} conceptId={FAKE_CONCEPT_B.id} onRender={(s) => renderStates.push(s)} />);

      expect(signals['A1'].aborted).toBe(true);
      expect(signals['B']).toBeDefined();
      expect(signals['B'].aborted).toBe(false);
      // Immediately loading during render, NOT ready with A
      expect(renderStates[markAfterA1]).toEqual({ status: 'loading' });

      await act(async () => {
        deferredB.resolve(FAKE_CONCEPT_B);
      });
      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_B.title);

      // Switch back to A
      const markAfterB = renderStates.length;
      rerender(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} onRender={(s) => renderStates.push(s)} />);

      expect(signals['B'].aborted).toBe(true);
      expect(signals['A2']).toBeDefined();
      expect(signals['A2'].aborted).toBe(false);
      expect(signals['A2']).not.toBe(signals['A1']);

      // Immediately loading during render, NOT ready with B or prior A
      expect(renderStates[markAfterB]).toEqual({ status: 'loading' });
      expect(screen.getByTestId('status')).toHaveTextContent('loading');

      await act(async () => {
        deferredA2.resolve(FAKE_CONCEPT_A);
      });
      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_A.title);
    });
  });

  describe('stale late resolve and stale late rejection isolation', () => {
    it('stale late resolve cannot overwrite current ready result', async () => {
      const deferredA = createDeferred<GraphConceptDetail>();
      const deferredB = createDeferred<GraphConceptDetail>();

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: (id) => (id === FAKE_CONCEPT_A.id ? deferredA.promise : deferredB.promise),
      };

      const { rerender } = render(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />);

      // Switch to B before A finishes
      rerender(<TestHarness api={api} conceptId={FAKE_CONCEPT_B.id} />);

      // B resolves first
      await act(async () => {
        deferredB.resolve(FAKE_CONCEPT_B);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_B.title);

      // A resolves late
      await act(async () => {
        deferredA.resolve(FAKE_CONCEPT_A);
      });

      // Must remain ready with B
      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_B.title);
    });

    it('stale late rejection cannot overwrite current ready result', async () => {
      const deferredA = createDeferred<GraphConceptDetail>();
      const deferredB = createDeferred<GraphConceptDetail>();

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: (id) => (id === FAKE_CONCEPT_A.id ? deferredA.promise : deferredB.promise),
      };

      const { rerender } = render(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />);

      rerender(<TestHarness api={api} conceptId={FAKE_CONCEPT_B.id} />);

      await act(async () => {
        deferredB.resolve(FAKE_CONCEPT_B);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_B.title);

      // A rejects late
      await act(async () => {
        deferredA.reject(new Error('Late network error'));
      });

      // Must remain ready with B
      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_B.title);
    });

    it('stale late resolve or rejection while subsequent request is loading does not clear loading state', async () => {
      const deferredA = createDeferred<GraphConceptDetail>();
      const deferredB = createDeferred<GraphConceptDetail>();

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: (id) => (id === FAKE_CONCEPT_A.id ? deferredA.promise : deferredB.promise),
      };

      const { rerender } = render(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />);

      rerender(<TestHarness api={api} conceptId={FAKE_CONCEPT_B.id} />);
      expect(screen.getByTestId('status')).toHaveTextContent('loading');

      // A resolves late while B is still loading
      await act(async () => {
        deferredA.resolve(FAKE_CONCEPT_A);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('loading');

      await act(async () => {
        deferredB.resolve(FAKE_CONCEPT_B);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_B.title);
    });

    it('ignores resolution when adapter ignores abort signal', async () => {
      let capturedSignal: AbortSignal | undefined;
      const deferred = createDeferred<GraphConceptDetail>();

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: (_id, signal) => {
          capturedSignal = signal;
          return deferred.promise;
        },
      };

      const { rerender } = render(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />);
      expect(capturedSignal?.aborted).toBe(false);

      // Clear selection
      rerender(<TestHarness api={api} conceptId={null} />);
      expect(capturedSignal?.aborted).toBe(true);
      expect(screen.getByTestId('status')).toHaveTextContent('unselected');

      // Adapter resolves despite signal being aborted
      await act(async () => {
        deferred.resolve(FAKE_CONCEPT_A);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('unselected');
    });
  });

  describe('clearing selection and unmount abort', () => {
    it('aborts active request and transitions immediately to unselected when selection is cleared', async () => {
      let capturedSignal: AbortSignal | undefined;
      const deferred = createDeferred<GraphConceptDetail>();

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: (_id, signal) => {
          capturedSignal = signal;
          return deferred.promise;
        },
      };

      const { rerender } = render(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />);
      expect(capturedSignal?.aborted).toBe(false);

      rerender(<TestHarness api={api} conceptId={null} />);
      expect(capturedSignal?.aborted).toBe(true);
      expect(screen.getByTestId('status')).toHaveTextContent('unselected');
    });

    it('aborts active request on component unmount without writing state or errors', async () => {
      let capturedSignal: AbortSignal | undefined;
      const deferred = createDeferred<GraphConceptDetail>();

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: (_id, signal) => {
          capturedSignal = signal;
          return deferred.promise;
        },
      };

      const { unmount } = render(<TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />);
      expect(capturedSignal?.aborted).toBe(false);

      unmount();
      expect(capturedSignal?.aborted).toBe(true);

      // Resolving after unmount should not cause warnings or state writes
      await act(async () => {
        deferred.resolve(FAKE_CONCEPT_A);
      });
    });
  });

  describe('same pair does not refetch across repeated renders', () => {
    it('maintains ready state and does not refetch when re-rendered with same api and conceptId', async () => {
      let callCount = 0;
      const deferred = createDeferred<GraphConceptDetail>();

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: () => {
          callCount += 1;
          return deferred.promise;
        },
      };

      function RerenderWrapper(): JSX.Element {
        const [, setTick] = useState(0);
        return (
          <div>
            <button type="button" onClick={() => setTick((t) => t + 1)}>
              tick
            </button>
            <TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />
          </div>
        );
      }

      render(<RerenderWrapper />);
      expect(callCount).toBe(1);

      await act(async () => {
        deferred.resolve(FAKE_CONCEPT_A);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(callCount).toBe(1);

      // Trigger 3 parent re-renders with the same api and conceptId
      const button = screen.getByRole('button', { name: 'tick' });
      act(() => {
        button.click();
      });
      act(() => {
        button.click();
      });
      act(() => {
        button.click();
      });

      expect(callCount).toBe(1);
      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_A.title);
    });
  });

  describe('StrictMode setup/cleanup/setup lifecycle', () => {
    it('ignores result of first discarded run under React.StrictMode and completes with second run', async () => {
      const calls: { id: string; signal: AbortSignal | undefined; deferred: Deferred<GraphConceptDetail> }[] = [];

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: (id, signal) => {
          const deferred = createDeferred<GraphConceptDetail>();
          calls.push({ id, signal, deferred });
          return deferred.promise;
        },
      };

      render(
        <React.StrictMode>
          <TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />
        </React.StrictMode>,
      );

      // StrictMode mounts, cleans up, and remounts: 2 calls to getConcept
      expect(calls).toHaveLength(2);
      expect(calls[0].signal?.aborted).toBe(true);
      expect(calls[1].signal?.aborted).toBe(false);

      // Resolve call 1's deferred promise: must be ignored because run 1 was cleaned up
      await act(async () => {
        calls[0].deferred.resolve(FAKE_CONCEPT_A);
      });

      // Still loading
      expect(screen.getByTestId('status')).toHaveTextContent('loading');

      // Resolve call 2's deferred promise: accepted
      await act(async () => {
        calls[1].deferred.resolve(FAKE_CONCEPT_B);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_B.title);
    });

    it('ignores a synchronous failure from the discarded StrictMode run', async () => {
      const current = createDeferred<GraphConceptDetail>();
      const api = {
        getConcept: vi.fn<GraphApi['getConcept']>()
          .mockImplementationOnce(() => { throw new Error('Discarded setup'); })
          .mockReturnValueOnce(current.promise),
      };
      const renderStates: ConceptDetailPaneState[] = [];
      render(
        <React.StrictMode>
          <TestHarness
            api={api}
            conceptId={FAKE_CONCEPT_A.id}
            onRender={(state) => renderStates.push(state)}
          />
        </React.StrictMode>,
      );
      expect(api.getConcept).toHaveBeenCalledTimes(2);
      await act(async () => {});
      expect(screen.getByTestId('status')).toHaveTextContent('loading');
      expect(renderStates.every(({ status }) => status === 'loading')).toBe(true);

      await act(async () => { current.resolve(FAKE_CONCEPT_A); });
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_A.title);
    });

    it('ignores rejection of first discarded run under React.StrictMode', async () => {
      const calls: { id: string; signal: AbortSignal | undefined; deferred: Deferred<GraphConceptDetail> }[] = [];

      const api: Pick<GraphApi, 'getConcept'> = {
        getConcept: (id, signal) => {
          const deferred = createDeferred<GraphConceptDetail>();
          calls.push({ id, signal, deferred });
          return deferred.promise;
        },
      };

      render(
        <React.StrictMode>
          <TestHarness api={api} conceptId={FAKE_CONCEPT_A.id} />
        </React.StrictMode>,
      );

      expect(calls).toHaveLength(2);

      // Reject call 1: must be ignored and not switch to unavailable
      await act(async () => {
        calls[0].deferred.reject(new Error('Discarded run failure'));
      });

      expect(screen.getByTestId('status')).toHaveTextContent('loading');

      // Resolve call 2
      await act(async () => {
        calls[1].deferred.resolve(FAKE_CONCEPT_A);
      });

      expect(screen.getByTestId('status')).toHaveTextContent('ready');
      expect(screen.getByTestId('title')).toHaveTextContent(FAKE_CONCEPT_A.title);
    });
  });
});
