import React, { useMemo, useRef, useState, useEffect } from 'react';
import { TOKENS } from '../tokens';

/**
 * Strict bounds for widget fields, lengths, counts, and dimensions.
 */
export const WIDGET_LIMITS = {
  MAX_ID_LENGTH: 64,
  MAX_TITLE_LENGTH: 120,
  MAX_DESCRIPTION_LENGTH: 500,
  MAX_PROMPT_LENGTH: 1000,
  MAX_HTML_LENGTH: 10000,
  MAX_CSS_LENGTH: 5000,
  MAX_OPTIONS_COUNT: 10,
  MAX_OPTION_LABEL_LENGTH: 100,
  MAX_STATE_KEYS: 20,
  MAX_STATE_VALUE_LENGTH: 200,
  MIN_HEIGHT: 50,
  MAX_HEIGHT: 2000,
  MIN_WIDTH: 50,
  MAX_WIDTH: 2000,
  MAX_MESSAGE_PAYLOAD_KEYS: 10,
} as const;

/**
 * Fixed sanitized error message rendered on invalid or unsafe widget payloads.
 * Strictly prevents reflection of untrusted strings or sensitive learner data.
 */
export const FIXED_WIDGET_ERROR_MESSAGE =
  'Unable to render widget: Invalid or unsafe widget specification.';

/**
 * Fixed sanitized error message returned for runtime errors within the sandbox.
 */
export const FIXED_WIDGET_RUNTIME_ERROR_MESSAGE =
  'Widget encountered an internal execution error.';

/**
 * Approved widget types for educational widgets.
 */
export const APPROVED_WIDGET_TYPES = new Set<string>([
  'demo',
  'counter',
  'stepper',
  'flashcard',
  'quiz',
  'static',
]);

/**
 * Approved interaction events that may be sent from the sandbox to the parent.
 */
export const APPROVED_DEMO_EVENTS = new Set<string>([
  'click',
  'step',
  'change',
  'answer',
  'reset',
]);

/**
 * Sandbox tokens that must NEVER be present in the iframe sandbox attribute.
 * Same-origin, top-navigation, forms, popups, modals, and downloads are strictly forbidden.
 */
export const FORBIDDEN_SANDBOX_TOKENS = new Set<string>([
  'allow-same-origin',
  'allow-forms',
  'allow-top-navigation',
  'allow-top-navigation-by-user-activation',
  'allow-top-navigation-to-custom-protocols',
  'allow-popups',
  'allow-popups-to-escape-sandbox',
  'allow-modals',
  'allow-pointer-lock',
  'allow-downloads',
  'allow-storage-access-by-user-activation',
  'allow-orientation-lock',
  'allow-presentation',
]);

/**
 * Forbidden keys that indicate sensitive credentials, secrets, or learner private data.
 * If present in the payload or messages, validation fails immediately.
 */
export const FORBIDDEN_SECRET_KEYS = new Set<string>([
  'token',
  'accesstoken',
  'access_token',
  'refreshtoken',
  'refresh_token',
  'password',
  'secret',
  'apikey',
  'api_key',
  'auth',
  'authorization',
  'bearer',
  'bearer_token',
  'bearertoken',
  'learnerid',
  'learner_id',
  'userid',
  'user_id',
  'email',
  'session',
  'sessionid',
  'session_id',
  'credential',
  'credentials',
  'cookie',
  'cookies',
  'privatekey',
  'private_key',
]);

export type WidgetKind =
  | 'demo'
  | 'counter'
  | 'stepper'
  | 'flashcard'
  | 'quiz'
  | 'static';

export type WidgetEventType = 'click' | 'step' | 'change' | 'answer' | 'reset';

/**
 * Configuration options for approved demo widgets.
 */
export interface WidgetConfig {
  readonly min?: number;
  readonly max?: number;
  readonly step?: number;
  readonly initialValue?: number;
  readonly options?: readonly string[];
  readonly labels?: readonly string[];
  readonly unit?: string;
  readonly totalSteps?: number;
  readonly answerIndex?: number;
}

/**
 * Passive widget description payload received by the boundary.
 */
export interface WidgetPayload {
  readonly id: string;
  readonly type: WidgetKind;
  readonly title: string;
  readonly description?: string;
  readonly prompt?: string;
  readonly html?: string;
  readonly css?: string;
  readonly interactive?: boolean;
  readonly initialState?: Record<string, string | number | boolean>;
  readonly config?: WidgetConfig;
  readonly width?: number | string;
  readonly height?: number | string;
}

/**
 * Validated, deep-frozen widget payload.
 */
export interface ValidatedWidgetPayload {
  readonly id: string;
  readonly type: WidgetKind;
  readonly title: string;
  readonly description?: string;
  readonly prompt?: string;
  readonly html?: string;
  readonly css?: string;
  readonly interactive: boolean;
  readonly initialState?: Readonly<Record<string, string | number | boolean>>;
  readonly config?: Readonly<WidgetConfig>;
  readonly width?: number | string;
  readonly height?: number | string;
}

/**
 * Result of payload validation.
 */
export type ValidationResult =
  | { readonly isValid: true; readonly payload: ValidatedWidgetPayload }
  | { readonly isValid: false; readonly error: string };

/**
 * Validated message: widget has loaded and completed initial setup.
 */
export interface ValidatedWidgetReady {
  readonly type: 'WIDGET_READY';
  readonly widgetId: string;
  readonly timestamp?: number;
}

/**
 * Validated message: learner interacted with an approved widget control.
 */
export interface ValidatedWidgetEvent {
  readonly type: 'WIDGET_EVENT';
  readonly widgetId: string;
  readonly event: WidgetEventType;
  readonly value?: string | number | boolean;
  readonly payload?: Readonly<Record<string, string | number | boolean>>;
}

/**
 * Validated message: widget reported updated height/dimensions.
 */
export interface ValidatedWidgetResize {
  readonly type: 'WIDGET_RESIZE';
  readonly widgetId: string;
  readonly height: number;
  readonly width?: number;
}

