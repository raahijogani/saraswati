import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, act } from '@testing-library/react';
import {
  WidgetSandbox,
  validateWidgetPayload,
  validateWidgetMessage,
  sanitizeSandboxAttribute,
  generateSandboxCsp,
  generateSandboxDoc,
  isSafeUrl,
  isSafeText,
  containsActiveHtml,
  containsUnsafeCss,
  deepFreeze,
  FIXED_WIDGET_ERROR_MESSAGE,
  FIXED_WIDGET_RUNTIME_ERROR_MESSAGE,
  WIDGET_LIMITS,
  type WidgetPayload,
} from './WidgetSandbox';

describe('WidgetSandbox Security Primitive', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  const baseDemoWidget: WidgetPayload = {
    id: 'demo-counter-1',
    type: 'counter',
    title: 'Kinetic Energy Simulator',
    description: 'Adjust mass to observe kinetic energy scale.',
    prompt: 'How does doubling mass affect energy?',
    config: {
      initialValue: 10,
      min: 0,
      max: 100,
      step: 5,
      unit: 'kg',
    },
    interactive: true,
  };

  describe('Validation & Schema Boundary (validateWidgetPayload)', () => {
    it('defines strict constant bounds in WIDGET_LIMITS', () => {
      expect(WIDGET_LIMITS.MAX_TITLE_LENGTH).toBe(120);
      expect(WIDGET_LIMITS.MAX_HTML_LENGTH).toBe(10000);
      expect(WIDGET_LIMITS.MAX_CSS_LENGTH).toBe(5000);
      expect(WIDGET_LIMITS.MAX_HEIGHT).toBe(2000);
      expect(WIDGET_LIMITS.MIN_HEIGHT).toBe(50);
    });

    it('accepts a valid counter payload and produces deep-frozen output', () => {
      const result = validateWidgetPayload(baseDemoWidget);
      expect(result.isValid).toBe(true);
      if (result.isValid) {
        expect(result.payload.id).toBe('demo-counter-1');
        expect(result.payload.type).toBe('counter');
        expect(result.payload.title).toBe('Kinetic Energy Simulator');
        expect(result.payload.config?.unit).toBe('kg');
        expect(Object.isFrozen(result.payload)).toBe(true);
        expect(Object.isFrozen(result.payload.config)).toBe(true);
      }
    });

    it('accepts valid stepper, flashcard, and static widget payloads', () => {
      const stepper: WidgetPayload = {
        id: 'stepper-1',
        type: 'stepper',
        title: 'Proof Steps',
        config: { totalSteps: 4, labels: ['Step 1', 'Step 2', 'Step 3', 'Step 4'] },
      };
      expect(validateWidgetPayload(stepper).isValid).toBe(true);

      const flashcard: WidgetPayload = {
        id: 'quiz-1',
        type: 'quiz',
        title: 'Newtonian Laws',
        config: { options: ['First', 'Second', 'Third'] },
      };
      expect(validateWidgetPayload(flashcard).isValid).toBe(true);

      const staticWidget: WidgetPayload = {
        id: 'static-doc',
        type: 'static',
        title: 'Reference Equations',
        html: '<p>F = ma</p>',
      };
      const staticResult = validateWidgetPayload(staticWidget);
      expect(staticResult.isValid).toBe(true);
      if (staticResult.isValid) {
        expect(staticResult.payload.interactive).toBe(false);
      }
    });

    it('rejects null, non-objects, and arrays', () => {
      expect(validateWidgetPayload(null).isValid).toBe(false);
      expect(validateWidgetPayload(undefined).isValid).toBe(false);
      expect(validateWidgetPayload('invalid').isValid).toBe(false);
      expect(validateWidgetPayload(12345).isValid).toBe(false);
      expect(validateWidgetPayload([baseDemoWidget]).isValid).toBe(false);
    });

    it('rejects prototype pollution attempts', () => {
      const polluted = JSON.parse('{"id": "hack", "type": "counter", "title": "Test", "__proto__": {"polluted": true}}');
      expect(validateWidgetPayload(polluted).isValid).toBe(false);
    });

    it('rejects payloads containing sensitive credentials or learner private data', () => {
      const withToken = { ...baseDemoWidget, token: 'secret-token-123' };
      expect(validateWidgetPayload(withToken).isValid).toBe(false);

      const withLearnerId = { ...baseDemoWidget, learnerId: 'learner-999' };
      expect(validateWidgetPayload(withLearnerId).isValid).toBe(false);

      const withUserId = { ...baseDemoWidget, userId: 'user-456' };
      expect(validateWidgetPayload(withUserId).isValid).toBe(false);

      const withEmail = { ...baseDemoWidget, email: 'student@example.edu' };
      expect(validateWidgetPayload(withEmail).isValid).toBe(false);

      const withPassword = { ...baseDemoWidget, password: 'pw' };
      expect(validateWidgetPayload(withPassword).isValid).toBe(false);

      const withNestedSecret = {
        ...baseDemoWidget,
        config: { ...baseDemoWidget.config, apiKey: 'secret-key' },
      };
      expect(validateWidgetPayload(withNestedSecret).isValid).toBe(false);
    });

    it('rejects invalid or unsafe id values', () => {
      expect(validateWidgetPayload({ ...baseDemoWidget, id: '' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, id: 'has space' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, id: '<script>' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, id: 'a'.repeat(65) }).isValid).toBe(false);
    });

    it('rejects missing, oversized, or unsafe titles', () => {
      expect(validateWidgetPayload({ ...baseDemoWidget, title: '' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, title: 'a'.repeat(121) }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, title: '<script>alert(1)</script>' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, title: 'Title with null \u0000 byte' }).isValid).toBe(false);
    });

    it('rejects active HTML and executable scripts in html property', () => {
      expect(validateWidgetPayload({ ...baseDemoWidget, html: '<script>alert(1)</script>' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, html: '<iframe src="evil.com"></iframe>' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, html: '<form action="http://evil.com"></form>' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, html: '<div onload="hack()">' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, html: '<a href="javascript:void(0)">Click</a>' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, html: 'a'.repeat(10001) }).isValid).toBe(false);
    });

    it('rejects unsafe CSS with external imports, URLs, or expressions', () => {
      expect(validateWidgetPayload({ ...baseDemoWidget, css: 'body { background: url("http://evil.com/bg.png"); }' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, css: '@import "http://evil.com/style.css";' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, css: 'div { width: expression(alert(1)); }' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, css: 'body { -moz-binding: url("x"); }' }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, css: 'a'.repeat(5001) }).isValid).toBe(false);
    });

    it('rejects invalid initialState properties', () => {
      const withFunc = { ...baseDemoWidget, initialState: { fn: () => {} } };
      expect(validateWidgetPayload(withFunc).isValid).toBe(false);

      const withSecretInState = { ...baseDemoWidget, initialState: { bearer_token: 'xyz' } };
      expect(validateWidgetPayload(withSecretInState).isValid).toBe(false);

      const withNestedObj = { ...baseDemoWidget, initialState: { nested: { val: 1 } } };
      expect(validateWidgetPayload(withNestedObj).isValid).toBe(false);
    });

    it('rejects invalid dimensions', () => {
      expect(validateWidgetPayload({ ...baseDemoWidget, width: -100 }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, width: 999999 }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, height: 10 }).isValid).toBe(false);
      expect(validateWidgetPayload({ ...baseDemoWidget, width: 'calc(100% - 10px); evil' }).isValid).toBe(false);
    });
  });

  describe('Security Helpers & Sanitizers', () => {
    describe('isSafeUrl', () => {
      it('accepts safe https, http, relative URLs, and hashes', () => {
        expect(isSafeUrl('https://example.com/docs')).toBe(true);
        expect(isSafeUrl('http://localhost:8080/data')).toBe(true);
        expect(isSafeUrl('/api/v1/concepts')).toBe(true);
        expect(isSafeUrl('#section-2')).toBe(true);
      });

      it('rejects javascript:, data:, vbscript:, and protocol-relative URLs', () => {
        expect(isSafeUrl('javascript:alert(1)')).toBe(false);
        expect(isSafeUrl('javascript:void(0)')).toBe(false);
        expect(isSafeUrl('data:text/html,<script>alert(1)</script>')).toBe(false);
        expect(isSafeUrl('vbscript:msgbox("x")')).toBe(false);
        expect(isSafeUrl('//evil.com/payload')).toBe(false);
        expect(isSafeUrl('')).toBe(false);
        expect(isSafeUrl('https://example.com/\u0000test')).toBe(false);
      });
    });

    describe('isSafeText & Active Content Checks', () => {
      it('validates safe text and rejects control characters', () => {
        expect(isSafeText('Kinetic energy is 1/2 mv^2.')).toBe(true);
        expect(isSafeText('Hello \u0000 World')).toBe(false);
        expect(isSafeText('Bell \u0007 sound')).toBe(false);
      });

      it('detects active HTML markup', () => {
        expect(containsActiveHtml('<script>alert(1)</script>')).toBe(true);
        expect(containsActiveHtml('<img src="x" onerror="evil()">')).toBe(true);
        expect(containsActiveHtml('window.location = "evil"')).toBe(true);
        expect(containsActiveHtml('Standard pedagogical text without HTML.')).toBe(false);
      });

      it('detects unsafe CSS constructs', () => {
        expect(containsUnsafeCss('url(http://evil.com)')).toBe(true);
        expect(containsUnsafeCss('@import "evil.css";')).toBe(true);
        expect(containsUnsafeCss('color: #ff9e64; font-size: 14px;')).toBe(false);
      });
    });

    describe('sanitizeSandboxAttribute', () => {
      it('defaults to allow-scripts for interactive demos', () => {
        expect(sanitizeSandboxAttribute(undefined, true)).toBe('allow-scripts');
      });

      it('returns empty string for passive widgets', () => {
        expect(sanitizeSandboxAttribute('allow-scripts', false)).toBe('');
        expect(sanitizeSandboxAttribute(undefined, false)).toBe('');
      });

      it('strictly removes forbidden tokens from sandbox attribute', () => {
        const dangerous = 'allow-scripts allow-same-origin allow-forms allow-top-navigation allow-popups';
        const sanitized = sanitizeSandboxAttribute(dangerous, true);
        expect(sanitized).toBe('allow-scripts');
        expect(sanitized).not.toContain('allow-same-origin');
        expect(sanitized).not.toContain('allow-forms');
        expect(sanitized).not.toContain('allow-top-navigation');
        expect(sanitized).not.toContain('allow-popups');
      });
    });

    describe('generateSandboxCsp', () => {
      it('generates airtight CSP containing restrictive directives', () => {
        const csp = generateSandboxCsp({ allowScripts: true });
        expect(csp).toContain("default-src 'none'");
        expect(csp).toContain("connect-src 'none'");
        expect(csp).toContain("img-src 'none'");
        expect(csp).toContain("font-src 'none'");
        expect(csp).toContain("media-src 'none'");
        expect(csp).toContain("frame-src 'none'");
        expect(csp).toContain("child-src 'none'");
        expect(csp).toContain("object-src 'none'");
        expect(csp).toContain("form-action 'none'");
        expect(csp).toContain("base-uri 'none'");
        expect(csp).toContain("script-src 'unsafe-inline'");
        expect(csp).toContain("style-src 'unsafe-inline'");
      });

      it('sets script-src none for passive widgets without scripts', () => {
        const csp = generateSandboxCsp({ allowScripts: false });
        expect(csp).toContain("script-src 'none'");
        expect(csp).not.toContain("script-src 'unsafe-inline'");
      });
    });

    describe('generateSandboxDoc', () => {
      it('creates static document with CSP and defense-in-depth API poisons', () => {
        const validation = validateWidgetPayload(baseDemoWidget);
        expect(validation.isValid).toBe(true);
        if (!validation.isValid) return;

        const doc = generateSandboxDoc(validation.payload, { allowScripts: true });
        expect(doc).toContain('<!DOCTYPE html>');
        expect(doc).toContain('<meta http-equiv="Content-Security-Policy"');
        expect(doc).toContain("connect-src 'none'");
        expect(doc).toContain('localStorage');
        expect(doc).toContain('sessionStorage');
        expect(doc).toContain('indexedDB');
        expect(doc).toContain('window.fetch = function()');
        expect(doc).toContain('window.XMLHttpRequest = function()');
        expect(doc).toContain('window.open = function()');
        expect(doc).toContain('Kinetic Energy Simulator');
      });

      it('escapes dynamic strings inside document template', () => {
        const validation = validateWidgetPayload({
          id: 'escape-test',
          type: 'static',
          title: 'Special & Characters < > " \' Title',
          description: 'Quotes " and \' and &',
        });
        expect(validation.isValid).toBe(true);
        if (!validation.isValid) return;

        const doc = generateSandboxDoc(validation.payload, { allowScripts: false });
        expect(doc).toContain('Special &amp; Characters &lt; &gt; &quot; &#39; Title');
        expect(doc).not.toContain('<script');
      });
    });

    describe('validateWidgetMessage', () => {
      it('validates WIDGET_READY message', () => {
        const msg = validateWidgetMessage(
          { type: 'WIDGET_READY', widgetId: 'demo-1', timestamp: 1700000000 },
          'demo-1'
        );
        expect(msg).toEqual({
          type: 'WIDGET_READY',
          widgetId: 'demo-1',
          timestamp: 1700000000,
        });
      });

      it('validates approved WIDGET_EVENT messages and rejects unapproved events', () => {
        const stepMsg = validateWidgetMessage(
          { type: 'WIDGET_EVENT', widgetId: 'demo-1', event: 'step', value: 15 },
          'demo-1'
        );
        expect(stepMsg).not.toBeNull();
        expect(stepMsg?.type).toBe('WIDGET_EVENT');

        const unapprovedMsg = validateWidgetMessage(
          { type: 'WIDGET_EVENT', widgetId: 'demo-1', event: 'eval', value: 'bad()' },
          'demo-1'
        );
        expect(unapprovedMsg).toBeNull();
      });

      it('validates WIDGET_RESIZE and bounds height/width', () => {
        const resize = validateWidgetMessage(
          { type: 'WIDGET_RESIZE', widgetId: 'demo-1', height: 450, width: 600 },
          'demo-1'
        );
        expect(resize).toEqual({
          type: 'WIDGET_RESIZE',
          widgetId: 'demo-1',
          height: 450,
          width: 600,
        });

        // Negative height rejected
        expect(
          validateWidgetMessage(
            { type: 'WIDGET_RESIZE', widgetId: 'demo-1', height: -20 },
            'demo-1'
          )
        ).toBeNull();
      });

      it('redacts WIDGET_ERROR message to fixed safe constant string', () => {
        const errorMsg = validateWidgetMessage(
          {
            type: 'WIDGET_ERROR',
            widgetId: 'demo-1',
            message: 'Internal DB stack trace leaked: secret-learner-record-12345',
          },
          'demo-1'
        );
        expect(errorMsg).toEqual({
          type: 'WIDGET_ERROR',
          widgetId: 'demo-1',
          message: FIXED_WIDGET_RUNTIME_ERROR_MESSAGE,
        });
        if (errorMsg?.type === 'WIDGET_ERROR') {
          expect(errorMsg.message).not.toContain('secret-learner-record');
        }
      });

      it('rejects messages with mismatched widgetId or sensitive keys', () => {
        expect(
          validateWidgetMessage(
            { type: 'WIDGET_READY', widgetId: 'other-widget' },
            'demo-1'
          )
        ).toBeNull();

        expect(
          validateWidgetMessage(
            { type: 'WIDGET_READY', widgetId: 'demo-1', token: 'stolen-token' },
            'demo-1'
          )
        ).toBeNull();
      });
    });
  });

  describe('Component Rendering & Security Invariants', () => {
    it('renders valid widget inside iframe with strict sandbox and srcDoc', () => {
      const { container } = render(<WidgetSandbox widget={baseDemoWidget} />);

      const region = screen.getByRole('region', { name: 'Kinetic Energy Simulator' });
      expect(region).toBeInTheDocument();
      expect(region).toHaveAttribute('data-widget-id', 'demo-counter-1');
      expect(region).toHaveAttribute('data-widget-type', 'counter');

      const iframe = container.querySelector('iframe');
      expect(iframe).toBeInTheDocument();
      expect(iframe).toHaveAttribute('title', 'Kinetic Energy Simulator');
      expect(iframe).toHaveAttribute('sandbox', 'allow-scripts');
      expect(iframe?.getAttribute('sandbox')).not.toContain('allow-same-origin');
      expect(iframe?.getAttribute('sandbox')).not.toContain('allow-top-navigation');
      expect(iframe?.getAttribute('sandbox')).not.toContain('allow-forms');
      expect(iframe?.getAttribute('srcDoc')).toContain('Kinetic Energy Simulator');
      expect(iframe?.getAttribute('srcDoc')).toContain("connect-src 'none'");
    });

    it('renders passive widget with sandbox="" completely blocking scripts', () => {
      const passiveWidget: WidgetPayload = {
        id: 'passive-1',
        type: 'static',
        title: 'Passive Concept Overview',
        html: '<p>Static explanation text.</p>',
      };

      const { container } = render(<WidgetSandbox widget={passiveWidget} />);
      const iframe = container.querySelector('iframe');
      expect(iframe).toBeInTheDocument();
      expect(iframe).toHaveAttribute('sandbox', '');
      expect(iframe?.getAttribute('srcDoc')).toContain("script-src 'none'");
      expect(iframe?.getAttribute('srcDoc')).not.toContain('<script');
    });

    it('renders sanitized fallback error UI on invalid payload without leaking raw input', () => {
      const invalidWidget = {
        id: 'bad-widget',
        type: 'counter',
        title: '<script>alert("xss")</script>',
        learnerId: 'confidential-learner-12345',
      } as unknown as WidgetPayload;

      render(<WidgetSandbox widget={invalidWidget} />);

      const errorRegion = screen.getByTestId('widget-sandbox-error');
      expect(errorRegion).toBeInTheDocument();
      expect(screen.getByText(FIXED_WIDGET_ERROR_MESSAGE)).toBeInTheDocument();
      expect(screen.queryByText(/confidential-learner/)).not.toBeInTheDocument();
      expect(screen.queryByText(/<script>/)).not.toBeInTheDocument();
    });

    it('preserves immutable boundary when caller mutates the input payload', () => {
      const mutablePayload: WidgetPayload = {
        id: 'immutable-test',
        type: 'counter',
        title: 'Original Title',
        config: { initialValue: 0 },
      };

      const { container } = render(<WidgetSandbox widget={mutablePayload} />);
      const iframeBefore = container.querySelector('iframe');
      const srcDocBefore = iframeBefore?.getAttribute('srcDoc');

      // Attempt mutating caller's object
      try {
        (mutablePayload as any).title = 'Mutated Title';
        (mutablePayload.config as any).initialValue = 999;
      } catch {
        // May throw in strict mode
      }

      // Re-query: internal rendered srcDoc must be unaffected
      const iframeAfter = container.querySelector('iframe');
      expect(iframeAfter?.getAttribute('srcDoc')).toBe(srcDocBefore);
      expect(iframeAfter?.getAttribute('srcDoc')).toContain('Original Title');
      expect(iframeAfter?.getAttribute('srcDoc')).not.toContain('Mutated Title');
    });
  });

  describe('PostMessage Source & Origin Binding', () => {
    it('processes approved WIDGET_READY and WIDGET_EVENT messages from the sandboxed iframe', () => {
      const onReady = vi.fn();
      const onEvent = vi.fn();

      const { container } = render(
        <WidgetSandbox
          widget={baseDemoWidget}
          onReady={onReady}
          onEvent={onEvent}
        />
      );

      const iframe = container.querySelector('iframe')!;
      expect(iframe).toBeInTheDocument();

      // Dispatch approved WIDGET_READY message from the iframe's contentWindow with null origin
      window.dispatchEvent(
        new MessageEvent('message', {
          source: iframe.contentWindow,
          origin: 'null',
          data: {
            type: 'WIDGET_READY',
            widgetId: baseDemoWidget.id,
            timestamp: 1700000000,
          },
        })
      );

      expect(onReady).toHaveBeenCalledTimes(1);
      expect(onReady).toHaveBeenCalledWith({
        type: 'WIDGET_READY',
        widgetId: baseDemoWidget.id,
        timestamp: 1700000000,
      });

      // Dispatch approved WIDGET_EVENT message
      window.dispatchEvent(
        new MessageEvent('message', {
          source: iframe.contentWindow,
          origin: 'null',
          data: {
            type: 'WIDGET_EVENT',
            widgetId: baseDemoWidget.id,
            event: 'step',
            value: 15,
          },
        })
      );

      expect(onEvent).toHaveBeenCalledTimes(1);
      expect(onEvent).toHaveBeenCalledWith({
        type: 'WIDGET_EVENT',
        widgetId: baseDemoWidget.id,
        event: 'step',
        value: 15,
        payload: undefined,
      });
    });

    it('rejects messages originating from a different window or source', () => {
      const onEvent = vi.fn();
      render(<WidgetSandbox widget={baseDemoWidget} onEvent={onEvent} />);

      // Dispatch message from parent window instead of iframe.contentWindow
      window.dispatchEvent(
        new MessageEvent('message', {
          source: window,
          origin: 'null',
          data: {
            type: 'WIDGET_EVENT',
            widgetId: baseDemoWidget.id,
            event: 'step',
            value: 20,
          },
        })
      );

      expect(onEvent).not.toHaveBeenCalled();
    });

    it('rejects messages from unauthorized origins', () => {
      const onEvent = vi.fn();
      const { container } = render(<WidgetSandbox widget={baseDemoWidget} onEvent={onEvent} />);
      const iframe = container.querySelector('iframe')!;

      // Dispatch message with an attacker origin
      window.dispatchEvent(
        new MessageEvent('message', {
          source: iframe.contentWindow,
          origin: 'https://attacker.evil.com',
          data: {
            type: 'WIDGET_EVENT',
            widgetId: baseDemoWidget.id,
            event: 'step',
            value: 20,
          },
        })
      );

      expect(onEvent).not.toHaveBeenCalled();
    });

    it('rejects wildcard origin configuration', () => {
      const onEvent = vi.fn();
      const { container } = render(
        <WidgetSandbox
          widget={baseDemoWidget}
          allowedOrigins={['*']}
          onEvent={onEvent}
        />
      );
      const iframe = container.querySelector('iframe')!;

      window.dispatchEvent(
        new MessageEvent('message', {
          source: iframe.contentWindow,
          origin: '*',
          data: {
            type: 'WIDGET_EVENT',
            widgetId: baseDemoWidget.id,
            event: 'step',
            value: 20,
          },
        })
      );

      expect(onEvent).not.toHaveBeenCalled();
    });

    it('updates iframe height on valid WIDGET_RESIZE and calls onResize', () => {
      const onResize = vi.fn();
      const { container } = render(
        <WidgetSandbox widget={baseDemoWidget} onResize={onResize} />
      );
      const iframe = container.querySelector('iframe')!;

      act(() => {
        window.dispatchEvent(
          new MessageEvent('message', {
            source: iframe.contentWindow,
            origin: 'null',
            data: {
              type: 'WIDGET_RESIZE',
              widgetId: baseDemoWidget.id,
              height: 480,
            },
          })
        );
      });

      expect(onResize).toHaveBeenCalledWith({
        type: 'WIDGET_RESIZE',
        widgetId: baseDemoWidget.id,
        height: 480,
        width: undefined,
      });
      expect(iframe.style.height).toBe('480px');
    });

    it('redacts internal error messages and invokes onError with sanitized message', () => {
      const onError = vi.fn();
      const { container } = render(
        <WidgetSandbox widget={baseDemoWidget} onError={onError} />
      );
      const iframe = container.querySelector('iframe')!;

      window.dispatchEvent(
        new MessageEvent('message', {
          source: iframe.contentWindow,
          origin: 'null',
          data: {
            type: 'WIDGET_ERROR',
            widgetId: baseDemoWidget.id,
            message: 'Critical error: /etc/passwd leaked',
          },
        })
      );

      expect(onError).toHaveBeenCalledWith({
        type: 'WIDGET_ERROR',
        widgetId: baseDemoWidget.id,
        message: FIXED_WIDGET_RUNTIME_ERROR_MESSAGE,
      });
      expect(onError).not.toHaveBeenCalledWith(
        expect.objectContaining({ message: expect.stringContaining('/etc/passwd') })
      );
    });

    it('ignores stale messages for previous widgets after widget prop changes', () => {
      const onEvent = vi.fn();
      const { container, rerender } = render(
        <WidgetSandbox widget={baseDemoWidget} onEvent={onEvent} />
      );
      const iframe = container.querySelector('iframe')!;

      const newWidget: WidgetPayload = {
        ...baseDemoWidget,
        id: 'new-widget-2',
        title: 'New Simulator',
      };

      rerender(<WidgetSandbox widget={newWidget} onEvent={onEvent} />);

      // Dispatch message referencing old widget id
      window.dispatchEvent(
        new MessageEvent('message', {
          source: iframe.contentWindow,
          origin: 'null',
          data: {
            type: 'WIDGET_EVENT',
            widgetId: baseDemoWidget.id, // stale id
            event: 'step',
            value: 99,
          },
        })
      );

      expect(onEvent).not.toHaveBeenCalled();
    });
  });

  describe('Cleanup & Teardown Lifecycle', () => {
    it('removes window message event listener on unmount', () => {
      const removeSpy = vi.spyOn(window, 'removeEventListener');
      const { unmount } = render(<WidgetSandbox widget={baseDemoWidget} />);

      unmount();
      expect(removeSpy).toHaveBeenCalledWith('message', expect.any(Function));
    });

    it('does not trigger callbacks or errors when messages arrive after unmount', () => {
      const onEvent = vi.fn();
      const { container, unmount } = render(
        <WidgetSandbox widget={baseDemoWidget} onEvent={onEvent} />
      );
      const iframe = container.querySelector('iframe')!;

      unmount();

      window.dispatchEvent(
        new MessageEvent('message', {
          source: iframe.contentWindow,
          origin: 'null',
          data: {
            type: 'WIDGET_EVENT',
            widgetId: baseDemoWidget.id,
            event: 'step',
            value: 10,
          },
        })
      );

      expect(onEvent).not.toHaveBeenCalled();
    });
  });

  describe('Security Penetration & Denial Verification', () => {
    describe('Parent DOM Denial Attempts', () => {
      it('never injects generated markup into the parent document DOM', () => {
        const payloadWithHtml: WidgetPayload = {
          id: 'dom-test-1',
          type: 'demo',
          title: 'DOM Isolation Test',
          html: '<div id="child-only-element">Isolated Content</div>',
        };

        const { container } = render(<WidgetSandbox widget={payloadWithHtml} />);

        // The parent DOM must NOT contain child-only-element outside the iframe srcDoc
        expect(container.querySelector('#child-only-element')).toBeNull();
        expect(document.getElementById('child-only-element')).toBeNull();

        // The iframe srcDoc alone contains the markup
        const iframe = container.querySelector('iframe')!;
        expect(iframe.getAttribute('srcDoc')).toContain('child-only-element');
      });

      it('drops and ignores messages attempting code evaluation or parent DOM modification', () => {
        const onEvent = vi.fn();
        const { container } = render(<WidgetSandbox widget={baseDemoWidget} onEvent={onEvent} />);
        const iframe = container.querySelector('iframe')!;

        window.dispatchEvent(
          new MessageEvent('message', {
            source: iframe.contentWindow,
            origin: 'null',
            data: {
              type: 'EVAL',
              code: 'window.parent.document.body.innerHTML = "hacked"',
            },
          })
        );

        expect(onEvent).not.toHaveBeenCalled();
        expect(document.body.innerHTML).not.toContain('hacked');
      });
    });

    describe('Storage Denial Attempts', () => {
      it('iframe sandbox excludes allow-same-origin ensuring origin isolation for storage', () => {
        const { container } = render(<WidgetSandbox widget={baseDemoWidget} />);
        const iframe = container.querySelector('iframe')!;

        const sandboxAttr = iframe.getAttribute('sandbox') || '';
        const tokens = sandboxAttr.split(/\s+/);
        expect(tokens).not.toContain('allow-same-origin');
      });

      it('document template contains defensive poisons for localStorage, sessionStorage, and indexedDB', () => {
        const validation = validateWidgetPayload(baseDemoWidget);
        expect(validation.isValid).toBe(true);
        if (!validation.isValid) return;

        const doc = generateSandboxDoc(validation.payload, { allowScripts: true });
        expect(doc).toContain("Object.defineProperty(window, 'localStorage'");
        expect(doc).toContain("Object.defineProperty(window, 'sessionStorage'");
        expect(doc).toContain("Object.defineProperty(window, 'indexedDB'");
        expect(doc).toContain('Storage access denied');
      });

      it('rejects payloads attempting to pass cookies, sessions, or credentials', () => {
        const cookiePayload = { ...baseDemoWidget, cookie: 'session=secret' };
        expect(validateWidgetPayload(cookiePayload).isValid).toBe(false);

        const sessionPayload = { ...baseDemoWidget, sessionId: 'sess-abc' };
        expect(validateWidgetPayload(sessionPayload).isValid).toBe(false);
      });
    });

    describe('Network Denial Attempts', () => {
      it('enforces connect-src none and default-src none in CSP to block all outbound network calls', () => {
        const validation = validateWidgetPayload(baseDemoWidget);
        expect(validation.isValid).toBe(true);
        if (!validation.isValid) return;

        const doc = generateSandboxDoc(validation.payload, { allowScripts: true });
        expect(doc).toContain("default-src 'none'");
        expect(doc).toContain("connect-src 'none'");
        expect(doc).toContain("img-src 'none'");
        expect(doc).toContain("form-action 'none'");
        expect(doc).toContain("frame-src 'none'");
      });

      it('document template poisons fetch, XMLHttpRequest, and WebSocket APIs', () => {
        const validation = validateWidgetPayload(baseDemoWidget);
        expect(validation.isValid).toBe(true);
        if (!validation.isValid) return;

        const doc = generateSandboxDoc(validation.payload, { allowScripts: true });
        expect(doc).toContain("window.fetch = function()");
        expect(doc).toContain("window.XMLHttpRequest = function()");
        expect(doc).toContain("window.WebSocket = function()");
        expect(doc).toContain('Network access denied');
      });
    });

    describe('Unsafe Navigation & Top-Frame Hijacking Denial', () => {
      it('iframe sandbox strictly excludes top-navigation and popup capabilities', () => {
        const { container } = render(<WidgetSandbox widget={baseDemoWidget} />);
        const iframe = container.querySelector('iframe')!;

        const sandboxAttr = iframe.getAttribute('sandbox') || '';
        expect(sandboxAttr).not.toContain('allow-top-navigation');
        expect(sandboxAttr).not.toContain('allow-popups');
        expect(sandboxAttr).not.toContain('allow-forms');
      });

      it('document template neutralizes window.open', () => {
        const validation = validateWidgetPayload(baseDemoWidget);
        expect(validation.isValid).toBe(true);
        if (!validation.isValid) return;

        const doc = generateSandboxDoc(validation.payload, { allowScripts: true });
        expect(doc).toContain("window.open = function() { return null; }");
      });
    });

    describe('Immutable Input Guarantees', () => {
      it('deepFreeze prevents modifications to payload hierarchy', () => {
        const obj = {
          id: 'test',
          nested: {
            field: 'val',
            list: [1, 2, 3],
          },
        };

        const frozen = deepFreeze(obj);
        expect(Object.isFrozen(frozen)).toBe(true);
        expect(Object.isFrozen(frozen.nested)).toBe(true);
        expect(Object.isFrozen(frozen.nested.list)).toBe(true);

        expect(() => {
          (frozen.nested as any).field = 'changed';
        }).toThrow();
      });
    });
  });
});
