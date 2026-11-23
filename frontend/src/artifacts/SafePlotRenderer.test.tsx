import { describe, it, expect } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import {
  SafePlotRenderer,
  validatePlotPayload,
  isSafeUrl,
  isAllowedPaletteColor,
  resolvePaletteColor,
  containsActiveContent,
  FIXED_SANITIZED_ERROR_MESSAGE,
  PLOT_LIMITS,
  type SafePlotPayload,
} from './SafePlotRenderer';
import { TOKENS } from '../tokens';

describe('SafePlotRenderer', () => {
  describe('Valid render types', () => {
    it('renders a valid line plot with SVG, path, points, and semantic container', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        title: 'Linear Acceleration',
        description: 'Velocity over time under constant acceleration.',
        series: [
          {
            name: 'Velocity',
            color: 'accent',
            points: [
              { x: 0, y: 0, label: 'Start' },
              { x: 1, y: 9.8 },
              { x: 2, y: 19.6, label: 'Mid' },
            ],
          },
        ],
        xAxis: { title: 'Time (s)', min: 0, max: 2 },
        yAxis: { title: 'Velocity (m/s)', min: 0, max: 20 },
      };

      render(<SafePlotRenderer payload={payload} />);

      const article = screen.getByRole('region', { name: 'Linear Acceleration' });
      expect(article).toBeInTheDocument();
      expect(article).toHaveAttribute('data-plot-type', 'line');

      const svg = screen.getByRole('img', { name: /Linear Acceleration/i });
      expect(svg).toBeInTheDocument();
      expect(svg).toHaveAttribute('aria-roledescription', 'plot');

      // Check points are rendered with role graphics-symbol
      const symbols = screen.getAllByRole('graphics-symbol');
      expect(symbols.length).toBe(3);
      expect(symbols[0]).toHaveAttribute('aria-label', expect.stringContaining('(0, 0) - Start'));
      expect(symbols[1]).toHaveAttribute('aria-label', expect.stringContaining('(1, 9.8)'));
      expect(symbols[2]).toHaveAttribute('aria-label', expect.stringContaining('(2, 19.6) - Mid'));

      // Check axis titles rendered
      expect(screen.getByText('Time (s)')).toBeInTheDocument();
      expect(screen.getByText('Velocity (m/s)')).toBeInTheDocument();
    });

    it('renders a valid scatter plot with symbols and no connecting path', () => {
      const payload: SafePlotPayload = {
        type: 'scatter',
        title: 'Experimental Observations',
        series: [
          {
            name: 'Dataset A',
            color: 'correct',
            points: [
              { x: 1.5, y: 10 },
              { x: 3.0, y: 25 },
              { x: 4.5, y: 40 },
            ],
          },
        ],
      };

      const { container } = render(<SafePlotRenderer payload={payload} />);

      expect(screen.getByRole('region', { name: 'Experimental Observations' })).toBeInTheDocument();
      const svg = screen.getByRole('img', { name: /Experimental Observations/i });
      expect(svg).toBeInTheDocument();

      // Scatter plots have circles but no <path> connecting points
      const paths = container.querySelectorAll('svg path');
      expect(paths.length).toBe(1); // Only the defs marker path if present, none for series
      const symbols = screen.getAllByRole('graphics-symbol');
      expect(symbols.length).toBe(3);
    });

    it('renders a valid bar chart with rect elements and categorical labels', () => {
      const payload: SafePlotPayload = {
        type: 'bar',
        title: 'Weekly Study Hours',
        series: [
          {
            name: 'Hours',
            color: 'accent',
            points: [
              { x: 'Mon', y: 3 },
              { x: 'Tue', y: 5 },
              { x: 'Wed', y: 4 },
            ],
          },
        ],
        yAxis: { title: 'Hours', min: 0, max: 6 },
      };

      render(<SafePlotRenderer payload={payload} />);

      expect(screen.getByRole('region', { name: 'Weekly Study Hours' })).toBeInTheDocument();
      const bars = screen.getAllByRole('graphics-symbol');
      expect(bars.length).toBe(3);
      expect(bars[0]).toHaveAttribute('aria-label', expect.stringContaining('Mon = 3'));
      expect(bars[1]).toHaveAttribute('aria-label', expect.stringContaining('Tue = 5'));
      expect(bars[2]).toHaveAttribute('aria-label', expect.stringContaining('Wed = 4'));

      // Category labels visible (rendered in SVG and summary table)
      expect(screen.getAllByText('Mon').length).toBeGreaterThanOrEqual(1);
      expect(screen.getAllByText('Tue').length).toBeGreaterThanOrEqual(1);
      expect(screen.getAllByText('Wed').length).toBeGreaterThanOrEqual(1);
    });

    it('renders a valid diagram with nodes and directed edges', () => {
      const payload: SafePlotPayload = {
        type: 'diagram',
        title: 'Finite State Automaton',
        nodes: [
          { id: 'q0', label: 'Initial State', shape: 'circle', color: 'accent' },
          { id: 'q1', label: 'Processing', shape: 'rect', color: 'foreground' },
          { id: 'q2', label: 'Accept State', shape: 'pill', color: 'correct' },
        ],
        edges: [
          { from: 'q0', to: 'q1', label: 'read 0' },
          { from: 'q1', to: 'q2', label: 'read 1', directed: true },
        ],
      };

      render(<SafePlotRenderer payload={payload} />);

      expect(screen.getByRole('region', { name: 'Finite State Automaton' })).toBeInTheDocument();
      expect(screen.getAllByText('Initial State').length).toBeGreaterThanOrEqual(1);
      expect(screen.getAllByText('Processing').length).toBeGreaterThanOrEqual(1);
      expect(screen.getAllByText('Accept State').length).toBeGreaterThanOrEqual(1);
      expect(screen.getAllByText('read 0').length).toBeGreaterThanOrEqual(1);
      expect(screen.getAllByText('read 1').length).toBeGreaterThanOrEqual(1);
    });

    it('accepts direct props without wrapping in payload property', () => {
      render(
        <SafePlotRenderer
          type="line"
          title="Direct Props Line"
          data={[
            { x: 1, y: 2 },
            { x: 2, y: 4 },
          ]}
        />,
      );

      expect(screen.getByRole('region', { name: 'Direct Props Line' })).toBeInTheDocument();
      expect(screen.getAllByRole('graphics-symbol').length).toBe(2);
    });
  });

  describe('Bounds and Limits Enforcement', () => {
    it('rejects title exceeding MAX_TITLE_LENGTH', () => {
      const longTitle = 'A'.repeat(PLOT_LIMITS.MAX_TITLE_LENGTH + 1);
      const payload: SafePlotPayload = {
        type: 'line',
        title: longTitle,
        series: [{ points: [{ x: 1, y: 2 }] }],
      };

      render(<SafePlotRenderer payload={payload} />);
      const error = screen.getByRole('alert');
      expect(error).toBeInTheDocument();
      expect(error).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('rejects description exceeding MAX_DESCRIPTION_LENGTH', () => {
      const longDesc = 'B'.repeat(PLOT_LIMITS.MAX_DESCRIPTION_LENGTH + 1);
      const payload: SafePlotPayload = {
        type: 'line',
        description: longDesc,
        series: [{ points: [{ x: 1, y: 2 }] }],
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('rejects altText exceeding MAX_ALT_TEXT_LENGTH', () => {
      const longAlt = 'C'.repeat(PLOT_LIMITS.MAX_ALT_TEXT_LENGTH + 1);
      const payload: SafePlotPayload = {
        type: 'line',
        altText: longAlt,
        series: [{ points: [{ x: 1, y: 2 }] }],
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('rejects series count exceeding MAX_SERIES_COUNT', () => {
      const seriesList = Array.from({ length: PLOT_LIMITS.MAX_SERIES_COUNT + 1 }, (_, i) => ({
        name: `Series ${i}`,
        points: [{ x: 0, y: i }],
      }));
      const payload: SafePlotPayload = {
        type: 'line',
        series: seriesList,
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('rejects points per series exceeding MAX_POINTS_PER_SERIES', () => {
      const points = Array.from({ length: PLOT_LIMITS.MAX_POINTS_PER_SERIES + 1 }, (_, i) => ({
        x: i,
        y: i * 2,
      }));
      const payload: SafePlotPayload = {
        type: 'line',
        series: [{ points }],
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('rejects coordinates exceeding MAX_COORDINATE_VALUE', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        series: [{ points: [{ x: 0, y: PLOT_LIMITS.MAX_COORDINATE_VALUE + 100 }] }],
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('rejects non-finite coordinate values (NaN, Infinity)', () => {
      const payloadWithNaN: SafePlotPayload = {
        type: 'line',
        series: [{ points: [{ x: 0, y: NaN }] }],
      };
      render(<SafePlotRenderer payload={payloadWithNaN} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);

      const payloadWithInf: SafePlotPayload = {
        type: 'line',
        series: [{ points: [{ x: 0, y: Infinity }] }],
      };
      render(<SafePlotRenderer payload={payloadWithInf} />);
      expect(screen.getAllByRole('alert')[0]).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('rejects diagram exceeding MAX_NODES_COUNT', () => {
      const nodes = Array.from({ length: PLOT_LIMITS.MAX_NODES_COUNT + 1 }, (_, i) => ({
        id: `n${i}`,
        label: `Node ${i}`,
      }));
      const payload: SafePlotPayload = {
        type: 'diagram',
        nodes,
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('rejects diagram with duplicate node IDs', () => {
      const payload: SafePlotPayload = {
        type: 'diagram',
        nodes: [
          { id: 'dup', label: 'Node 1' },
          { id: 'dup', label: 'Node 2' },
        ],
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('rejects diagram edge referencing non-existent node', () => {
      const payload: SafePlotPayload = {
        type: 'diagram',
        nodes: [{ id: 'validNode', label: 'Valid Node' }],
        edges: [{ from: 'validNode', to: 'ghostNode' }],
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('rejects axis when min is greater than or equal to max', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        series: [{ points: [{ x: 1, y: 2 }] }],
        xAxis: { min: 10, max: 5 },
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });
  });

  describe('Application Palette Bounds & Enforcement', () => {
    it('accepts all approved named palette tokens', () => {
      const tokens = ['accent', 'foreground', 'correct', 'incorrect', 'background'] as const;
      for (const token of tokens) {
        expect(isAllowedPaletteColor(token)).toBe(true);
      }
    });

    it('accepts approved hex color values matching application tokens', () => {
      expect(isAllowedPaletteColor(TOKENS.colors.accent)).toBe(true);
      expect(isAllowedPaletteColor(TOKENS.colors.foreground)).toBe(true);
      expect(isAllowedPaletteColor(TOKENS.colors.correct)).toBe(true);
      expect(isAllowedPaletteColor(TOKENS.colors.incorrect)).toBe(true);
      expect(isAllowedPaletteColor(TOKENS.colors.background)).toBe(true);
    });

    it('rejects arbitrary unapproved colors', () => {
      expect(isAllowedPaletteColor('red')).toBe(false);
      expect(isAllowedPaletteColor('#ff0000')).toBe(false);
      expect(isAllowedPaletteColor('rgb(255, 0, 0)')).toBe(false);
      expect(isAllowedPaletteColor('hsl(120, 100%, 50%)')).toBe(false);
      expect(isAllowedPaletteColor('blue')).toBe(false);
      expect(isAllowedPaletteColor('#123456')).toBe(false);
    });

    it('rejects payload with an unapproved color and renders fallback error', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        series: [
          {
            name: 'Invalid Color Series',
            color: 'rgb(255, 0, 0)',
            points: [{ x: 1, y: 2 }],
          },
        ],
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('cycles through approved application tokens when colors are omitted', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        title: 'Multi Series Cycle',
        series: [
          { name: 'S1', points: [{ x: 1, y: 2 }] },
          { name: 'S2', points: [{ x: 1, y: 3 }] },
          { name: 'S3', points: [{ x: 1, y: 4 }] },
          { name: 'S4', points: [{ x: 1, y: 5 }] },
        ],
      };

      render(<SafePlotRenderer payload={payload} />);
      const legend = screen.getByRole('list', { name: 'Plot series legend' });
      expect(legend).toBeInTheDocument();
      expect(within(legend).getByText('S1')).toBeInTheDocument();
      expect(within(legend).getByText('S2')).toBeInTheDocument();
      expect(within(legend).getByText('S3')).toBeInTheDocument();
      expect(within(legend).getByText('S4')).toBeInTheDocument();
    });

    it('resolves named palette tokens to their exact token hex values', () => {
      expect(resolvePaletteColor('accent')).toBe(TOKENS.colors.accent);
      expect(resolvePaletteColor('foreground')).toBe(TOKENS.colors.foreground);
      expect(resolvePaletteColor('correct')).toBe(TOKENS.colors.correct);
      expect(resolvePaletteColor('incorrect')).toBe(TOKENS.colors.incorrect);
      expect(resolvePaletteColor('background')).toBe(TOKENS.colors.background);
    });
  });

  describe('Accessibility & Nonvisual Summary', () => {
    it('provides semantic container with accessible role and aria attributes', () => {
      render(
        <SafePlotRenderer
          payload={{
            type: 'line',
            title: 'Harmonic Motion',
            altText: 'A sinusoidal wave oscillating between -1 and 1',
            series: [{ points: [{ x: 0, y: 0 }] }],
          }}
        />,
      );

      const article = screen.getByRole('region', { name: 'Harmonic Motion' });
      expect(article).toBeInTheDocument();

      const svg = screen.getByRole('img', { name: /Harmonic Motion/i });
      expect(svg).toHaveAttribute('tabindex', '0');
      expect(svg).toHaveAttribute('aria-roledescription', 'plot');
    });

    it('renders keyboard-focusable graphics-symbol elements for each point', () => {
      render(
        <SafePlotRenderer
          payload={{
            type: 'scatter',
            title: 'Cluster',
            series: [
              {
                points: [
                  { x: 1, y: 2, label: 'Cluster center' },
                  { x: 2, y: 3 },
                ],
              },
            ],
          }}
        />,
      );

      const symbols = screen.getAllByRole('graphics-symbol');
      symbols.forEach((symbol) => {
        expect(symbol).toHaveAttribute('tabindex', '0');
        expect(symbol).toHaveAttribute('aria-label');
      });
    });

    it('renders deterministic nonvisual summary and accessible data table', () => {
      render(
        <SafePlotRenderer
          payload={{
            type: 'line',
            title: 'Deterministic Nonvisual Test',
            series: [
              {
                name: 'DataSeries',
                points: [
                  { x: 1, y: 10, label: 'P1' },
                  { x: 2, y: 20, label: 'P2' },
                ],
              },
            ],
          }}
        />,
      );

      const summarySection = screen.getByTestId('safe-plot-summary');
      expect(summarySection).toBeInTheDocument();

      // Check nonvisual summary text describes data
      expect(
        within(summarySection).getByText(/Line plot with 1 series and 2 points/i),
      ).toBeInTheDocument();

      // Check table has columns and cells
      expect(within(summarySection).getByText('Series')).toBeInTheDocument();
      expect(within(summarySection).getAllByText('DataSeries').length).toBeGreaterThanOrEqual(1);
      expect(within(summarySection).getByText('P1')).toBeInTheDocument();
      expect(within(summarySection).getByText('P2')).toBeInTheDocument();
    });

    it('renders nonvisual table for diagram topology (nodes and connections)', () => {
      render(
        <SafePlotRenderer
          payload={{
            type: 'diagram',
            title: 'Workflow',
            nodes: [
              { id: 'start', label: 'Start Step' },
              { id: 'end', label: 'End Step' },
            ],
            edges: [{ from: 'start', to: 'end', label: 'proceed' }],
          }}
        />,
      );

      const summarySection = screen.getByTestId('safe-plot-summary');
      expect(within(summarySection).getByText('Start Step')).toBeInTheDocument();
      expect(within(summarySection).getByText('End Step')).toBeInTheDocument();
      expect(within(summarySection).getByText('proceed')).toBeInTheDocument();
    });
  });

  describe('Artifact Provenance & Safe Citations', () => {
    it('renders provenance citations with label, title, and description', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        title: 'Thermal Conduction',
        series: [{ points: [{ x: 0, y: 0 }] }],
        provenance: [
          {
            id: 'ref-1',
            label: '[1]',
            title: 'Fourier Law of Heat Conduction',
            description: 'Fundamental equation for heat transfer.',
            url: 'https://example.com/fourier-heat',
          },
        ],
      };

      render(<SafePlotRenderer payload={payload} />);

      const section = screen.getByTestId('safe-plot-provenance-section');
      expect(section).toBeInTheDocument();
      expect(within(section).getByText('[1]')).toBeInTheDocument();
      expect(within(section).getByText('Fourier Law of Heat Conduction')).toBeInTheDocument();
      expect(within(section).getByText('Fundamental equation for heat transfer.')).toBeInTheDocument();

      const link = within(section).getByRole('link', { name: /Fourier Law of Heat Conduction/i });
      expect(link).toHaveAttribute('href', 'https://example.com/fourier-heat');
      expect(link).toHaveAttribute('target', '_blank');
      expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    });

    it('renders safe in-page anchor links without target="_blank"', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        series: [{ points: [{ x: 0, y: 0 }] }],
        provenance: [
          {
            label: 'In-page Anchor',
            url: '#lesson-summary',
          },
        ],
      };

      render(<SafePlotRenderer payload={payload} />);
      const link = screen.getByRole('link', { name: /In-page Anchor/i });
      expect(link).toHaveAttribute('href', '#lesson-summary');
      expect(link).not.toHaveAttribute('target');
    });

    it('deactivates untrusted URLs if encountered in rendering', () => {
      expect(isSafeUrl('javascript:alert(1)')).toBe(false);
      expect(isSafeUrl('data:text/html;base64,PHNjcmlwdD4=')).toBe(false);
      expect(isSafeUrl('//evil.com/hack')).toBe(false);
      expect(isSafeUrl('https://valid.org')).toBe(true);
      expect(isSafeUrl('http://valid.org')).toBe(true);
      expect(isSafeUrl('/internal/path')).toBe(true);
      expect(isSafeUrl('#anchor-id')).toBe(true);
    });
  });

  describe('Injection, Security, & Untrusted Data Safety', () => {
    it('rejects active script tags in title and falls back safely', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        title: '<script>alert("xss")</script>',
        series: [{ points: [{ x: 1, y: 2 }] }],
      };

      render(<SafePlotRenderer payload={payload} />);
      const error = screen.getByRole('alert');
      expect(error).toBeInTheDocument();
      expect(error).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
      expect(document.querySelector('script')).toBeNull();
    });

    it('rejects inline event handlers in description and falls back safely', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        description: '<img src="x" onerror="alert(1)">',
        series: [{ points: [{ x: 1, y: 2 }] }],
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
      expect(document.querySelector('img')).toBeNull();
    });

    it('rejects javascript: URLs in provenance and falls back safely', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        series: [{ points: [{ x: 1, y: 2 }] }],
        provenance: [
          {
            label: 'Malicious Source',
            url: 'javascript:alert(document.cookie)',
          },
        ],
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
      expect(document.querySelector('a[href^="javascript:"]')).toBeNull();
    });

    it('rejects payloads containing function callbacks or arbitrary event handler props', () => {
      const maliciousPayload = {
        type: 'line',
        onClick: () => {
          throw new Error('Exploit executed');
        },
        series: [{ points: [{ x: 1, y: 2 }] }],
      };

      render(<SafePlotRenderer payload={maliciousPayload as unknown as SafePlotPayload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('renders benign HTML-like characters passively without execution or dangerouslySetInnerHTML', () => {
      const payload: SafePlotPayload = {
        type: 'line',
        title: 'Comparison: a < b & c > d',
        series: [
          {
            name: 'Inequality',
            points: [{ x: 1, y: 2, label: 'x < y' }],
          },
        ],
      };

      render(<SafePlotRenderer payload={payload} />);
      expect(screen.getAllByText('Comparison: a < b & c > d').length).toBeGreaterThanOrEqual(1);
      expect(document.querySelector('safe-plot-error')).toBeNull();
    });
  });

  describe('Immutability Guarantees', () => {
    it('accepts deeply frozen payloads without mutation or error', () => {
      const frozenPayload: SafePlotPayload = Object.freeze({
        type: 'line',
        title: Object.freeze('Frozen Title'),
        series: Object.freeze([
          Object.freeze({
            name: Object.freeze('Series A'),
            color: Object.freeze('accent'),
            points: Object.freeze([
              Object.freeze({ x: 1, y: 10 }),
              Object.freeze({ x: 2, y: 20 }),
            ]),
          }),
        ]),
        xAxis: Object.freeze({ min: 0, max: 5 }),
        yAxis: Object.freeze({ min: 0, max: 30 }),
        provenance: Object.freeze([
          Object.freeze({
            id: 'c1',
            label: 'Cite 1',
            url: 'https://example.com',
          }),
        ]),
      });

      expect(() => {
        render(<SafePlotRenderer payload={frozenPayload} />);
      }).not.toThrow();

      expect(screen.getByRole('region', { name: 'Frozen Title' })).toBeInTheDocument();
      expect(Object.isFrozen(frozenPayload)).toBe(true);
      expect(Object.isFrozen(frozenPayload.series)).toBe(true);
      expect(Object.isFrozen(frozenPayload.series![0].points)).toBe(true);
    });
  });

  describe('Deterministic Fallback from None / Malformed inputs', () => {
    it('renders fixed sanitized error when payload is null', () => {
      render(<SafePlotRenderer payload={null} />);
      const alert = screen.getByRole('alert');
      expect(alert).toBeInTheDocument();
      expect(alert).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
      expect(alert).toHaveAttribute('data-testid', 'safe-plot-error');
    });

    it('renders fixed sanitized error when payload is undefined', () => {
      render(<SafePlotRenderer payload={undefined} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('renders fixed sanitized error when payload is an empty object', () => {
      render(<SafePlotRenderer payload={{} as unknown as SafePlotPayload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('renders fixed sanitized error when plot type is unsupported', () => {
      const badTypePayload = {
        type: 'pie_chart_3d',
        series: [{ points: [{ x: 1, y: 2 }] }],
      };
      render(<SafePlotRenderer payload={badTypePayload as unknown as SafePlotPayload} />);
      expect(screen.getByRole('alert')).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
    });

    it('does not leak internal exception details or untrusted strings in error presentation', () => {
      const injectionAttempt = {
        type: 'line',
        title: 'PAYLOAD_SECRET_LEAK_TOKEN',
        series: 'not-an-array',
      };

      render(<SafePlotRenderer payload={injectionAttempt as unknown as SafePlotPayload} />);
      const alert = screen.getByRole('alert');
      expect(alert).toHaveTextContent(FIXED_SANITIZED_ERROR_MESSAGE);
      expect(alert).not.toHaveTextContent('PAYLOAD_SECRET_LEAK_TOKEN');
      expect(alert).not.toHaveTextContent('not-an-array');
    });
  });

  describe('Helper Functions and Edge Cases', () => {
    it('containsActiveContent correctly detects injection patterns', () => {
      expect(containsActiveContent('<script>')).toBe(true);
      expect(containsActiveContent('javascript:void(0)')).toBe(true);
      expect(containsActiveContent('onload=hack()')).toBe(true);
      expect(containsActiveContent('onerror = alert(1)')).toBe(true);
      expect(containsActiveContent('<iframe src="x">')).toBe(true);
      expect(containsActiveContent('Plain standard text label')).toBe(false);
      expect(containsActiveContent('x < y and a > b')).toBe(false);
    });

    it('validatePlotPayload returns structured validation outcome', () => {
      const valid = validatePlotPayload({
        type: 'scatter',
        series: [{ points: [{ x: 1, y: 2 }] }],
      });
      expect(valid.isValid).toBe(true);

      const invalid = validatePlotPayload(null);
      expect(invalid.isValid).toBe(false);
      if (!invalid.isValid) {
        expect(invalid.error).toBeDefined();
      }
    });
  });
});