/**
 * Validated message: internal execution error reported by the sandbox.
 */
export interface ValidatedWidgetError {
  readonly type: 'WIDGET_ERROR';
  readonly widgetId: string;
  readonly message: string;
}

/**
 * Union of all valid messages allowed from the sandboxed iframe.
 */
export type ValidatedWidgetMessage =
  | ValidatedWidgetReady
  | ValidatedWidgetEvent
  | ValidatedWidgetResize
  | ValidatedWidgetError;

/**
 * Props for {@link WidgetSandbox}.
 */
export interface WidgetSandboxProps {
  /**
   * Widget specification payload.
   */
  readonly widget?: WidgetPayload | null;

  /**
   * Alias for `widget` matching other artifact renderers.
   */
  readonly payload?: WidgetPayload | null;

  /**
   * Fallback accessible title.
   */
  readonly title?: string;

  /**
   * Optional CSS container class name.
   */
  readonly className?: string;

  /**
   * Container width override (number or CSS string).
   */
  readonly width?: number | string;

  /**
   * Container height override (number or CSS string).
   */
  readonly height?: number | string;

  /**
   * Optional custom sandbox attribute string.
   * Forbidden tokens (`allow-same-origin`, etc.) are unconditionally filtered out.
   */
  readonly sandbox?: string;

  /**
   * Origin allowlist for incoming postMessages.
   * Defaults to `['null']`. Wildcard `'*'` is forbidden.
   */
  readonly allowedOrigins?: readonly string[];

  /**
   * Callback fired when an approved interaction event arrives from the sandbox.
   */
  readonly onEvent?: (event: ValidatedWidgetEvent) => void;

  /**
   * Callback fired when the sandbox reports initial ready state.
   */
  readonly onReady?: (ready: ValidatedWidgetReady) => void;

  /**
   * Callback fired when the sandbox reports updated content dimensions.
   */
  readonly onResize?: (resize: ValidatedWidgetResize) => void;

  /**
   * Callback fired when an internal execution error occurs.
   * The error message is always redacted to a safe constant string.
   */
  readonly onError?: (error: ValidatedWidgetError) => void;

  readonly 'aria-label'?: string;
  readonly 'aria-labelledby'?: string;
}

/**
 * Checks whether text contains control characters or null bytes.
 */
export function isSafeText(text: unknown): boolean {
  if (typeof text !== 'string') return false;
  // eslint-disable-next-line no-control-regex
  return !/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F]/.test(text);
}

/**
 * Detects active HTML, script patterns, or executable tags in untrusted HTML strings.
 */
export function containsActiveHtml(html: string): boolean {
  if (typeof html !== 'string') return false;
  return (
    /<script/i.test(html) ||
    /<\/script/i.test(html) ||
    /javascript\s*:/i.test(html) ||
    /vbscript\s*:/i.test(html) ||
    /data\s*:\s*text\/html/i.test(html) ||
    /on\w+\s*=/i.test(html) ||
    /<iframe/i.test(html) ||
    /<object/i.test(html) ||
    /<embed/i.test(html) ||
    /<form/i.test(html) ||
    /<link/i.test(html) ||
    /<base/i.test(html) ||
    /<meta/i.test(html) ||
    /<style/i.test(html) ||
    /document\s*\./i.test(html) ||
    /window\s*\./i.test(html)
  );
}

/**
 * Detects unsafe CSS patterns such as external resource loading, imports, expressions, or tags.
 */
export function containsUnsafeCss(css: string): boolean {
  if (typeof css !== 'string') return false;
  return (
    /url\s*\(/i.test(css) ||
    /@import/i.test(css) ||
    /expression\s*\(/i.test(css) ||
    /-moz-binding/i.test(css) ||
    /behavior\s*:/i.test(css) ||
    /javascript\s*:/i.test(css) ||
    /vbscript\s*:/i.test(css) ||
    /<\/style/i.test(css) ||
    /<style/i.test(css)
  );
}

/**
 * Validates whether a raw URL string is safe.
 * Rejects javascript:, data:, vbscript:, protocol-relative //, control characters, and null bytes.
 */
export function isSafeUrl(rawUrl: unknown): boolean {
  if (typeof rawUrl !== 'string') return false;
  const trimmed = rawUrl.trim();
  if (trimmed === '') return false;

  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001F\u007F-\u009F]/.test(trimmed)) {
    return false;
  }

  if (trimmed.startsWith('//')) {
    return false;
  }

  if (trimmed.startsWith('#')) {
    return /^#[a-zA-Z0-9_\-]+$/.test(trimmed);
  }

  if (trimmed.startsWith('/') && !trimmed.startsWith('//')) {
    return true;
  }

  try {
    const parsed = new URL(trimmed);
    const protocol = parsed.protocol.toLowerCase();
    return protocol === 'https:' || protocol === 'http:';
  } catch {
    return false;
  }
}

/**
 * Recursively freezes an object and all nested properties.
 */
export function deepFreeze<T>(obj: T): Readonly<T> {
  if (obj === null || typeof obj !== 'object') {
    return obj;
  }
  Object.freeze(obj);
  for (const key of Object.getOwnPropertyNames(obj)) {
    const val = (obj as Record<string, unknown>)[key];
    if (val !== null && typeof val === 'object' && !Object.isFrozen(val)) {
      deepFreeze(val);
    }
  }
  return obj;
}

/**
 * Escapes HTML characters for safe injection into deterministic document templates.
 */
