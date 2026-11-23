import { useId, useMemo } from 'react';
import { TOKENS, type TokenColor } from '../tokens';

/**
 * Strict bounds for artifact payload dimensions, counts, and string lengths.
 */
export const PLOT_LIMITS = {
  MAX_TITLE_LENGTH: 120,
  MAX_DESCRIPTION_LENGTH: 500,
  MAX_ALT_TEXT_LENGTH: 300,
  MAX_LABEL_LENGTH: 80,
  MAX_SERIES_COUNT: 10,
  MAX_POINTS_PER_SERIES: 500,
  MAX_TOTAL_POINTS: 2000,
  MAX_NODES_COUNT: 50,
  MAX_EDGES_COUNT: 100,
  MAX_PROVENANCE_COUNT: 20,
  MAX_COORDINATE_VALUE: 1e9,
  MIN_COORDINATE_VALUE: -1e9,
} as const;

/**
 * Approved fixed palette tokens and hex values.
 * Colors outside this set are strictly rejected.
 */
export const ALLOWED_PALETTE_HEX = new Set<string>([
  TOKENS.colors.background.toLowerCase(), // #1a1b26
  TOKENS.colors.foreground.toLowerCase(), // #c0caf5
  TOKENS.colors.accent.toLowerCase(),     // #ff9e64
  TOKENS.colors.correct.toLowerCase(),    // #9ece6a
  TOKENS.colors.incorrect.toLowerCase(),  // #f7768e
]);

export const PALETTE_TOKEN_NAMES = new Set<string>([
  'background',
  'foreground',
  'accent',
  'correct',
  'incorrect',
]);

/**
 * Cycle of default palette colors for series/nodes when not explicitly provided.
 */
export const DEFAULT_SERIES_PALETTE: readonly string[] = [
  TOKENS.colors.accent,
  TOKENS.colors.foreground,
  TOKENS.colors.correct,
  TOKENS.colors.incorrect,
];

/**
 * Fixed sanitized error message rendered on invalid, oversized, or malformed payloads.
 */
export const FIXED_SANITIZED_ERROR_MESSAGE =
  'Unable to render artifact: Invalid or malformed plot payload.';

export type SafePaletteColorKey = TokenColor;
export type PlotKind = 'line' | 'bar' | 'scatter' | 'diagram';

/**
 * Data point for line, bar, or scatter plots.
 */
export interface DataPoint {
  readonly x: number | string;
  readonly y: number;
  readonly label?: string;
}

/**
 * Data series for line, bar, or scatter plots.
 */
export interface PlotSeries {
  readonly id?: string;
  readonly name?: string;
  readonly type?: 'line' | 'bar' | 'scatter';
  readonly color?: SafePaletteColorKey | string;
  readonly points: readonly DataPoint[];
}

/**
 * Configuration for plot axes.
 */
export interface AxisConfig {
  readonly title?: string;
  readonly min?: number;
  readonly max?: number;
  readonly ticks?: readonly (number | string)[];
  readonly unit?: string;
}

/**
 * Node definition for simple diagrams.
 */
export interface DiagramNode {
  readonly id: string;
  readonly label: string;
  readonly x?: number;
  readonly y?: number;
  readonly color?: SafePaletteColorKey | string;
  readonly shape?: 'rect' | 'circle' | 'pill';
}

/**
 * Edge definition for simple diagrams.
 */
export interface DiagramEdge {
  readonly id?: string;
  readonly from: string;
  readonly to: string;
  readonly label?: string;
  readonly color?: SafePaletteColorKey | string;
  readonly directed?: boolean;
}

/**
 * Provenance / citation attached to the artifact.
 */
export interface ArtifactProvenance {
  readonly id?: string;
  readonly label: string;
  readonly url?: string;
  readonly title?: string;
  readonly description?: string;
}

/**
 * Bounded, frozen declarative payload for safe plot/diagram rendering.
 */
export interface SafePlotPayload {
  readonly id?: string;
  readonly type: PlotKind;
  readonly title?: string;
  readonly description?: string;
  readonly altText?: string;
  readonly ariaLabel?: string;
  readonly xAxis?: AxisConfig;
  readonly yAxis?: AxisConfig;
  readonly series?: readonly PlotSeries[];
  readonly data?: readonly DataPoint[];
  readonly nodes?: readonly DiagramNode[];
  readonly edges?: readonly DiagramEdge[];
  readonly provenance?: readonly ArtifactProvenance[];
  readonly sources?: readonly ArtifactProvenance[];
  readonly citations?: readonly ArtifactProvenance[];
}

/**
 * Props for {@link SafePlotRenderer}.
 */
export interface SafePlotRendererProps {
  readonly payload?: SafePlotPayload | null;
  readonly type?: PlotKind;
  readonly title?: string;
  readonly description?: string;
  readonly altText?: string;
  readonly series?: readonly PlotSeries[];
  readonly data?: readonly DataPoint[];
  readonly nodes?: readonly DiagramNode[];
  readonly edges?: readonly DiagramEdge[];
  readonly xAxis?: AxisConfig;
  readonly yAxis?: AxisConfig;
  readonly provenance?: readonly ArtifactProvenance[];
  readonly sources?: readonly ArtifactProvenance[];
  readonly citations?: readonly ArtifactProvenance[];
  readonly className?: string;
  readonly width?: number | string;
  readonly height?: number | string;
  readonly 'aria-label'?: string;
  readonly 'aria-labelledby'?: string;
}

/**
 * Checks whether a given color belongs strictly to the approved application palette.
 */
export function isAllowedPaletteColor(color: unknown): boolean {
  if (typeof color !== 'string') return false;
  const normalized = color.trim().toLowerCase();
  if (PALETTE_TOKEN_NAMES.has(normalized)) return true;
  if (ALLOWED_PALETTE_HEX.has(normalized)) return true;
  return false;
}

/**
 * Resolves an approved palette token or hex code to its canonical hex color string.
 */
export function resolvePaletteColor(color: unknown, defaultColor: string = TOKENS.colors.accent): string {
  if (typeof color !== 'string') return defaultColor;
  const normalized = color.trim().toLowerCase();
  if (normalized in TOKENS.colors) {
    return TOKENS.colors[normalized as keyof typeof TOKENS.colors];
  }
  if (ALLOWED_PALETTE_HEX.has(normalized)) {
    return normalized;
  }
  return defaultColor;
}

/**
 * Validates whether a raw URL string is safe for rendering as an active hyperlink.
 * Rejects javascript:, data:, vbscript:, protocol-relative URLs, control characters, and null bytes.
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
 * Detects active HTML, script patterns, or event handlers in untrusted string inputs.
 */
export function containsActiveContent(text: string): boolean {
  if (typeof text !== 'string') return false;
  return (
    /<script/i.test(text) ||
    /javascript\s*:/i.test(text) ||
    /vbscript\s*:/i.test(text) ||
    /data\s*:\s*text\/html/i.test(text) ||
    /on\w+\s*=/i.test(text) ||
    /<iframe/i.test(text) ||
    /<object/i.test(text) ||
    /<embed/i.test(text) ||
    /<form/i.test(text) ||
    /<link/i.test(text) ||
    /<style/i.test(text) ||
    /<base/i.test(text)
  );
}