export function escapeHtml(str: string): string {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * Sanitizes and enforces the iframe sandbox attribute.
 * Unconditionally strips all forbidden tokens (e.g. `allow-same-origin`, `allow-forms`, `allow-top-navigation`, `allow-popups`).
 * For passive widgets, returns empty string `""` (no scripts allowed).
 * For interactive approved demos, permits `allow-scripts` only.
 */
export function sanitizeSandboxAttribute(
  sandbox?: string | null,
  isInteractive: boolean = true
): string {
  if (!isInteractive) {
    return '';
  }

  if (typeof sandbox === 'string') {
    const tokens = sandbox.trim().split(/\s+/).filter(Boolean);
    const safeTokens: string[] = [];
    for (const token of tokens) {
      const lower = token.toLowerCase();
      if (FORBIDDEN_SANDBOX_TOKENS.has(lower)) {
        continue;
      }
      if (lower === 'allow-scripts') {
        safeTokens.push('allow-scripts');
      }
    }
    return safeTokens.join(' ');
  }

  return 'allow-scripts';
}

/**
 * Generates an airtight Content Security Policy meta string.
 * Disallows all network connections, frames, workers, forms, media, and external resources.
 */
export function generateSandboxCsp(options: { allowScripts: boolean }): string {
  const scriptSrc = options.allowScripts ? "'unsafe-inline'" : "'none'";
  return [
    "default-src 'none'",
    `script-src ${scriptSrc}`,
    "style-src 'unsafe-inline'",
    "connect-src 'none'",
    "img-src 'none'",
    "font-src 'none'",
    "media-src 'none'",
    "frame-src 'none'",
    "child-src 'none'",
    "object-src 'none'",
    "form-action 'none'",
    "base-uri 'none'",
  ].join('; ');
}

/**
 * Validates a widget description payload against strict schemas, boundaries, and security rules.
 * Never mutates the incoming object; returns a defensive, deep-frozen validated payload.
 */
export function validateWidgetPayload(input: unknown): ValidationResult {
  if (input === null || typeof input !== 'object' || Array.isArray(input)) {
    return { isValid: false, error: 'Widget payload must be a non-null object.' };
  }

  // Reject prototype pollution attempts
  if (
    Object.prototype.hasOwnProperty.call(input, '__proto__') ||
    Object.prototype.hasOwnProperty.call(input, 'constructor') ||
    Object.prototype.hasOwnProperty.call(input, 'prototype')
  ) {
    return { isValid: false, error: 'Prototype pollution properties are strictly forbidden.' };
  }

  const raw = input as Record<string, unknown>;

  // Check for forbidden secret or sensitive learner data keys
  for (const key of Object.keys(raw)) {
    const lowerKey = key.toLowerCase();
    if (FORBIDDEN_SECRET_KEYS.has(lowerKey)) {
      return { isValid: false, error: 'Sensitive credentials or learner data are strictly forbidden.' };
    }
    if (/^on[A-Z]/.test(key) || typeof raw[key] === 'function') {
      return { isValid: false, error: 'Event handlers and executable functions are strictly forbidden.' };
    }
  }

  // ID validation
  if (typeof raw.id !== 'string') {
    return { isValid: false, error: 'Widget id must be a string.' };
  }
  const trimmedId = raw.id.trim();
  if (!trimmedId || trimmedId.length > WIDGET_LIMITS.MAX_ID_LENGTH) {
    return { isValid: false, error: `Widget id must be between 1 and ${WIDGET_LIMITS.MAX_ID_LENGTH} characters.` };
  }
  if (!/^[a-zA-Z0-9_\-]+$/.test(trimmedId)) {
    return { isValid: false, error: 'Widget id may only contain alphanumeric characters, underscores, or hyphens.' };
  }

  // Type validation
  if (typeof raw.type !== 'string' || !APPROVED_WIDGET_TYPES.has(raw.type)) {
    return { isValid: false, error: 'Invalid widget type. Must be an approved educational widget kind.' };
  }
  const widgetType = raw.type as WidgetKind;

  // Title validation
  if (typeof raw.title !== 'string') {
    return { isValid: false, error: 'Title must be a string.' };
  }
  const trimmedTitle = raw.title.trim();
  if (!trimmedTitle || trimmedTitle.length > WIDGET_LIMITS.MAX_TITLE_LENGTH) {
    return { isValid: false, error: `Title must be between 1 and ${WIDGET_LIMITS.MAX_TITLE_LENGTH} characters.` };
  }
  if (!isSafeText(trimmedTitle) || containsActiveHtml(trimmedTitle)) {
    return { isValid: false, error: 'Title contains unsafe characters or active HTML markup.' };
  }

  // Description validation
  let validatedDescription: string | undefined;
  if (raw.description !== undefined && raw.description !== null) {
    if (typeof raw.description !== 'string') {
      return { isValid: false, error: 'Description must be a string.' };
    }
    const trimmedDesc = raw.description.trim();
    if (trimmedDesc.length > WIDGET_LIMITS.MAX_DESCRIPTION_LENGTH) {
      return { isValid: false, error: `Description exceeds max length of ${WIDGET_LIMITS.MAX_DESCRIPTION_LENGTH}.` };
    }
    if (!isSafeText(trimmedDesc) || containsActiveHtml(trimmedDesc)) {
      return { isValid: false, error: 'Description contains unsafe characters or active HTML markup.' };
    }
    validatedDescription = trimmedDesc;
  }

  // Prompt validation
  let validatedPrompt: string | undefined;
  if (raw.prompt !== undefined && raw.prompt !== null) {
    if (typeof raw.prompt !== 'string') {
      return { isValid: false, error: 'Prompt must be a string.' };
    }
    const trimmedPrompt = raw.prompt.trim();
    if (trimmedPrompt.length > WIDGET_LIMITS.MAX_PROMPT_LENGTH) {
      return { isValid: false, error: `Prompt exceeds max length of ${WIDGET_LIMITS.MAX_PROMPT_LENGTH}.` };
    }
    if (!isSafeText(trimmedPrompt) || containsActiveHtml(trimmedPrompt)) {
      return { isValid: false, error: 'Prompt contains unsafe characters or active HTML markup.' };
    }
    validatedPrompt = trimmedPrompt;
  }

  // HTML validation
  let validatedHtml: string | undefined;
  if (raw.html !== undefined && raw.html !== null) {
    if (typeof raw.html !== 'string') {
      return { isValid: false, error: 'html must be a string.' };
    }
    if (raw.html.length > WIDGET_LIMITS.MAX_HTML_LENGTH) {
      return { isValid: false, error: `HTML exceeds max length of ${WIDGET_LIMITS.MAX_HTML_LENGTH}.` };
    }
    if (containsActiveHtml(raw.html)) {
      return { isValid: false, error: 'HTML contains active scripts, frames, forms, or event handlers.' };
    }
    validatedHtml = raw.html;
  }

  // CSS validation
  let validatedCss: string | undefined;
  if (raw.css !== undefined && raw.css !== null) {
    if (typeof raw.css !== 'string') {
      return { isValid: false, error: 'css must be a string.' };
    }
    if (raw.css.length > WIDGET_LIMITS.MAX_CSS_LENGTH) {
      return { isValid: false, error: `CSS exceeds max length of ${WIDGET_LIMITS.MAX_CSS_LENGTH}.` };
    }
    if (containsUnsafeCss(raw.css)) {
      return { isValid: false, error: 'CSS contains unsafe external resources, imports, or expressions.' };
    }
    validatedCss = raw.css;
  }

  // Interactive flag
  let interactive = widgetType !== 'static';
  if (raw.interactive !== undefined) {
    if (typeof raw.interactive !== 'boolean') {
      return { isValid: false, error: 'interactive must be a boolean.' };
    }
    interactive = widgetType === 'static' ? false : raw.interactive;
  }

  // Initial State validation
  let validatedInitialState: Record<string, string | number | boolean> | undefined;
  if (raw.initialState !== undefined && raw.initialState !== null) {
    if (typeof raw.initialState !== 'object' || Array.isArray(raw.initialState)) {
      return { isValid: false, error: 'initialState must be a plain object.' };
    }
    const stateKeys = Object.keys(raw.initialState);
    if (stateKeys.length > WIDGET_LIMITS.MAX_STATE_KEYS) {
      return { isValid: false, error: `initialState exceeds max key count of ${WIDGET_LIMITS.MAX_STATE_KEYS}.` };
    }
    validatedInitialState = {};
    for (const k of stateKeys) {
      if (!/^[a-zA-Z0-9_\-]+$/.test(k)) {
        return { isValid: false, error: `Invalid key "${k}" in initialState.` };
      }
      if (FORBIDDEN_SECRET_KEYS.has(k.toLowerCase())) {
        return { isValid: false, error: `Sensitive key "${k}" is forbidden in initialState.` };
      }
      const v = (raw.initialState as Record<string, unknown>)[k];
      if (typeof v === 'string') {
        if (!isSafeText(v) || v.length > WIDGET_LIMITS.MAX_STATE_VALUE_LENGTH) {
          return { isValid: false, error: `Invalid string value for state key "${k}".` };
        }
        validatedInitialState[k] = v;
      } else if (typeof v === 'number') {
        if (!Number.isFinite(v)) {
          return { isValid: false, error: `Invalid numeric value for state key "${k}".` };
        }
        validatedInitialState[k] = v;
      } else if (typeof v === 'boolean') {
        validatedInitialState[k] = v;
      } else {
        return { isValid: false, error: `State value for "${k}" must be a primitive (string, number, boolean).` };
      }
    }
  }

  // Config validation
  let validatedConfig: WidgetConfig | undefined;
  if (raw.config !== undefined && raw.config !== null) {
    if (typeof raw.config !== 'object' || Array.isArray(raw.config)) {
      return { isValid: false, error: 'config must be a plain object.' };
    }
    const cfg = raw.config as Record<string, unknown>;
    for (const k of Object.keys(cfg)) {
      if (FORBIDDEN_SECRET_KEYS.has(k.toLowerCase())) {
        return { isValid: false, error: `Sensitive key "${k}" is forbidden in config.` };
      }
    }

    const confResult: {
      min?: number;
      max?: number;
      step?: number;
      initialValue?: number;
      options?: string[];
      labels?: string[];
      unit?: string;
      totalSteps?: number;
      answerIndex?: number;
    } = {};

    if (cfg.min !== undefined) {
      if (typeof cfg.min !== 'number' || !Number.isFinite(cfg.min)) {
        return { isValid: false, error: 'config.min must be a finite number.' };
      }
      confResult.min = cfg.min;
    }
    if (cfg.max !== undefined) {
      if (typeof cfg.max !== 'number' || !Number.isFinite(cfg.max)) {
        return { isValid: false, error: 'config.max must be a finite number.' };
      }
      confResult.max = cfg.max;
    }
    if (cfg.step !== undefined) {
      if (typeof cfg.step !== 'number' || !Number.isFinite(cfg.step) || cfg.step <= 0) {
        return { isValid: false, error: 'config.step must be a positive finite number.' };
      }
      confResult.step = cfg.step;
    }
    if (cfg.initialValue !== undefined) {
      if (typeof cfg.initialValue !== 'number' || !Number.isFinite(cfg.initialValue)) {
        return { isValid: false, error: 'config.initialValue must be a finite number.' };
      }
      confResult.initialValue = cfg.initialValue;
    }
    if (cfg.totalSteps !== undefined) {
      if (typeof cfg.totalSteps !== 'number' || !Number.isFinite(cfg.totalSteps) || cfg.totalSteps < 1) {
        return { isValid: false, error: 'config.totalSteps must be a positive integer.' };
      }
      confResult.totalSteps = Math.floor(cfg.totalSteps);
    }
    if (cfg.answerIndex !== undefined) {
      if (typeof cfg.answerIndex !== 'number' || !Number.isFinite(cfg.answerIndex) || cfg.answerIndex < 0) {
        return { isValid: false, error: 'config.answerIndex must be a non-negative integer.' };
      }
      confResult.answerIndex = Math.floor(cfg.answerIndex);
    }
    if (cfg.unit !== undefined) {
      if (typeof cfg.unit !== 'string' || !isSafeText(cfg.unit) || cfg.unit.length > 20) {
        return { isValid: false, error: 'config.unit must be a safe string up to 20 characters.' };
      }
      confResult.unit = cfg.unit;
    }
    if (cfg.options !== undefined) {
      if (!Array.isArray(cfg.options)) {
        return { isValid: false, error: 'config.options must be an array of strings.' };
      }
      if (cfg.options.length > WIDGET_LIMITS.MAX_OPTIONS_COUNT) {
        return { isValid: false, error: `config.options exceeds max count of ${WIDGET_LIMITS.MAX_OPTIONS_COUNT}.` };
      }
      const opts: string[] = [];
      for (const opt of cfg.options) {
        if (typeof opt !== 'string' || !isSafeText(opt) || opt.length > WIDGET_LIMITS.MAX_OPTION_LABEL_LENGTH) {
          return { isValid: false, error: 'Invalid option item in config.options.' };
        }
        opts.push(opt);
      }
      confResult.options = opts;
    }
    if (cfg.labels !== undefined) {
      if (!Array.isArray(cfg.labels)) {
        return { isValid: false, error: 'config.labels must be an array of strings.' };
      }
      if (cfg.labels.length > WIDGET_LIMITS.MAX_OPTIONS_COUNT) {
        return { isValid: false, error: `config.labels exceeds max count of ${WIDGET_LIMITS.MAX_OPTIONS_COUNT}.` };
      }
      const labels: string[] = [];
      for (const lbl of cfg.labels) {
        if (typeof lbl !== 'string' || !isSafeText(lbl) || lbl.length > WIDGET_LIMITS.MAX_OPTION_LABEL_LENGTH) {
          return { isValid: false, error: 'Invalid label item in config.labels.' };
        }
        labels.push(lbl);
      }
      confResult.labels = labels;
    }

    validatedConfig = confResult;
  }

  // Dimension bounds validation
  let validatedWidth: number | string | undefined;
  if (raw.width !== undefined && raw.width !== null) {
    if (typeof raw.width === 'number') {
      if (!Number.isFinite(raw.width) || raw.width < WIDGET_LIMITS.MIN_WIDTH || raw.width > WIDGET_LIMITS.MAX_WIDTH) {
        return { isValid: false, error: `Width must be between ${WIDGET_LIMITS.MIN_WIDTH} and ${WIDGET_LIMITS.MAX_WIDTH}.` };
      }
      validatedWidth = raw.width;
    } else if (typeof raw.width === 'string') {
      if (!/^[0-9]+(%|px|rem|em|vw)$/.test(raw.width)) {
        return { isValid: false, error: 'Width string must be a safe CSS dimension (e.g. 100%, 400px).' };
      }
      validatedWidth = raw.width;
    } else {
      return { isValid: false, error: 'Width must be a number or string.' };
    }
  }

  let validatedHeight: number | string | undefined;
  if (raw.height !== undefined && raw.height !== null) {
    if (typeof raw.height === 'number') {
      if (!Number.isFinite(raw.height) || raw.height < WIDGET_LIMITS.MIN_HEIGHT || raw.height > WIDGET_LIMITS.MAX_HEIGHT) {
        return { isValid: false, error: `Height must be between ${WIDGET_LIMITS.MIN_HEIGHT} and ${WIDGET_LIMITS.MAX_HEIGHT}.` };
      }
      validatedHeight = raw.height;
    } else if (typeof raw.height === 'string') {
      if (!/^[0-9]+(%|px|rem|em|vh)$/.test(raw.height)) {
        return { isValid: false, error: 'Height string must be a safe CSS dimension (e.g. 300px, 100%).' };
      }
      validatedHeight = raw.height;
    } else {
      return { isValid: false, error: 'Height must be a number or string.' };
    }
  }

  const payload: ValidatedWidgetPayload = {
    id: trimmedId,
    type: widgetType,
    title: trimmedTitle,
    description: validatedDescription,
    prompt: validatedPrompt,
    html: validatedHtml,
    css: validatedCss,
    interactive,
    initialState: validatedInitialState,
    config: validatedConfig,
    width: validatedWidth,
    height: validatedHeight,
  };

  return {
    isValid: true,
    payload: deepFreeze(payload),
  };
}

/**
 * Validates incoming window postMessage data from the sandboxed iframe.
 * Enforces bounded fields, approved message types, and redacts internal error details.
 */
export function validateWidgetMessage(
  data: unknown,
  expectedWidgetId?: string
): ValidatedWidgetMessage | null {
  if (data === null || typeof data !== 'object' || Array.isArray(data)) {
    return null;
  }

  if (
    Object.prototype.hasOwnProperty.call(data, '__proto__') ||
    Object.prototype.hasOwnProperty.call(data, 'constructor') ||
    Object.prototype.hasOwnProperty.call(data, 'prototype')
  ) {
    return null;
  }

  const raw = data as Record<string, unknown>;

  const keys = Object.keys(raw);
  if (keys.length > WIDGET_LIMITS.MAX_MESSAGE_PAYLOAD_KEYS) {
    return null;
  }

  for (const key of keys) {
    if (FORBIDDEN_SECRET_KEYS.has(key.toLowerCase())) {
      return null;
    }
  }

  if (typeof raw.widgetId !== 'string' || !raw.widgetId) {
    return null;
  }
  if (expectedWidgetId && raw.widgetId !== expectedWidgetId) {
    return null;
  }

  const msgType = raw.type;

  if (msgType === 'WIDGET_READY') {
    const timestamp =
      typeof raw.timestamp === 'number' && Number.isFinite(raw.timestamp)
        ? raw.timestamp
        : undefined;
    return {
      type: 'WIDGET_READY',
      widgetId: raw.widgetId,
      timestamp,
    };
  }

  if (msgType === 'WIDGET_EVENT') {
    if (typeof raw.event !== 'string' || !APPROVED_DEMO_EVENTS.has(raw.event)) {
      return null;
    }

    let value: string | number | boolean | undefined;
    if (
      typeof raw.value === 'string' ||
      typeof raw.value === 'number' ||
      typeof raw.value === 'boolean'
    ) {
      if (typeof raw.value === 'string') {
        if (!isSafeText(raw.value) || raw.value.length > WIDGET_LIMITS.MAX_STATE_VALUE_LENGTH) {
          return null;
        }
      } else if (typeof raw.value === 'number') {
        if (!Number.isFinite(raw.value)) return null;
      }
      value = raw.value;
    } else if (raw.value !== undefined) {
      return null;
    }

    let payload: Record<string, string | number | boolean> | undefined;
    if (raw.payload !== undefined) {
      if (typeof raw.payload !== 'object' || raw.payload === null || Array.isArray(raw.payload)) {
        return null;
      }
      const rawPayload = raw.payload as Record<string, unknown>;
      const payloadKeys = Object.keys(rawPayload);
      if (payloadKeys.length > WIDGET_LIMITS.MAX_STATE_KEYS) return null;
      payload = {};
      for (const k of payloadKeys) {
        if (!/^[a-zA-Z0-9_\-]+$/.test(k)) return null;
        const v = rawPayload[k];
        if (typeof v === 'string') {
          if (!isSafeText(v) || v.length > WIDGET_LIMITS.MAX_STATE_VALUE_LENGTH) return null;
          payload[k] = v;
        } else if (typeof v === 'number') {
          if (!Number.isFinite(v)) return null;
          payload[k] = v;
        } else if (typeof v === 'boolean') {
          payload[k] = v;
        } else {
          return null;
        }
      }
    }

    return {
      type: 'WIDGET_EVENT',
      widgetId: raw.widgetId,
      event: raw.event as ValidatedWidgetEvent['event'],
      value,
      payload,
    };
  }

  if (msgType === 'WIDGET_RESIZE') {
    if (
      typeof raw.height !== 'number' ||
      !Number.isFinite(raw.height) ||
      raw.height < WIDGET_LIMITS.MIN_HEIGHT ||
      raw.height > WIDGET_LIMITS.MAX_HEIGHT
    ) {
      return null;
    }
    let width: number | undefined;
    if (raw.width !== undefined) {
      if (
        typeof raw.width !== 'number' ||
        !Number.isFinite(raw.width) ||
        raw.width < WIDGET_LIMITS.MIN_WIDTH ||
        raw.width > WIDGET_LIMITS.MAX_WIDTH
      ) {
        return null;
      }
      width = Math.round(raw.width);
    }
    return {
      type: 'WIDGET_RESIZE',
      widgetId: raw.widgetId,
      height: Math.round(raw.height),
      width,
    };
  }

  if (msgType === 'WIDGET_ERROR') {
    return {
      type: 'WIDGET_ERROR',
      widgetId: raw.widgetId,
      message: FIXED_WIDGET_RUNTIME_ERROR_MESSAGE,
    };
  }

  return null;
}

/**
 * Builds a deterministic static HTML document for the sandboxed educational widget.
 * Does not add an arbitrary code interpreter or inject parent DOM scripts.
 */
export function generateSandboxDoc(
  payload: ValidatedWidgetPayload,
  options?: { allowScripts?: boolean }
): string {
  const allowScripts = options?.allowScripts ?? payload.interactive;
  const csp = generateSandboxCsp({ allowScripts });

  const safeTitle = escapeHtml(payload.title);
  const safeDesc = payload.description ? escapeHtml(payload.description) : '';
  const safePrompt = payload.prompt ? escapeHtml(payload.prompt) : '';
  const safeCustomCss = payload.css ?? '';
  const safeCustomHtml = payload.html ?? '';

  let bodyContent = '';
  let interactiveScript = '';

  const initialVal = payload.config?.initialValue ?? 0;
  const minVal = payload.config?.min ?? -1e6;
  const maxVal = payload.config?.max ?? 1e6;
  const stepVal = payload.config?.step ?? 1;
  const totalSteps = payload.config?.totalSteps ?? (payload.config?.labels?.length || 3);
  const optionsList = payload.config?.options ?? [];

  if (payload.type === 'counter' || payload.type === 'demo') {
    bodyContent = `
      <div class="widget-header">
        <h2 class="widget-title">${safeTitle}</h2>
        ${safeDesc ? `<p class="widget-desc">${safeDesc}</p>` : ''}
        ${safePrompt ? `<p class="widget-prompt">${safePrompt}</p>` : ''}
      </div>
      <div class="count-display" id="counter-display" aria-live="polite">${initialVal}</div>
      <div class="btn-group">
        <button type="button" id="btn-dec" class="widget-btn" aria-label="Decrement">-</button>
        <button type="button" id="btn-inc" class="widget-btn" aria-label="Increment">+</button>
        <button type="button" id="btn-reset" class="widget-btn" aria-label="Reset">Reset</button>
      </div>
      ${safeCustomHtml ? `<div class="custom-content">${safeCustomHtml}</div>` : ''}
    `;

    if (allowScripts) {
      interactiveScript = `
        var val = ${initialVal};
        var min = ${minVal};
        var max = ${maxVal};
        var step = ${stepVal};
        var display = document.getElementById('counter-display');
        var btnInc = document.getElementById('btn-inc');
        var btnDec = document.getElementById('btn-dec');
        var btnReset = document.getElementById('btn-reset');

        function update(newVal, eventName) {
          val = newVal;
          if (display) display.textContent = String(val);
          sendMsg({ type: 'WIDGET_EVENT', widgetId: WIDGET_ID, event: eventName, value: val });
          notifyResize();
        }

        if (btnInc) {
          btnInc.addEventListener('click', function() {
            if (val + step <= max) update(val + step, 'step');
          });
        }
        if (btnDec) {
          btnDec.addEventListener('click', function() {
            if (val - step >= min) update(val - step, 'step');
          });
        }
        if (btnReset) {
          btnReset.addEventListener('click', function() {
            update(${initialVal}, 'reset');
          });
        }
      `;
    }
  } else if (payload.type === 'stepper') {
    bodyContent = `
      <div class="widget-header">
        <h2 class="widget-title">${safeTitle}</h2>
        ${safeDesc ? `<p class="widget-desc">${safeDesc}</p>` : ''}
        ${safePrompt ? `<p class="widget-prompt">${safePrompt}</p>` : ''}
      </div>
      <div class="count-display" id="stepper-display" aria-live="polite">Step 1 of ${totalSteps}</div>
      <div class="btn-group">
        <button type="button" id="btn-prev" class="widget-btn" aria-label="Previous Step">Previous</button>
        <button type="button" id="btn-next" class="widget-btn" aria-label="Next Step">Next</button>
      </div>
      ${safeCustomHtml ? `<div class="custom-content">${safeCustomHtml}</div>` : ''}
    `;

    if (allowScripts) {
      interactiveScript = `
        var stepIndex = 0;
        var totalSteps = ${totalSteps};
        var display = document.getElementById('stepper-display');
        var btnNext = document.getElementById('btn-next');
        var btnPrev = document.getElementById('btn-prev');

        function updateStep(newIdx) {
          stepIndex = newIdx;
          if (display) display.textContent = 'Step ' + (stepIndex + 1) + ' of ' + totalSteps;
          sendMsg({ type: 'WIDGET_EVENT', widgetId: WIDGET_ID, event: 'step', value: stepIndex });
          notifyResize();
        }

        if (btnNext) {
          btnNext.addEventListener('click', function() {
            if (stepIndex + 1 < totalSteps) updateStep(stepIndex + 1);
          });
        }
        if (btnPrev) {
          btnPrev.addEventListener('click', function() {
            if (stepIndex > 0) updateStep(stepIndex - 1);
          });
        }
      `;
    }
  } else if (payload.type === 'flashcard' || payload.type === 'quiz') {
    const renderedOptions = optionsList
      .map(
        (opt, idx) =>
          `<button type="button" class="widget-btn option-btn" data-index="${idx}">${escapeHtml(opt)}</button>`
      )
      .join('\n');

    bodyContent = `
      <div class="widget-header">
        <h2 class="widget-title">${safeTitle}</h2>
        ${safeDesc ? `<p class="widget-desc">${safeDesc}</p>` : ''}
        ${safePrompt ? `<p class="widget-prompt">${safePrompt}</p>` : ''}
      </div>
      <div class="options-group">
        ${renderedOptions}
      </div>
      ${safeCustomHtml ? `<div class="custom-content">${safeCustomHtml}</div>` : ''}
    `;

    if (allowScripts) {
      interactiveScript = `
        var optionBtns = document.querySelectorAll('.option-btn');
        for (var i = 0; i < optionBtns.length; i++) {
          (function(btn) {
            btn.addEventListener('click', function() {
              var idx = parseInt(btn.getAttribute('data-index') || '0', 10);
              sendMsg({ type: 'WIDGET_EVENT', widgetId: WIDGET_ID, event: 'answer', value: idx });
              notifyResize();
            });
          })(optionBtns[i]);
        }
      `;
    }
  } else {
    // Static widget
    bodyContent = `
      <div class="widget-header">
        <h2 class="widget-title">${safeTitle}</h2>
        ${safeDesc ? `<p class="widget-desc">${safeDesc}</p>` : ''}
        ${safePrompt ? `<p class="widget-prompt">${safePrompt}</p>` : ''}
      </div>
      ${safeCustomHtml ? `<div class="custom-content">${safeCustomHtml}</div>` : ''}
    `;
  }

  const scriptTag = allowScripts
    ? `
  <script>
    (function() {
      'use strict';
      // Defensive sandbox hardening against host storage and network calls
      try {
        Object.defineProperty(window, 'localStorage', {
          get: function() { throw new Error('Storage access denied'); },
          set: function() { throw new Error('Storage access denied'); }
        });
      } catch (e) {}
      try {
        Object.defineProperty(window, 'sessionStorage', {
          get: function() { throw new Error('Storage access denied'); },
          set: function() { throw new Error('Storage access denied'); }
        });
      } catch (e) {}
      try {
        Object.defineProperty(window, 'indexedDB', {
          get: function() { throw new Error('Storage access denied'); }
        });
      } catch (e) {}
      try {
        window.fetch = function() { return Promise.reject(new Error('Network access denied')); };
      } catch (e) {}
      try {
        window.XMLHttpRequest = function() { throw new Error('Network access denied'); };
      } catch (e) {}
      try {
        window.WebSocket = function() { throw new Error('Network access denied'); };
      } catch (e) {}
      try {
        window.open = function() { return null; };
      } catch (e) {}

      var WIDGET_ID = ${JSON.stringify(payload.id)};
      function sendMsg(msg) {
        if (window.parent && window.parent !== window) {
          window.parent.postMessage(msg, '*');
        }
      }

      sendMsg({ type: 'WIDGET_READY', widgetId: WIDGET_ID, timestamp: Date.now() });

      function notifyResize() {
        var h = Math.min(2000, Math.max(50, document.body.scrollHeight || 300));
        sendMsg({ type: 'WIDGET_RESIZE', widgetId: WIDGET_ID, height: h });
      }
      notifyResize();
      window.addEventListener('resize', notifyResize);

      ${interactiveScript}
    })();
  </script>`
    : '';

  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="Content-Security-Policy" content="${csp}">
  <style>
    *, *::before, *::after {
      box-sizing: border-box;
    }
    body {
      margin: 0;
      padding: 16px;
      background-color: ${TOKENS.colors.background};
      color: ${TOKENS.colors.foreground};
      font-family: ${TOKENS.fontFamily.computerModern}, system-ui, -apple-system, sans-serif;
      line-height: 1.5;
    }
    .widget-title {
      margin-top: 0;
      margin-bottom: 8px;
      font-size: 18px;
      font-weight: 600;
      color: ${TOKENS.colors.foreground};
    }
    .widget-desc {
      margin-top: 0;
      margin-bottom: 8px;
      font-size: 14px;
      opacity: 0.9;
    }
    .widget-prompt {
      margin-top: 0;
      margin-bottom: 12px;
      font-size: 14px;
      color: ${TOKENS.colors.accent};
    }
    .count-display {
      font-family: ${TOKENS.fontFamily.computerModernMono}, monospace;
      font-size: 28px;
      font-weight: bold;
      color: ${TOKENS.colors.accent};
      margin: 12px 0;
    }
    .btn-group, .options-group {
      margin-top: 12px;
      margin-bottom: 12px;
    }
    .widget-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 6px 14px;
      margin-right: 8px;
      margin-bottom: 8px;
      font-family: inherit;
      font-size: 13px;
      font-weight: 500;
      background-color: transparent;
      color: ${TOKENS.colors.accent};
      border: 1px solid ${TOKENS.colors.accent};
      border-radius: 4px;
      cursor: pointer;
      user-select: none;
      transition: background-color 0.15s ease, color 0.15s ease;
    }
    .widget-btn:hover {
      background-color: ${TOKENS.colors.accent};
      color: ${TOKENS.colors.background};
    }
    .widget-btn:focus-visible {
      outline: 2px solid ${TOKENS.colors.accent};
      outline-offset: 2px;
    }
    .custom-content {
      margin-top: 12px;
    }
    ${safeCustomCss}
  </style>
</head>
<body>
  ${bodyContent}
  ${scriptTag}
</body>
</html>`;
}

/**
 * Sandboxed iframe boundary for dynamically generated educational widgets.
 * Renders passive specifications only inside a strictly isolated, untrusted iframe.
 */
export const WidgetSandbox: React.FC<WidgetSandboxProps> = ({
  widget,
  payload,
  title,
  className,
  width,
  height,
  sandbox,
  allowedOrigins,
  onEvent,
  onReady,
  onResize,
  onError,
  'aria-label': ariaLabel,
  'aria-labelledby': ariaLabelledby,
}) => {
  const rawInput = widget ?? payload;
  const validation = useMemo(() => validateWidgetPayload(rawInput), [rawInput]);
  const validatedPayload = validation.isValid ? validation.payload : null;

  const isInteractive = validatedPayload ? validatedPayload.interactive : false;
  const sandboxAttribute = useMemo(
    () => sanitizeSandboxAttribute(sandbox, isInteractive),
    [sandbox, isInteractive]
  );

  const staticDoc = useMemo(() => {
    if (!validatedPayload) return '';
    return generateSandboxDoc(validatedPayload, { allowScripts: isInteractive });
  }, [validatedPayload, isInteractive]);

  const [containerHeight, setContainerHeight] = useState<number | null>(null);
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const isMountedRef = useRef(true);
  const currentWidgetIdRef = useRef<string | undefined>(validatedPayload?.id);

  useEffect(() => {
    isMountedRef.current = true;
    currentWidgetIdRef.current = validatedPayload?.id;
    return () => {
      isMountedRef.current = false;
    };
  }, [validatedPayload?.id]);

  useEffect(() => {
    if (!validatedPayload) return;

    // Disallow wildcard '*' in allowedOrigins for strict origin security
    if (allowedOrigins && allowedOrigins.includes('*')) {
      return;
    }

    const effectiveAllowedOrigins = allowedOrigins ?? ['null'];

    const handleMessage = (event: MessageEvent) => {
      if (!isMountedRef.current) return;

      const iframeWindow = iframeRef.current?.contentWindow;
      if (!iframeWindow || event.source !== iframeWindow) {
        return;
      }

      const origin = String(event.origin);
      if (!effectiveAllowedOrigins.includes(origin)) {
        return;
      }

      const validatedMsg = validateWidgetMessage(event.data, currentWidgetIdRef.current);
      if (!validatedMsg) {
        return;
      }

      if (validatedMsg.type === 'WIDGET_READY') {
        onReady?.(validatedMsg);
      } else if (validatedMsg.type === 'WIDGET_EVENT') {
        onEvent?.(validatedMsg);
      } else if (validatedMsg.type === 'WIDGET_RESIZE') {
        setContainerHeight(validatedMsg.height);
        onResize?.(validatedMsg);
      } else if (validatedMsg.type === 'WIDGET_ERROR') {
        onError?.(validatedMsg);
      }
    };

    window.addEventListener('message', handleMessage);
    return () => {
      window.removeEventListener('message', handleMessage);
    };
  }, [validatedPayload, allowedOrigins, onEvent, onReady, onResize, onError]);

  if (!validation.isValid || !validatedPayload) {
    return (
      <div
        role="region"
        aria-label={title || 'Widget error'}
        className={`rounded border border-accent/40 bg-background/90 p-4 text-foreground ${className || ''}`}
        data-testid="widget-sandbox-error"
      >
        <div className="flex items-center space-x-2 text-accent font-semibold mb-1">
          <span aria-hidden="true">⚠</span>
          <span>Widget Error</span>
        </div>
        <p className="text-foreground/90 font-serif text-xs">
          {FIXED_WIDGET_ERROR_MESSAGE}
        </p>
      </div>
    );
  }

  const effectiveWidth = width ?? validatedPayload.width ?? '100%';
  const effectiveHeight =
    containerHeight !== null
      ? `${containerHeight}px`
      : height ?? validatedPayload.height ?? '300px';

  return (
    <div
      role="region"
      aria-label={ariaLabel || validatedPayload.title}
      aria-labelledby={ariaLabelledby}
      className={`relative overflow-hidden rounded border border-foreground/20 bg-background ${className || ''}`}
      data-widget-id={validatedPayload.id}
      data-widget-type={validatedPayload.type}
      data-testid="widget-sandbox-container"
      style={{ width: effectiveWidth }}
    >
      <iframe
        ref={iframeRef}
        title={validatedPayload.title}
        sandbox={sandboxAttribute}
        srcDoc={staticDoc}
        tabIndex={0}
        aria-label={validatedPayload.title}
        data-testid="widget-sandbox-iframe"
        style={{
          display: 'block',
          width: '100%',
          height: effectiveHeight,
          border: 'none',
          backgroundColor: TOKENS.colors.background,
        }}
      />
    </div>
  );
};

export default WidgetSandbox;