/**
 * Validated, immutable normalized payload ready for safe rendering.
 */
export interface ValidatedSafePlotPayload {
  readonly id?: string;
  readonly type: PlotKind;
  readonly title?: string;
  readonly description?: string;
  readonly altText?: string;
  readonly ariaLabel?: string;
  readonly xAxis?: AxisConfig;
  readonly yAxis?: AxisConfig;
  readonly series: readonly PlotSeries[];
  readonly nodes: readonly DiagramNode[];
  readonly edges: readonly DiagramEdge[];
  readonly provenance: readonly ArtifactProvenance[];
}

/**
 * Result of payload validation.
 */
export type ValidationResult =
  | { readonly isValid: true; readonly payload: ValidatedSafePlotPayload }
  | { readonly isValid: false; readonly error: string };

/**
 * Deep validator enforcing strict bounds, types, palette, and security rules.
 * Never mutates the input payload.
 */
export function validatePlotPayload(input: unknown): ValidationResult {
  if (input === null || typeof input !== 'object' || Array.isArray(input)) {
    return { isValid: false, error: 'Payload must be a non-null object.' };
  }

  const raw = input as Record<string, unknown>;

  // Reject arbitrary event handlers or function properties
  for (const key of Object.keys(raw)) {
    if (/^on[A-Z]/.test(key) || typeof raw[key] === 'function') {
      return { isValid: false, error: 'Arbitrary event handlers or function properties are strictly forbidden.' };
    }
  }

  // Type check
  const plotType = raw.type;
  if (plotType !== 'line' && plotType !== 'bar' && plotType !== 'scatter' && plotType !== 'diagram') {
    return { isValid: false, error: 'Invalid plot type. Must be line, bar, scatter, or diagram.' };
  }

  // String bounds & active content checks
  if (raw.title !== undefined) {
    if (typeof raw.title !== 'string') return { isValid: false, error: 'Title must be a string.' };
    if (raw.title.length > PLOT_LIMITS.MAX_TITLE_LENGTH) {
      return { isValid: false, error: `Title exceeds max length of ${PLOT_LIMITS.MAX_TITLE_LENGTH}.` };
    }
    if (containsActiveContent(raw.title)) {
      return { isValid: false, error: 'Active content detected in title.' };
    }
  }

  if (raw.description !== undefined) {
    if (typeof raw.description !== 'string') return { isValid: false, error: 'Description must be a string.' };
    if (raw.description.length > PLOT_LIMITS.MAX_DESCRIPTION_LENGTH) {
      return { isValid: false, error: `Description exceeds max length of ${PLOT_LIMITS.MAX_DESCRIPTION_LENGTH}.` };
    }
    if (containsActiveContent(raw.description)) {
      return { isValid: false, error: 'Active content detected in description.' };
    }
  }

  if (raw.altText !== undefined) {
    if (typeof raw.altText !== 'string') return { isValid: false, error: 'altText must be a string.' };
    if (raw.altText.length > PLOT_LIMITS.MAX_ALT_TEXT_LENGTH) {
      return { isValid: false, error: `altText exceeds max length of ${PLOT_LIMITS.MAX_ALT_TEXT_LENGTH}.` };
    }
    if (containsActiveContent(raw.altText)) {
      return { isValid: false, error: 'Active content detected in altText.' };
    }
  }

  if (raw.ariaLabel !== undefined) {
    if (typeof raw.ariaLabel !== 'string') return { isValid: false, error: 'ariaLabel must be a string.' };
    if (raw.ariaLabel.length > PLOT_LIMITS.MAX_ALT_TEXT_LENGTH) {
      return { isValid: false, error: 'ariaLabel exceeds max length.' };
    }
    if (containsActiveContent(raw.ariaLabel)) {
      return { isValid: false, error: 'Active content detected in ariaLabel.' };
    }
  }

  // Validate Axes
  const validateAxis = (axisRaw: unknown): AxisConfig | undefined | null => {
    if (axisRaw === undefined || axisRaw === null) return undefined;
    if (typeof axisRaw !== 'object' || Array.isArray(axisRaw)) return null;
    const ax = axisRaw as Record<string, unknown>;

    if (ax.title !== undefined) {
      if (typeof ax.title !== 'string') return null;
      if (ax.title.length > PLOT_LIMITS.MAX_LABEL_LENGTH) return null;
      if (containsActiveContent(ax.title)) return null;
    }

    let minVal: number | undefined;
    let maxVal: number | undefined;

    if (ax.min !== undefined) {
      if (typeof ax.min !== 'number' || !Number.isFinite(ax.min)) return null;
      if (ax.min < PLOT_LIMITS.MIN_COORDINATE_VALUE || ax.min > PLOT_LIMITS.MAX_COORDINATE_VALUE) return null;
      minVal = ax.min;
    }

    if (ax.max !== undefined) {
      if (typeof ax.max !== 'number' || !Number.isFinite(ax.max)) return null;
      if (ax.max < PLOT_LIMITS.MIN_COORDINATE_VALUE || ax.max > PLOT_LIMITS.MAX_COORDINATE_VALUE) return null;
      maxVal = ax.max;
    }

    if (minVal !== undefined && maxVal !== undefined && minVal >= maxVal) {
      return null;
    }

    return {
      title: ax.title as string | undefined,
      min: minVal,
      max: maxVal,
      unit: typeof ax.unit === 'string' ? ax.unit : undefined,
    };
  };

  const xAxis = validateAxis(raw.xAxis);
  if (xAxis === null) return { isValid: false, error: 'Invalid xAxis configuration.' };

  const yAxis = validateAxis(raw.yAxis);
  if (yAxis === null) return { isValid: false, error: 'Invalid yAxis configuration.' };

  // Validate Series and Data for line, bar, scatter
  let resolvedSeries: PlotSeries[] = [];
  let resolvedNodes: DiagramNode[] = [];
  let resolvedEdges: DiagramEdge[] = [];

  if (plotType === 'line' || plotType === 'bar' || plotType === 'scatter') {
    let rawSeriesList: unknown[] = [];

    if (Array.isArray(raw.series)) {
      rawSeriesList = raw.series;
    } else if (Array.isArray(raw.data)) {
      rawSeriesList = [{ points: raw.data }];
    } else {
      return { isValid: false, error: 'Plot must contain series or data array.' };
    }

    if (rawSeriesList.length === 0) {
      return { isValid: false, error: 'Series array must not be empty.' };
    }

    if (rawSeriesList.length > PLOT_LIMITS.MAX_SERIES_COUNT) {
      return { isValid: false, error: `Series count exceeds maximum of ${PLOT_LIMITS.MAX_SERIES_COUNT}.` };
    }

    let totalPointsCount = 0;

    for (let sIdx = 0; sIdx < rawSeriesList.length; sIdx++) {
      const sItem = rawSeriesList[sIdx];
      if (sItem === null || typeof sItem !== 'object' || Array.isArray(sItem)) {
        return { isValid: false, error: `Series at index ${sIdx} is not a valid object.` };
      }
      const sObj = sItem as Record<string, unknown>;

      if (sObj.name !== undefined) {
        if (typeof sObj.name !== 'string') return { isValid: false, error: 'Series name must be a string.' };
        if (sObj.name.length > PLOT_LIMITS.MAX_LABEL_LENGTH) {
          return { isValid: false, error: 'Series name exceeds max length.' };
        }
        if (containsActiveContent(sObj.name)) {
          return { isValid: false, error: 'Active content detected in series name.' };
        }
      }

      if (sObj.color !== undefined) {
        if (!isAllowedPaletteColor(sObj.color)) {
          return { isValid: false, error: `Unapproved color "${sObj.color}". Payload colors must strictly match the fixed application palette.` };
        }
      }

      if (!Array.isArray(sObj.points)) {
        return { isValid: false, error: `Series at index ${sIdx} missing points array.` };
      }

      if (sObj.points.length > PLOT_LIMITS.MAX_POINTS_PER_SERIES) {
        return { isValid: false, error: `Points per series exceeds maximum of ${PLOT_LIMITS.MAX_POINTS_PER_SERIES}.` };
      }

      totalPointsCount += sObj.points.length;
      if (totalPointsCount > PLOT_LIMITS.MAX_TOTAL_POINTS) {
        return { isValid: false, error: `Total points count exceeds maximum of ${PLOT_LIMITS.MAX_TOTAL_POINTS}.` };
      }

      const validatedPoints: DataPoint[] = [];

      for (let pIdx = 0; pIdx < sObj.points.length; pIdx++) {
        const pItem = sObj.points[pIdx];
        if (pItem === null || typeof pItem !== 'object' || Array.isArray(pItem)) {
          return { isValid: false, error: `Data point at series ${sIdx}, point ${pIdx} is invalid.` };
        }
        const pObj = pItem as Record<string, unknown>;

        // Coordinate Y validation
        if (typeof pObj.y !== 'number' || !Number.isFinite(pObj.y) || Number.isNaN(pObj.y)) {
          return { isValid: false, error: `Point Y coordinate must be a finite number at series ${sIdx}, point ${pIdx}.` };
        }
        if (pObj.y < PLOT_LIMITS.MIN_COORDINATE_VALUE || pObj.y > PLOT_LIMITS.MAX_COORDINATE_VALUE) {
          return { isValid: false, error: `Point Y coordinate out of bounds at series ${sIdx}, point ${pIdx}.` };
        }

        // Coordinate X validation
        let xVal: number | string;
        if (plotType === 'bar') {
          if (typeof pObj.x === 'string') {
            if (pObj.x.length > PLOT_LIMITS.MAX_LABEL_LENGTH) return { isValid: false, error: 'Bar category label exceeds max length.' };
            if (containsActiveContent(pObj.x)) return { isValid: false, error: 'Active content detected in bar category label.' };
            xVal = pObj.x;
          } else if (typeof pObj.x === 'number' && Number.isFinite(pObj.x) && !Number.isNaN(pObj.x)) {
            if (pObj.x < PLOT_LIMITS.MIN_COORDINATE_VALUE || pObj.x > PLOT_LIMITS.MAX_COORDINATE_VALUE) {
              return { isValid: false, error: 'Bar X coordinate out of bounds.' };
            }
            xVal = pObj.x;
          } else {
            return { isValid: false, error: `Bar point X must be string or finite number at series ${sIdx}, point ${pIdx}.` };
          }
        } else {
          if (typeof pObj.x !== 'number' || !Number.isFinite(pObj.x) || Number.isNaN(pObj.x)) {
            return { isValid: false, error: `Point X coordinate must be a finite number at series ${sIdx}, point ${pIdx}.` };
          }
          if (pObj.x < PLOT_LIMITS.MIN_COORDINATE_VALUE || pObj.x > PLOT_LIMITS.MAX_COORDINATE_VALUE) {
            return { isValid: false, error: `Point X coordinate out of bounds at series ${sIdx}, point ${pIdx}.` };
          }
          xVal = pObj.x;
        }

        let ptLabel: string | undefined;
        if (pObj.label !== undefined) {
          if (typeof pObj.label !== 'string') return { isValid: false, error: 'Point label must be a string.' };
          if (pObj.label.length > PLOT_LIMITS.MAX_LABEL_LENGTH) return { isValid: false, error: 'Point label exceeds max length.' };
          if (containsActiveContent(pObj.label)) return { isValid: false, error: 'Active content detected in point label.' };
          ptLabel = pObj.label;
        }

        validatedPoints.push({
          x: xVal,
          y: pObj.y,
          label: ptLabel,
        });
      }

      resolvedSeries.push({
        id: typeof sObj.id === 'string' ? sObj.id : undefined,
        name: typeof sObj.name === 'string' ? sObj.name : undefined,
        type: sObj.type === 'line' || sObj.type === 'bar' || sObj.type === 'scatter' ? sObj.type : undefined,
        color: sObj.color as SafePaletteColorKey | string | undefined,
        points: validatedPoints,
      });
    }
  }

  // Validate Diagram nodes & edges
  if (plotType === 'diagram') {
    if (!Array.isArray(raw.nodes) || raw.nodes.length === 0) {
      return { isValid: false, error: 'Diagram must contain a non-empty nodes array.' };
    }
    if (raw.nodes.length > PLOT_LIMITS.MAX_NODES_COUNT) {
      return { isValid: false, error: `Diagram nodes count exceeds maximum of ${PLOT_LIMITS.MAX_NODES_COUNT}.` };
    }

    const seenNodeIds = new Set<string>();

    for (let nIdx = 0; nIdx < raw.nodes.length; nIdx++) {
      const nItem = raw.nodes[nIdx];
      if (nItem === null || typeof nItem !== 'object' || Array.isArray(nItem)) {
        return { isValid: false, error: `Diagram node at index ${nIdx} is invalid.` };
      }
      const nObj = nItem as Record<string, unknown>;

      if (typeof nObj.id !== 'string' || !nObj.id.trim()) {
        return { isValid: false, error: `Diagram node at index ${nIdx} must have a valid string id.` };
      }
      if (nObj.id.length > 40) return { isValid: false, error: 'Node ID exceeds max length.' };
      if (containsActiveContent(nObj.id)) return { isValid: false, error: 'Active content in node ID.' };
      if (seenNodeIds.has(nObj.id)) {
        return { isValid: false, error: `Duplicate diagram node ID: ${nObj.id}.` };
      }
      seenNodeIds.add(nObj.id);

      if (typeof nObj.label !== 'string') {
        return { isValid: false, error: `Diagram node ${nObj.id} must have a string label.` };
      }
      if (nObj.label.length > PLOT_LIMITS.MAX_LABEL_LENGTH) {
        return { isValid: false, error: `Diagram node ${nObj.id} label exceeds max length.` };
      }
      if (containsActiveContent(nObj.label)) {
        return { isValid: false, error: `Active content in diagram node ${nObj.id} label.` };
      }

      if (nObj.color !== undefined && !isAllowedPaletteColor(nObj.color)) {
        return { isValid: false, error: `Unapproved color "${nObj.color}" in node ${nObj.id}.` };
      }

      let nx: number | undefined;
      let ny: number | undefined;
      if (nObj.x !== undefined) {
        if (typeof nObj.x !== 'number' || !Number.isFinite(nObj.x)) return { isValid: false, error: 'Node x coordinate must be a finite number.' };
        nx = nObj.x;
      }
      if (nObj.y !== undefined) {
        if (typeof nObj.y !== 'number' || !Number.isFinite(nObj.y)) return { isValid: false, error: 'Node y coordinate must be a finite number.' };
        ny = nObj.y;
      }

      let shape: 'rect' | 'circle' | 'pill' | undefined;
      if (nObj.shape !== undefined) {
        if (nObj.shape !== 'rect' && nObj.shape !== 'circle' && nObj.shape !== 'pill') {
          return { isValid: false, error: `Invalid node shape: ${nObj.shape}.` };
        }
        shape = nObj.shape;
      }

      resolvedNodes.push({
        id: nObj.id,
        label: nObj.label,
        color: nObj.color as SafePaletteColorKey | string | undefined,
        x: nx,
        y: ny,
        shape,
      });
    }

    if (raw.edges !== undefined) {
      if (!Array.isArray(raw.edges)) {
        return { isValid: false, error: 'Diagram edges must be an array.' };
      }
      if (raw.edges.length > PLOT_LIMITS.MAX_EDGES_COUNT) {
        return { isValid: false, error: `Diagram edges count exceeds maximum of ${PLOT_LIMITS.MAX_EDGES_COUNT}.` };
      }

      for (let eIdx = 0; eIdx < raw.edges.length; eIdx++) {
        const eItem = raw.edges[eIdx];
        if (eItem === null || typeof eItem !== 'object' || Array.isArray(eItem)) {
          return { isValid: false, error: `Diagram edge at index ${eIdx} is invalid.` };
        }
        const eObj = eItem as Record<string, unknown>;

        if (typeof eObj.from !== 'string' || !seenNodeIds.has(eObj.from)) {
          return { isValid: false, error: `Diagram edge from non-existent node: "${eObj.from}".` };
        }
        if (typeof eObj.to !== 'string' || !seenNodeIds.has(eObj.to)) {
          return { isValid: false, error: `Diagram edge to non-existent node: "${eObj.to}".` };
        }

        if (eObj.label !== undefined) {
          if (typeof eObj.label !== 'string') return { isValid: false, error: 'Edge label must be a string.' };
          if (eObj.label.length > PLOT_LIMITS.MAX_LABEL_LENGTH) return { isValid: false, error: 'Edge label exceeds max length.' };
          if (containsActiveContent(eObj.label)) return { isValid: false, error: 'Active content in edge label.' };
        }

        if (eObj.color !== undefined && !isAllowedPaletteColor(eObj.color)) {
          return { isValid: false, error: `Unapproved color "${eObj.color}" in diagram edge.` };
        }

        resolvedEdges.push({
          id: typeof eObj.id === 'string' ? eObj.id : undefined,
          from: eObj.from,
          to: eObj.to,
          label: typeof eObj.label === 'string' ? eObj.label : undefined,
          color: eObj.color as SafePaletteColorKey | string | undefined,
          directed: typeof eObj.directed === 'boolean' ? eObj.directed : true,
        });
      }
    }
  }

  // Validate Provenance / Sources
  const rawProvenanceList: unknown[] = [];
  if (Array.isArray(raw.provenance)) rawProvenanceList.push(...raw.provenance);
  if (Array.isArray(raw.sources)) rawProvenanceList.push(...raw.sources);
  if (Array.isArray(raw.citations)) rawProvenanceList.push(...raw.citations);

  if (rawProvenanceList.length > PLOT_LIMITS.MAX_PROVENANCE_COUNT) {
    return { isValid: false, error: `Provenance items count exceeds maximum of ${PLOT_LIMITS.MAX_PROVENANCE_COUNT}.` };
  }

  const resolvedProvenance: ArtifactProvenance[] = [];
  const seenProvenanceKeys = new Set<string>();

  for (let prIdx = 0; prIdx < rawProvenanceList.length; prIdx++) {
    const prItem = rawProvenanceList[prIdx];
    if (prItem === null || typeof prItem !== 'object' || Array.isArray(prItem)) {
      return { isValid: false, error: `Provenance item at index ${prIdx} is invalid.` };
    }
    const prObj = prItem as Record<string, unknown>;

    if (typeof prObj.label !== 'string' || !prObj.label.trim()) {
      return { isValid: false, error: `Provenance item at index ${prIdx} missing label.` };
    }
    if (prObj.label.length > PLOT_LIMITS.MAX_LABEL_LENGTH) return { isValid: false, error: 'Provenance label exceeds max length.' };
    if (containsActiveContent(prObj.label)) return { isValid: false, error: 'Active content in provenance label.' };

    if (prObj.title !== undefined) {
      if (typeof prObj.title !== 'string') return { isValid: false, error: 'Provenance title must be a string.' };
      if (prObj.title.length > PLOT_LIMITS.MAX_TITLE_LENGTH) return { isValid: false, error: 'Provenance title exceeds max length.' };
      if (containsActiveContent(prObj.title)) return { isValid: false, error: 'Active content in provenance title.' };
    }

    if (prObj.description !== undefined) {
      if (typeof prObj.description !== 'string') return { isValid: false, error: 'Provenance description must be a string.' };
      if (prObj.description.length > PLOT_LIMITS.MAX_DESCRIPTION_LENGTH) return { isValid: false, error: 'Provenance description exceeds max length.' };
      if (containsActiveContent(prObj.description)) return { isValid: false, error: 'Active content in provenance description.' };
    }

    if (prObj.url !== undefined) {
      if (typeof prObj.url !== 'string') return { isValid: false, error: 'Provenance URL must be a string.' };
      if (!isSafeUrl(prObj.url)) {
        return { isValid: false, error: `Unsafe or invalid URL protocol in provenance: "${prObj.url}".` };
      }
    }

    const key = (prObj.id as string) || prObj.label || (prObj.url as string) || String(prIdx);
    if (!seenProvenanceKeys.has(key)) {
      seenProvenanceKeys.add(key);
      resolvedProvenance.push({
        id: typeof prObj.id === 'string' ? prObj.id : undefined,
        label: prObj.label,
        url: typeof prObj.url === 'string' ? prObj.url : undefined,
        title: typeof prObj.title === 'string' ? prObj.title : undefined,
        description: typeof prObj.description === 'string' ? prObj.description : undefined,
      });
    }
  }

  return {
    isValid: true,
    payload: {
      id: typeof raw.id === 'string' ? raw.id : undefined,
      type: plotType,
      title: typeof raw.title === 'string' ? raw.title : undefined,
      description: typeof raw.description === 'string' ? raw.description : undefined,
      altText: typeof raw.altText === 'string' ? raw.altText : undefined,
      ariaLabel: typeof raw.ariaLabel === 'string' ? raw.ariaLabel : undefined,
      xAxis,
      yAxis,
      series: resolvedSeries,
      nodes: resolvedNodes,
      edges: resolvedEdges,
      provenance: resolvedProvenance,
    },
  };
}

/**
 * Formats numbers concisely for tick marks.
 */
function formatTick(val: number): string {
  if (Math.abs(val) >= 1e6 || (Math.abs(val) > 0 && Math.abs(val) < 1e-3)) {
    return val.toExponential(2);
  }
  const rounded = Math.round(val * 100) / 100;
  return String(rounded);
}

/**
 * Standalone, declarative safe plot & diagram renderer.
 */
export function SafePlotRenderer(props: SafePlotRendererProps): JSX.Element {
  const generatedId = useId();
  const rootId = `safe-plot-${generatedId}`;
  const titleId = `safe-plot-title-${generatedId}`;
  const svgTitleId = `safe-plot-svg-title-${generatedId}`;
  const svgDescId = `safe-plot-svg-desc-${generatedId}`;
  const provenanceHeadingId = `safe-plot-provenance-${generatedId}`;
  const arrowMarkerId = `diagram-arrow-${generatedId}`;

  // Assemble candidate payload without mutating props
  const validationResult = useMemo<ValidationResult>(() => {
    try {
      if (props.payload !== undefined && props.payload !== null) {
        return validatePlotPayload(props.payload);
      }

      // If payload is not provided, evaluate direct props
      if (props.type) {
        const candidate = {
          type: props.type,
          title: props.title,
          description: props.description,
          altText: props.altText,
          series: props.series,
          data: props.data,
          nodes: props.nodes,
          edges: props.edges,
          xAxis: props.xAxis,
          yAxis: props.yAxis,
          provenance: props.provenance,
          sources: props.sources,
          citations: props.citations,
          ariaLabel: props['aria-label'],
        };
        return validatePlotPayload(candidate);
      }

      return { isValid: false, error: 'No valid plot payload provided.' };
    } catch {
      return { isValid: false, error: 'Internal validation failure.' };
    }
  }, [
    props.payload,
    props.type,
    props.title,
    props.description,
    props.altText,
    props.series,
    props.data,
    props.nodes,
    props.edges,
    props.xAxis,
    props.yAxis,
    props.provenance,
    props.sources,
    props.citations,
    props['aria-label'],
  ]);

  // Deterministic sanitized fallback on error
  if (!validationResult.isValid) {
    return (
      <div
        role="alert"
        aria-live="polite"
        data-testid="safe-plot-error"
        className={`my-3 p-4 bg-background border border-accent/40 rounded text-foreground font-serif text-sm ${props.className ?? ''}`}
      >
        <div className="flex items-center space-x-2 text-accent font-semibold mb-1">
          <span aria-hidden="true">⚠</span>
          <span>Plot Rendering Error</span>
        </div>
        <p className="text-foreground/90 font-serif text-xs">
          {FIXED_SANITIZED_ERROR_MESSAGE}
        </p>
      </div>
    );
  }

  const payload = validationResult.payload;

  // ViewBox dimensions & layout margins
  const svgWidth = 600;
  const svgHeight = 400;
  const padding = { top: 40, right: 30, bottom: 50, left: 60 };
  const plotWidth = svgWidth - padding.left - padding.right;
  const plotHeight = svgHeight - padding.top - padding.bottom;

  // Compute domains and scales for line, bar, scatter
  const { minX, maxX, minY, maxY, categories } = useMemo(() => {
    if (payload.type === 'diagram') {
      return { minX: 0, maxX: 100, minY: 0, maxY: 100, categories: [] };
    }

    if (payload.type === 'bar') {
      const cats: string[] = [];
      const seen = new Set<string>();
      let yLowest = 0;
      let yHighest = 0;

      for (const s of payload.series) {
        for (const pt of s.points) {
          const catStr = String(pt.x);
          if (!seen.has(catStr)) {
            seen.add(catStr);
            cats.push(catStr);
          }
          if (pt.y < yLowest) yLowest = pt.y;
          if (pt.y > yHighest) yHighest = pt.y;
        }
      }

      if (yLowest === yHighest) {
        yHighest = yLowest + 1;
      }

      const customMinY = payload.yAxis?.min !== undefined ? payload.yAxis.min : yLowest;
      const customMaxY = payload.yAxis?.max !== undefined ? payload.yAxis.max : yHighest;

      return {
        minX: 0,
        maxX: cats.length,
        minY: customMinY,
        maxY: customMaxY,
        categories: cats,
      };
    }

    // Line and scatter plots
    let xMinVal = Infinity;
    let xMaxVal = -Infinity;
    let yMinVal = Infinity;
    let yMaxVal = -Infinity;

    for (const s of payload.series) {
      for (const pt of s.points) {
        const nx = Number(pt.x);
        if (nx < xMinVal) xMinVal = nx;
        if (nx > xMaxVal) xMaxVal = nx;
        if (pt.y < yMinVal) yMinVal = pt.y;
        if (pt.y > yMaxVal) yMaxVal = pt.y;
      }
    }

    if (!Number.isFinite(xMinVal) || !Number.isFinite(xMaxVal)) {
      xMinVal = 0;
      xMaxVal = 10;
    }
    if (!Number.isFinite(yMinVal) || !Number.isFinite(yMaxVal)) {
      yMinVal = 0;
      yMaxVal = 10;
    }

    if (xMinVal === xMaxVal) {
      xMinVal -= 1;
      xMaxVal += 1;
    }
    if (yMinVal === yMaxVal) {
      yMinVal -= 1;
      yMaxVal += 1;
    }

    const finalMinX = payload.xAxis?.min !== undefined ? payload.xAxis.min : xMinVal;
    const finalMaxX = payload.xAxis?.max !== undefined ? payload.xAxis.max : xMaxVal;
    const finalMinY = payload.yAxis?.min !== undefined ? payload.yAxis.min : yMinVal;
    const finalMaxY = payload.yAxis?.max !== undefined ? payload.yAxis.max : yMaxVal;

    return {
      minX: finalMinX,
      maxX: finalMaxX,
      minY: finalMinY,
      maxY: finalMaxY,
      categories: [],
    };
  }, [payload]);

  // Coordinate mapper functions
  const scaleX = (val: number): number => {
    if (maxX === minX) return padding.left;
    return padding.left + ((val - minX) / (maxX - minX)) * plotWidth;
  };

  const scaleY = (val: number): number => {
    if (maxY === minY) return padding.top + plotHeight;
    return padding.top + plotHeight - ((val - minY) / (maxY - minY)) * plotHeight;
  };

  // Deterministic Nonvisual Summary Text
  const nonvisualSummaryText = useMemo(() => {
    if (payload.type === 'diagram') {
      return `Diagram with ${payload.nodes.length} nodes and ${payload.edges.length} connections.`;
    }

    const totalPoints = payload.series.reduce((sum, s) => sum + s.points.length, 0);
    if (payload.type === 'bar') {
      return `Bar chart with ${payload.series.length} series across ${categories.length} categories. Values range from ${minY} to ${maxY}.`;
    }
    return `${payload.type === 'line' ? 'Line' : 'Scatter'} plot with ${payload.series.length} series and ${totalPoints} points. X ranges from ${minX} to ${maxX}, Y ranges from ${minY} to ${maxY}.`;
  }, [payload, categories, minX, maxX, minY, maxY]);

  const accessibleTitle = payload.title || `${payload.type.toUpperCase()} Visual Artifact`;
  const accessibleAlt = payload.altText || payload.ariaLabel || props['aria-label'] || nonvisualSummaryText;

  // Diagram Node Coordinate Calculator (ring layout if coordinates omitted)
  const diagramNodePositions = useMemo(() => {
    if (payload.type !== 'diagram') return new Map<string, { x: number; y: number }>();

    const positions = new Map<string, { x: number; y: number }>();
    const nodes = payload.nodes;
    const cx = svgWidth / 2;
    const cy = svgHeight / 2;
    const radius = Math.min(plotWidth, plotHeight) * 0.38;

    for (let i = 0; i < nodes.length; i++) {
      const node = nodes[i];
      if (node.x !== undefined && node.y !== undefined) {
        const xPos = padding.left + (node.x / 100) * plotWidth;
        const yPos = padding.top + (node.y / 100) * plotHeight;
        positions.set(node.id, { x: xPos, y: yPos });
      } else {
        const angle = (2 * Math.PI * i) / nodes.length - Math.PI / 2;
        const xPos = cx + radius * Math.cos(angle);
        const yPos = cy + radius * Math.sin(angle);
        positions.set(node.id, { x: xPos, y: yPos });
      }
    }

    return positions;
  }, [payload, plotWidth, plotHeight]);

  return (
    <article
      id={rootId}
      role="region"
      aria-labelledby={payload.title ? titleId : props['aria-labelledby']}
      aria-label={props['aria-label'] || (payload.title || props['aria-labelledby'] ? undefined : accessibleTitle)}
      className={`safe-plot-artifact bg-background text-foreground font-serif p-4 rounded border border-foreground/20 ${props.className ?? ''}`}
      data-testid="safe-plot-renderer"
      data-plot-type={payload.type}
    >
      {/* Title Header */}
      {payload.title && (
        <header className="mb-3 pb-2 border-b border-foreground/20">
          <h2 id={titleId} className="text-lg font-bold text-accent font-serif">
            {payload.title}
          </h2>
          {payload.description && (
            <p className="text-xs text-foreground/80 mt-1 font-serif">
              {payload.description}
            </p>
          )}
        </header>
      )}

      {/* Primary SVG Graphic Container */}
      <div
        className="plot-container relative overflow-x-auto my-2 focus:outline-none focus:ring-1 focus:ring-accent rounded"
        tabIndex={0}
        role="region"
        aria-label={`${accessibleTitle} visual graphic`}
      >
        <svg
          viewBox={`0 0 ${svgWidth} ${svgHeight}`}
          className="w-full h-auto max-w-full block"
          role="img"
          aria-labelledby={`${svgTitleId} ${svgDescId}`}
          aria-roledescription="plot"
          tabIndex={0}
        >
          <title id={svgTitleId}>{accessibleTitle}</title>
          <desc id={svgDescId}>{accessibleAlt}</desc>

          {/* SVG Definitions */}
          <defs>
            <marker
              id={arrowMarkerId}
              viewBox="0 0 10 10"
              refX="10"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 0 L 10 5 L 0 10 z" fill={TOKENS.colors.accent} />
            </marker>
          </defs>

          {/* Background area */}
          <rect
            x={0}
            y={0}
            width={svgWidth}
            height={svgHeight}
            fill={TOKENS.colors.background}
          />

          {/* Render Line, Bar, or Scatter Plot */}
          {payload.type !== 'diagram' && (
            <g role="group" aria-label="Plot content">
              {/* Grid Lines */}
              <g role="presentation" strokeDasharray="3 3" opacity={0.2}>
                {[0, 0.25, 0.5, 0.75, 1].map((frac, idx) => {
                  const yVal = minY + frac * (maxY - minY);
                  const yPos = scaleY(yVal);
                  return (
                    <line
                      key={`hgrid-${idx}`}
                      x1={padding.left}
                      y1={yPos}
                      x2={padding.left + plotWidth}
                      y2={yPos}
                      stroke={TOKENS.colors.foreground}
                    />
                  );
                })}
              </g>

              {/* Y Axis Line & Ticks */}
              <line
                x1={padding.left}
                y1={padding.top}
                x2={padding.left}
                y2={padding.top + plotHeight}
                stroke={TOKENS.colors.foreground}
                strokeWidth={1.5}
                opacity={0.6}
              />
              {[0, 0.25, 0.5, 0.75, 1].map((frac, idx) => {
                const yVal = minY + frac * (maxY - minY);
                const yPos = scaleY(yVal);
                return (
                  <g key={`ytick-${idx}`} role="presentation">
                    <line
                      x1={padding.left - 4}
                      y1={yPos}
                      x2={padding.left}
                      y2={yPos}
                      stroke={TOKENS.colors.foreground}
                    />
                    <text
                      x={padding.left - 8}
                      y={yPos + 3}
                      textAnchor="end"
                      fill={TOKENS.colors.foreground}
                      fontSize="10"
                      fontFamily={TOKENS.fontFamily.computerModernMono}
                    >
                      {formatTick(yVal)}
                    </text>
                  </g>
                );
              })}

              {/* X Axis Line */}
              <line
                x1={padding.left}
                y1={padding.top + plotHeight}
                x2={padding.left + plotWidth}
                y2={padding.top + plotHeight}
                stroke={TOKENS.colors.foreground}
                strokeWidth={1.5}
                opacity={0.6}
              />

              {/* X Ticks for Line / Scatter */}
              {payload.type !== 'bar' && (
                <g role="presentation">
                  {[0, 0.25, 0.5, 0.75, 1].map((frac, idx) => {
                    const xVal = minX + frac * (maxX - minX);
                    const xPos = scaleX(xVal);
                    return (
                      <g key={`xtick-${idx}`}>
                        <line
                          x1={xPos}
                          y1={padding.top + plotHeight}
                          x2={xPos}
                          y2={padding.top + plotHeight + 4}
                          stroke={TOKENS.colors.foreground}
                        />
                        <text
                          x={xPos}
                          y={padding.top + plotHeight + 16}
                          textAnchor="middle"
                          fill={TOKENS.colors.foreground}
                          fontSize="10"
                          fontFamily={TOKENS.fontFamily.computerModernMono}
                        >
                          {formatTick(xVal)}
                        </text>
                      </g>
                    );
                  })}
                </g>
              )}

              {/* X Axis Titles */}
              {payload.xAxis?.title && (
                <text
                  x={padding.left + plotWidth / 2}
                  y={padding.top + plotHeight + 36}
                  textAnchor="middle"
                  fill={TOKENS.colors.foreground}
                  fontSize="11"
                  fontFamily={TOKENS.fontFamily.computerModern}
                >
                  {payload.xAxis.title}
                </text>
              )}

              {/* Y Axis Titles */}
              {payload.yAxis?.title && (
                <text
                  x={16}
                  y={padding.top + plotHeight / 2}
                  textAnchor="middle"
                  transform={`rotate(-90 16 ${padding.top + plotHeight / 2})`}
                  fill={TOKENS.colors.foreground}
                  fontSize="11"
                  fontFamily={TOKENS.fontFamily.computerModern}
                >
                  {payload.yAxis.title}
                </text>
              )}

              {/* Bar Chart Bars */}
              {payload.type === 'bar' && (
                <g role="group" aria-label="Bar series">
                  {categories.map((cat, cIdx) => {
                    const slotWidth = plotWidth / categories.length;
                    const seriesCount = payload.series.length;
                    const barGroupWidth = slotWidth * 0.7;
                    const barWidth = Math.max(4, barGroupWidth / seriesCount);
                    const groupLeft = padding.left + cIdx * slotWidth + slotWidth * 0.15;
                    const zeroY = scaleY(0);

                    return (
                      <g key={`cat-${cIdx}`} role="group" aria-label={`Category ${cat}`}>
                        {payload.series.map((series, sIdx) => {
                          const pt = series.points.find((p) => String(p.x) === cat);
                          if (!pt) return null;
                          const seriesColor = resolvePaletteColor(
                            series.color,
                            DEFAULT_SERIES_PALETTE[sIdx % DEFAULT_SERIES_PALETTE.length],
                          );
                          const barX = groupLeft + sIdx * barWidth;
                          const barY = pt.y >= 0 ? scaleY(pt.y) : zeroY;
                          const barHeight = Math.max(1, Math.abs(scaleY(pt.y) - zeroY));
                          const ptLabel = `${series.name ? `${series.name}: ` : ''}${cat} = ${pt.y}${pt.label ? ` (${pt.label})` : ''}`;

                          return (
                            <rect
                              key={`bar-${sIdx}-${cIdx}`}
                              x={barX}
                              y={barY}
                              width={Math.max(2, barWidth - 1)}
                              height={barHeight}
                              fill={seriesColor}
                              tabIndex={0}
                              role="graphics-symbol"
                              aria-label={ptLabel}
                              className="focus:outline-none focus:stroke-white focus:stroke-2"
                            />
                          );
                        })}

                        {/* Category label under axis */}
                        <text
                          x={padding.left + cIdx * slotWidth + slotWidth / 2}
                          y={padding.top + plotHeight + 16}
                          textAnchor="middle"
                          fill={TOKENS.colors.foreground}
                          fontSize="10"
                          fontFamily={TOKENS.fontFamily.computerModern}
                        >
                          {cat}
                        </text>
                      </g>
                    );
                  })}
                </g>
              )}

              {/* Line & Scatter Series Elements */}
              {payload.type !== 'bar' && (
                <g role="group" aria-label="Data series">
                  {payload.series.map((series, sIdx) => {
                    const seriesColor = resolvePaletteColor(
                      series.color,
                      DEFAULT_SERIES_PALETTE[sIdx % DEFAULT_SERIES_PALETTE.length],
                    );

                    // Polyline path for line plots
                    const pathD =
                      payload.type === 'line' && series.points.length > 0
                        ? series.points
                            .map((pt, pIdx) => {
                              const xPos = scaleX(Number(pt.x));
                              const yPos = scaleY(pt.y);
                              return `${pIdx === 0 ? 'M' : 'L'} ${xPos} ${yPos}`;
                            })
                            .join(' ')
                        : '';

                    return (
                      <g key={`series-${sIdx}`} role="group" aria-label={series.name || `Series ${sIdx + 1}`}>
                        {payload.type === 'line' && pathD && (
                          <path
                            d={pathD}
                            fill="none"
                            stroke={seriesColor}
                            strokeWidth={2}
                            role="presentation"
                          />
                        )}

                        {series.points.map((pt, pIdx) => {
                          const cx = scaleX(Number(pt.x));
                          const cy = scaleY(pt.y);
                          const ptLabel = `${series.name ? `${series.name}: ` : ''}(${pt.x}, ${pt.y})${pt.label ? ` - ${pt.label}` : ''}`;

                          return (
                            <circle
                              key={`pt-${sIdx}-${pIdx}`}
                              cx={cx}
                              cy={cy}
                              r={payload.type === 'scatter' ? 5 : 4}
                              fill={seriesColor}
                              stroke={TOKENS.colors.background}
                              strokeWidth={1}
                              tabIndex={0}
                              role="graphics-symbol"
                              aria-label={ptLabel}
                              className="focus:outline-none focus:stroke-white focus:stroke-2"
                            />
                          );
                        })}
                      </g>
                    );
                  })}
                </g>
              )}
            </g>
          )}

          {/* Render Diagram Elements */}
          {payload.type === 'diagram' && (
            <g role="group" aria-label="Diagram content">
              {/* Diagram Edges */}
              <g role="group" aria-label="Diagram connections">
                {payload.edges.map((edge, eIdx) => {
                  const fromPos = diagramNodePositions.get(edge.from);
                  const toPos = diagramNodePositions.get(edge.to);
                  if (!fromPos || !toPos) return null;

                  const dx = toPos.x - fromPos.x;
                  const dy = toPos.y - fromPos.y;
                  const dist = Math.hypot(dx, dy) || 1;
                  const offset = 26;
                  const x1 = fromPos.x + (dx / dist) * offset;
                  const y1 = fromPos.y + (dy / dist) * offset;
                  const x2 = toPos.x - (dx / dist) * offset;
                  const y2 = toPos.y - (dy / dist) * offset;
                  const edgeColor = resolvePaletteColor(edge.color, TOKENS.colors.accent);
                  const edgeLabel = `Connection from ${edge.from} to ${edge.to}${edge.label ? `: ${edge.label}` : ''}`;

                  return (
                    <g key={`edge-${eIdx}`} role="graphics-symbol" aria-label={edgeLabel}>
                      <line
                        x1={x1}
                        y1={y1}
                        x2={x2}
                        y2={y2}
                        stroke={edgeColor}
                        strokeWidth={2}
                        markerEnd={edge.directed !== false ? `url(#${arrowMarkerId})` : undefined}
                      />
                      {edge.label && (
                        <text
                          x={(x1 + x2) / 2}
                          y={(y1 + y2) / 2 - 6}
                          textAnchor="middle"
                          fill={TOKENS.colors.foreground}
                          fontSize="10"
                          fontFamily={TOKENS.fontFamily.computerModern}
                        >
                          {edge.label}
                        </text>
                      )}
                    </g>
                  );
                })}
              </g>

              {/* Diagram Nodes */}
              <g role="group" aria-label="Diagram nodes">
                {payload.nodes.map((node, nIdx) => {
                  const pos = diagramNodePositions.get(node.id);
                  if (!pos) return null;
                  const nodeColor = resolvePaletteColor(
                    node.color,
                    DEFAULT_SERIES_PALETTE[nIdx % DEFAULT_SERIES_PALETTE.length],
                  );
                  const shape = node.shape || 'rect';

                  return (
                    <g
                      key={`node-${node.id}`}
                      tabIndex={0}
                      role="graphics-symbol"
                      aria-label={`Node ${node.id}: ${node.label}`}
                      className="focus:outline-none focus:stroke-white focus:stroke-2"
                    >
                      {shape === 'circle' ? (
                        <circle
                          cx={pos.x}
                          cy={pos.y}
                          r={22}
                          fill={TOKENS.colors.background}
                          stroke={nodeColor}
                          strokeWidth={2}
                        />
                      ) : (
                        <rect
                          x={pos.x - 42}
                          y={pos.y - 18}
                          width={84}
                          height={36}
                          rx={shape === 'pill' ? 18 : 6}
                          fill={TOKENS.colors.background}
                          stroke={nodeColor}
                          strokeWidth={2}
                        />
                      )}
                      <text
                        x={pos.x}
                        y={pos.y + 4}
                        textAnchor="middle"
                        fill={TOKENS.colors.foreground}
                        fontSize="11"
                        fontFamily={TOKENS.fontFamily.computerModern}
                      >
                        {node.label}
                      </text>
                    </g>
                  );
                })}
              </g>
            </g>
          )}
        </svg>
      </div>

      {/* Series Legend when multiple series are present */}
      {payload.type !== 'diagram' && payload.series.length > 1 && (
        <div
          className="flex flex-wrap items-center justify-center gap-4 mt-2 mb-1 text-xs font-serif text-foreground/90"
          role="list"
          aria-label="Plot series legend"
        >
          {payload.series.map((series, sIdx) => {
            const seriesColor = resolvePaletteColor(
              series.color,
              DEFAULT_SERIES_PALETTE[sIdx % DEFAULT_SERIES_PALETTE.length],
            );
            return (
              <div key={`leg-${sIdx}`} className="flex items-center space-x-1.5" role="listitem">
                <span
                  className="inline-block w-3 h-3 rounded-full"
                  style={{ backgroundColor: seriesColor }}
                  aria-hidden="true"
                />
                <span>{series.name || `Series ${sIdx + 1}`}</span>
              </div>
            );
          })}
        </div>
      )}

      {/* Deterministic Nonvisual Summary & Data Table */}
      <section
        className="mt-3 text-xs font-serif"
        data-testid="safe-plot-summary"
        aria-label="Nonvisual plot summary"
      >
        <details className="border border-foreground/20 rounded p-2 bg-background">
          <summary className="cursor-pointer text-accent font-semibold hover:underline focus:outline-none focus:ring-1 focus:ring-accent">
            Nonvisual Data Summary & Table
          </summary>
          <div className="mt-2 text-foreground/80 space-y-2">
            <p className="italic text-xs">{nonvisualSummaryText}</p>

            {payload.type !== 'diagram' ? (
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse border border-foreground/20 text-[11px] font-mono">
                  <thead>
                    <tr className="bg-foreground/10 text-foreground">
                      <th className="p-1 border border-foreground/20">Series</th>
                      <th className="p-1 border border-foreground/20">X</th>
                      <th className="p-1 border border-foreground/20">Y</th>
                      <th className="p-1 border border-foreground/20">Label</th>
                    </tr>
                  </thead>
                  <tbody>
                    {payload.series.flatMap((s, sIdx) =>
                      s.points.map((pt, pIdx) => (
                        <tr key={`tbl-${sIdx}-${pIdx}`} className="border-b border-foreground/10">
                          <td className="p-1 border border-foreground/20">{s.name || `Series ${sIdx + 1}`}</td>
                          <td className="p-1 border border-foreground/20">{String(pt.x)}</td>
                          <td className="p-1 border border-foreground/20">{String(pt.y)}</td>
                          <td className="p-1 border border-foreground/20">{pt.label || '-'}</td>
                        </tr>
                      )),
                    )}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="space-y-2">
                <div className="overflow-x-auto">
                  <h4 className="font-bold text-accent text-xs mb-1">Nodes</h4>
                  <table className="w-full text-left border-collapse border border-foreground/20 text-[11px] font-mono">
                    <thead>
                      <tr className="bg-foreground/10 text-foreground">
                        <th className="p-1 border border-foreground/20">ID</th>
                        <th className="p-1 border border-foreground/20">Label</th>
                        <th className="p-1 border border-foreground/20">Shape</th>
                      </tr>
                    </thead>
                    <tbody>
                      {payload.nodes.map((node) => (
                        <tr key={`ntbl-${node.id}`} className="border-b border-foreground/10">
                          <td className="p-1 border border-foreground/20">{node.id}</td>
                          <td className="p-1 border border-foreground/20">{node.label}</td>
                          <td className="p-1 border border-foreground/20">{node.shape || 'rect'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {payload.edges.length > 0 && (
                  <div className="overflow-x-auto">
                    <h4 className="font-bold text-accent text-xs mb-1">Connections</h4>
                    <table className="w-full text-left border-collapse border border-foreground/20 text-[11px] font-mono">
                      <thead>
                        <tr className="bg-foreground/10 text-foreground">
                          <th className="p-1 border border-foreground/20">From</th>
                          <th className="p-1 border border-foreground/20">To</th>
                          <th className="p-1 border border-foreground/20">Label</th>
                          <th className="p-1 border border-foreground/20">Directed</th>
                        </tr>
                      </thead>
                      <tbody>
                        {payload.edges.map((edge, eIdx) => (
                          <tr key={`etbl-${eIdx}`} className="border-b border-foreground/10">
                            <td className="p-1 border border-foreground/20">{edge.from}</td>
                            <td className="p-1 border border-foreground/20">{edge.to}</td>
                            <td className="p-1 border border-foreground/20">{edge.label || '-'}</td>
                            <td className="p-1 border border-foreground/20">{edge.directed !== false ? 'Yes' : 'No'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </div>
        </details>
      </section>

      {/* Artifact Provenance & Sources Section */}
      {payload.provenance.length > 0 && (
        <section
          aria-labelledby={provenanceHeadingId}
          className="mt-4 pt-3 border-t border-foreground/20 text-xs font-serif"
          data-testid="safe-plot-provenance-section"
        >
          <h3
            id={provenanceHeadingId}
            className="text-xs uppercase tracking-widest text-accent font-bold mb-2"
          >
            Artifact Provenance & Sources
          </h3>
          <ol className="list-decimal list-inside space-y-1.5">
            {payload.provenance.map((item, idx) => {
              const safe = item.url ? isSafeUrl(item.url) : false;
              const isAnchor = item.url ? item.url.startsWith('#') : false;

              return (
                <li key={item.id || idx} className="text-foreground/80 leading-relaxed">
                  <span className="font-semibold text-foreground mr-1">
                    {item.label}
                  </span>
                  {item.title && <span className="italic mr-1">{item.title}</span>}
                  {item.url && safe ? (
                    <a
                      href={item.url}
                      target={isAnchor ? undefined : '_blank'}
                      rel={isAnchor ? undefined : 'noopener noreferrer'}
                      className="text-accent underline hover:opacity-80 focus:outline-none focus:ring-1 focus:ring-accent break-all"
                      aria-label={`${item.title || item.label} (opens in new window)`}
                    >
                      {item.url}
                    </a>
                  ) : item.url ? (
                    <span
                      className="text-foreground/60 underline decoration-dotted break-all"
                      aria-disabled="true"
                      data-untrusted-link="true"
                    >
                      {item.url}
                    </span>
                  ) : null}
                  {item.description && (
                    <p className="mt-0.5 text-foreground/70 text-[11px]">
                      {item.description}
                    </p>
                  )}
                </li>
              );
            })}
          </ol>
        </section>
      )}
    </article>
  );
}
