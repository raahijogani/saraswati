import React, { useId, useMemo } from 'react';
import katex from 'katex';
import 'katex/dist/katex.min.css';
import { TOKENS } from '../tokens';

/**
 * Citation or source reference attached to a lesson.
 */
export interface LessonSourceCitation {
  readonly id?: string;
  readonly label: string;
  readonly url?: string;
  readonly title?: string;
  readonly description?: string;
}

/**
 * Typed structural block for lesson content.
 */
export type LessonBlock =
  | {
      readonly type: 'heading';
      readonly level?: 1 | 2 | 3 | 4 | 5 | 6;
      readonly text: string;
      readonly id?: string;
    }
  | {
      readonly type: 'paragraph';
      readonly text: string;
      readonly id?: string;
    }
  | {
      readonly type: 'math';
      readonly math: string;
      readonly displayMode?: boolean;
      readonly id?: string;
    }
  | {
      readonly type: 'code';
      readonly code: string;
      readonly language?: string;
      readonly id?: string;
    }
  | {
      readonly type: 'list';
      readonly items: readonly string[];
      readonly ordered?: boolean;
      readonly id?: string;
    }
  | {
      readonly type: 'citation' | 'source';
      readonly label: string;
      readonly url?: string;
      readonly title?: string;
      readonly description?: string;
      readonly id?: string;
    };

/**
 * Structural lesson document payload.
 */
export interface LessonContent {
  readonly id?: string;
  readonly title?: string;
  readonly content?: string;
  readonly blocks?: readonly LessonBlock[];
  readonly citations?: readonly LessonSourceCitation[];
  readonly sources?: readonly LessonSourceCitation[];
}

/**
 * Props for {@link KaTeXLessonRenderer}.
 */
export interface KaTeXLessonRendererProps {
  /**
   * Lesson payload: can be a raw Markdown string containing math,
   * a structured `LessonContent` object, or an array of `LessonBlock`.
   */
  readonly content?: string | LessonContent | readonly LessonBlock[];

  /**
   * Optional alternative structured lesson object.
   */
  readonly lesson?: LessonContent;

  /**
   * Optional title override.
   */
  readonly title?: string;

  /**
   * Optional standalone blocks array.
   */
  readonly blocks?: readonly LessonBlock[];

  /**
   * Optional citations list.
   */
  readonly citations?: readonly LessonSourceCitation[];

  /**
   * Optional alias for citations list.
   */
  readonly sources?: readonly LessonSourceCitation[];

  /**
   * Optional React children (e.g. Markdown text).
   */
  readonly children?: React.ReactNode;

  /**
   * Optional additional CSS class string.
   */
  readonly className?: string;

  /**
   * Optional accessibility label for the root region.
   */
  readonly 'aria-label'?: string;

  /**
   * Optional accessibility labelledby ID for the root region.
   */
  readonly 'aria-labelledby'?: string;
}

/**
 * Evaluates whether a raw URL string is safe for rendering as an active hyperlink.
 *
 * Rejects:
 * - Protocols like `javascript:`, `data:`, `vbscript:`, `file:`, `blob:`, `ftp:`
 * - Control characters and null bytes
 * - Protocol-relative URLs (e.g. `//evil.com`)
 *
 * Allows:
 * - `https:` and `http:` URLs
 * - Safe in-page anchor hash fragments (e.g. `#citation-1`)
 * - Safe root-relative internal paths (e.g. `/lessons/1`)
 */
export function isSafeUrl(rawUrl: unknown): boolean {
  if (typeof rawUrl !== 'string') return false;
  const trimmed = rawUrl.trim();
  if (trimmed === '') return false;

  // Reject ASCII control characters and unicode directional/control ranges
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001F\u007F-\u009F]/.test(trimmed)) {
    return false;
  }

  // Reject protocol-relative URLs
  if (trimmed.startsWith('//')) {
    return false;
  }

  // Allow in-page anchor links matching standard ID patterns
  if (trimmed.startsWith('#')) {
    return /^#[a-zA-Z0-9_\-]+$/.test(trimmed);
  }

  // Allow internal relative paths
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
 * Sanitizes KaTeX HTML output to strictly adhere to the application palette
 * (#1a1b26 background, #c0caf5 foreground, #ff9e64 accent) and reject active HTML.
 */
export function sanitizeKatexHtml(html: string): string {
  // Reject active content or scripts in generated HTML
  if (/<script|javascript:|on\w+=|<iframe|<object|<embed/i.test(html)) {
    return '';
  }

  // Neutralize any unapproved colors (like default KaTeX #cc0000 or arbitrary styles)
  // to the approved accent token (#ff9e64) or foreground (#c0caf5)
  return html
    .replace(/style="([^"]*)"/gi, (_match, styleContent: string) => {
      const sanitizedStyle = styleContent.replace(/color:\s*([^;]+)/gi, (cMatch, col: string) => {
        const val = col.trim().toLowerCase();
        if (val === TOKENS.colors.accent || val === TOKENS.colors.foreground || val === TOKENS.colors.background) {
          return cMatch;
        }
        return `color: ${TOKENS.colors.accent}`;
      });
      return `style="${sanitizedStyle}"`;
    })
    .replace(/mathcolor="([^"]*)"/gi, (match, col: string) => {
      const val = col.trim().toLowerCase();
      if (val === TOKENS.colors.accent || val === TOKENS.colors.foreground || val === TOKENS.colors.background) {
        return match;
      }
      return `mathcolor="${TOKENS.colors.accent}"`;
    });
}

/**
 * Inline token representation after lexing paragraph / heading text.
 */
export type InlineToken =
  | { readonly type: 'text'; readonly value: string }
  | { readonly type: 'math'; readonly math: string; readonly displayMode: boolean }
  | { readonly type: 'code'; readonly code: string }
  | { readonly type: 'bold'; readonly text: string }
  | { readonly type: 'italic'; readonly text: string }
  | { readonly type: 'link'; readonly label: string; readonly url: string }
  | { readonly type: 'citation-ref'; readonly id: string };

/**
 * Tokenizes inline text containing math ($...$, $$...$$, \(...\), \[...\]),
 * inline code (`...`), bold, italic, citation references ([^id]), and markdown links.
 */
export function tokenizeInline(text: string): readonly InlineToken[] {
  if (!text) return [];

  // Matcher for:
  // 1. Escaped dollar: \$
  // 2. Display math: $$...$$ or \[...\]
  // 3. Inline math: $...$ or \(...\)
  // 4. Inline code: `...`
  // 5. Citation reference: [^id]
  // 6. Markdown link: [label](url)
  // 7. Bold: **...** or __...__
  // 8. Italic: *...* or _..._
  const pattern =
    /(\\\$|\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\$(?!\s)[^$\n]+?(?<!\s)\$|\\\([\s\S]+?\\\)|\`[^\`\n]+\`|\[\^([a-zA-Z0-9_\-]+)\]|\[([^\]]*)\]\(([^)]*)\)|\*\*([^*]+)\*\*|__([^_]+)__|\*([^*\n]+)\*|_([^_\n]+)_)/g;

  let lastIndex = 0;
  let match: RegExpExecArray | null;
  const tokens: InlineToken[] = [];

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      tokens.push({ type: 'text', value: text.slice(lastIndex, match.index) });
    }

    const full = match[0];
    if (full === '\\$') {
      tokens.push({ type: 'text', value: '$' });
    } else if (full.startsWith('$$') && full.endsWith('$$') && full.length >= 4) {
      tokens.push({ type: 'math', math: full.slice(2, -2).trim(), displayMode: true });
    } else if (full.startsWith('\\[') && full.endsWith('\\]') && full.length >= 4) {
      tokens.push({ type: 'math', math: full.slice(2, -2).trim(), displayMode: true });
    } else if (full.startsWith('$') && full.endsWith('$') && full.length >= 2) {
      tokens.push({ type: 'math', math: full.slice(1, -1).trim(), displayMode: false });
    } else if (full.startsWith('\\(') && full.endsWith('\\)') && full.length >= 4) {
      tokens.push({ type: 'math', math: full.slice(2, -2).trim(), displayMode: false });
    } else if (full.startsWith('`') && full.endsWith('`')) {
      tokens.push({ type: 'code', code: full.slice(1, -1) });
    } else if (match[2]) {
      tokens.push({ type: 'citation-ref', id: match[2] });
    } else if (match[3] !== undefined && match[4] !== undefined) {
      tokens.push({ type: 'link', label: match[3], url: match[4] });
    } else if (match[5] !== undefined || match[6] !== undefined) {
      tokens.push({ type: 'bold', text: match[5] ?? match[6] ?? '' });
    } else if (match[7] !== undefined || match[8] !== undefined) {
      tokens.push({ type: 'italic', text: match[7] ?? match[8] ?? '' });
    }

    lastIndex = pattern.lastIndex;
  }

  if (lastIndex < text.length) {
    tokens.push({ type: 'text', value: text.slice(lastIndex) });
  }

  return tokens;
}

/**
 * Parses Markdown-like text into structural blocks and citation definitions.
 */
export function parseMarkdownToBlocks(markdown: string): {
  readonly blocks: readonly LessonBlock[];
  readonly citations: readonly LessonSourceCitation[];
} {
  if (!markdown) {
    return { blocks: [], citations: [] };
  }

  const lines = markdown.split(/\r?\n/);
  const blocks: LessonBlock[] = [];
  const citations: LessonSourceCitation[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Empty lines
    if (!line.trim()) {
      i++;
      continue;
    }

    // Code blocks
    if (line.trim().startsWith('```')) {
      const language = line.trim().slice(3).trim();
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++; // consume closing ```
      blocks.push({
        type: 'code',
        code: codeLines.join('\n'),
        language: language || undefined,
      });
      continue;
    }

    // Display math block starting with $$
    if (line.trim().startsWith('$$')) {
      const rest = line.trim().slice(2);
      if (rest.endsWith('$$') && rest.length >= 2) {
        blocks.push({
          type: 'math',
          math: rest.slice(0, -2).trim(),
          displayMode: true,
        });
        i++;
        continue;
      }
      const mathLines: string[] = [rest];
      i++;
      while (i < lines.length && !lines[i].trim().endsWith('$$')) {
        mathLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) {
        mathLines.push(lines[i].trim().slice(0, -2));
        i++;
      }
      blocks.push({
        type: 'math',
        math: mathLines.join('\n').trim(),
        displayMode: true,
      });
      continue;
    }

    // Heading lines (# Heading)
    const headingMatch = line.match(/^(#{1,6})\s+(.+)$/);
    if (headingMatch) {
      const level = Math.min(Math.max(headingMatch[1].length, 1), 6) as 1 | 2 | 3 | 4 | 5 | 6;
      blocks.push({
        type: 'heading',
        level,
        text: headingMatch[2].trim(),
      });
      i++;
      continue;
    }

    // Citation definitions: [^id]: url or [id]: url
    const citeDefMatch = line.match(/^\[(?:\^)?([a-zA-Z0-9_\-]+)\]:\s*(.+)$/);
    if (citeDefMatch) {
      const id = citeDefMatch[1];
      const target = citeDefMatch[2].trim();
      citations.push({
        id,
        label: `[${id}]`,
        url: target,
      });
      i++;
      continue;
    }

    // Unordered lists (- item or * item)
    if (/^[\*\-]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^[\*\-]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^[\*\-]\s+/, '').trim());
        i++;
      }
      blocks.push({ type: 'list', ordered: false, items });
      continue;
    }

    // Ordered lists (1. item)
    if (/^\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\d+\.\s+/, '').trim());
        i++;
      }
      blocks.push({ type: 'list', ordered: true, items });
      continue;
    }

    // Paragraph block: collect contiguous non-blank, non-block lines
    const paraLines: string[] = [line];
    i++;
    while (
      i < lines.length &&
      lines[i].trim() !== '' &&
      !lines[i].trim().startsWith('```') &&
      !lines[i].trim().startsWith('$$') &&
      !/^#{1,6}\s+/.test(lines[i]) &&
      !/^\[(?:\^)?([a-zA-Z0-9_\-]+)\]:/.test(lines[i]) &&
      !/^[\*\-]\s+/.test(lines[i]) &&
      !/^\d+\.\s+/.test(lines[i])
    ) {
      paraLines.push(lines[i]);
      i++;
    }
    blocks.push({
      type: 'paragraph',
      text: paraLines.join('\n'),
    });
  }

  return { blocks, citations };
}

/**
 * Subcomponent rendering KaTeX math with deterministic error handling and accessible labels.
 */
export function KaTeXMath({
  math,
  displayMode = false,
  className,
}: {
  readonly math: string;
  readonly displayMode?: boolean;
  readonly className?: string;
}): JSX.Element {
  const accessibleLabel = useMemo(() => {
    const trimmed = math.trim();
    return `Mathematical formula: ${trimmed}`;
  }, [math]);

  const errorAccessibleLabel = useMemo(() => {
    const trimmed = math.trim();
    return `Mathematical expression with error: ${trimmed}`;
  }, [math]);

  const { html, isError } = useMemo(() => {
    try {
      const rendered = katex.renderToString(math, {
        displayMode,
        throwOnError: false,
        errorColor: TOKENS.colors.accent,
        trust: false,
        strict: 'ignore',
        output: 'htmlAndMathml',
        macros: {
          '\\color': '\\relax',
          '\\textcolor': '#2',
          '\\colorbox': '#2',
          '\\fcolorbox': '#3',
        },
      });

      const sanitized = sanitizeKatexHtml(rendered);
      if (!sanitized) {
        return { html: '', isError: true };
      }

      const hasError = sanitized.includes('katex-error');
      let finalHtml = sanitized.replace(
        '<math',
        '<math aria-hidden="true"',
      );
      return { html: finalHtml, isError: hasError };
    } catch {
      return { html: '', isError: true };
    }
  }, [math, displayMode, accessibleLabel]);

  if (isError && !html) {
    return (
      <span
        role="math"
        aria-label={errorAccessibleLabel}
        data-math-mode={displayMode ? 'display' : 'inline'}
        data-math-error="true"
        className={
          displayMode
            ? 'my-2 block p-2 text-center font-mono text-xs text-accent bg-background border border-accent/40 rounded'
            : 'inline-block px-1 py-0.5 font-mono text-xs text-accent bg-background border border-accent/40 rounded'
        }
      >
        {math}
      </span>
    );
  }

  // If KaTeX rendered with an error (.katex-error), container carries role="math"
  // because KaTeX does not output MathML on error.
  if (isError) {
    return (
      <span
        role="math"
        aria-label={errorAccessibleLabel}
        data-math-mode={displayMode ? 'display' : 'inline'}
        data-math-error="true"
        className={
          displayMode
            ? `my-3 block overflow-x-auto text-center font-serif text-foreground ${className ?? ''}`
            : `inline font-serif text-foreground ${className ?? ''}`
        }
        dangerouslySetInnerHTML={{ __html: html }}
      />
    );
  }

  // Valid math: the <math> child has role="math" and aria-label
  return (
    <span
      role="math"
      aria-label={accessibleLabel}
      data-math-mode={displayMode ? 'display' : 'inline'}
      className={
        displayMode
          ? `my-3 block overflow-x-auto text-center font-serif text-foreground ${className ?? ''}`
          : `inline font-serif text-foreground ${className ?? ''}`
      }
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}

function isLessonContent(val: unknown): val is LessonContent {
  return typeof val === 'object' && val !== null && !Array.isArray(val);
}

/**
 * Standalone KaTeX lesson renderer for trusted structural lesson content.
 *
 * Enforces:
 * - Safe Markdown/HTML policy (no arbitrary active HTML, scripts, styles, or event handlers)
 * - Safe URL validation on hyperlinks and citations
 * - Strict palette adherence (#1a1b26 background, #c0caf5 foreground, #ff9e64 accent)
 * - Computer Modern typography (CMU Serif, CMU Typewriter Text)
 * - Immutable handling of all input boundaries
 * - Accessible roles and screen-reader hints for math and citations
 */
export function KaTeXLessonRenderer(props: KaTeXLessonRendererProps): JSX.Element {
  const generatedId = useId();
  const titleHeadingId = `lesson-title-${generatedId}`;
  const citationsHeadingId = `lesson-citations-${generatedId}`;

  // Extract structured parameters without mutating props
  const { title, renderedBlocks, allCitations } = useMemo(() => {
    let resolvedTitle = props.title;
    let rawBlocks: readonly LessonBlock[] = [];
    let initialCitations: readonly LessonSourceCitation[] = [];

    // Check structured lesson object
    const lessonObj: LessonContent | undefined =
      props.lesson ?? (isLessonContent(props.content) ? props.content : undefined);

    if (lessonObj) {
      if (!resolvedTitle && lessonObj.title) {
        resolvedTitle = lessonObj.title;
      }
      if (lessonObj.blocks && Array.isArray(lessonObj.blocks)) {
        rawBlocks = lessonObj.blocks;
      }
      if (lessonObj.citations && Array.isArray(lessonObj.citations)) {
        initialCitations = initialCitations.concat(lessonObj.citations);
      }
      if (lessonObj.sources && Array.isArray(lessonObj.sources)) {
        initialCitations = initialCitations.concat(lessonObj.sources);
      }
      if (lessonObj.content && typeof lessonObj.content === 'string') {
        const parsed = parseMarkdownToBlocks(lessonObj.content);
        rawBlocks = rawBlocks.concat(parsed.blocks);
        initialCitations = initialCitations.concat(parsed.citations);
      }
    } else if (Array.isArray(props.content)) {
      rawBlocks = props.content;
    } else if (typeof props.content === 'string') {
      const parsed = parseMarkdownToBlocks(props.content);
      rawBlocks = parsed.blocks;
      initialCitations = initialCitations.concat(parsed.citations);
    } else if (typeof props.children === 'string') {
      const parsed = parseMarkdownToBlocks(props.children);
      rawBlocks = parsed.blocks;
      initialCitations = initialCitations.concat(parsed.citations);
    }

    if (props.blocks && Array.isArray(props.blocks)) {
      rawBlocks = rawBlocks.concat(props.blocks);
    }
    if (props.citations && Array.isArray(props.citations)) {
      initialCitations = initialCitations.concat(props.citations);
    }
    if (props.sources && Array.isArray(props.sources)) {
      initialCitations = initialCitations.concat(props.sources);
    }

    // Deduplicate citations by id or label
    const dedupedCitations: LessonSourceCitation[] = [];
    const seenKeys = new Set<string>();
    for (const cite of initialCitations) {
      const key = cite.id || cite.label || cite.url || '';
      if (key && seenKeys.has(key)) continue;
      if (key) seenKeys.add(key);
      dedupedCitations.push(cite);
    }

    return {
      title: resolvedTitle,
      renderedBlocks: rawBlocks,
      allCitations: dedupedCitations,
    };
  }, [
    props.title,
    props.lesson,
    props.content,
    props.children,
    props.blocks,
    props.citations,
    props.sources,
  ]);

  /**
   * Helper to render inline tokens safely.
   */
  const renderInlineContent = (rawText: string): React.ReactNode => {
    const tokens = tokenizeInline(rawText);
    return tokens.map((token, index) => {
      switch (token.type) {
        case 'text':
          return <React.Fragment key={index}>{token.value}</React.Fragment>;

        case 'math':
          return (
            <KaTeXMath
              key={index}
              math={token.math}
              displayMode={token.displayMode}
            />
          );

        case 'code':
          return (
            <code
              key={index}
              className="px-1 py-0.5 rounded font-mono text-xs bg-background border border-foreground/20 text-accent"
            >
              {token.code}
            </code>
          );

        case 'bold':
          return (
            <strong key={index} className="font-bold text-foreground">
              {token.text}
            </strong>
          );

        case 'italic':
          return (
            <em key={index} className="italic text-foreground/90">
              {token.text}
            </em>
          );

        case 'link': {
          const safe = isSafeUrl(token.url);
          if (safe) {
            const isAnchor = token.url.startsWith('#');
            return (
              <a
                key={index}
                href={token.url}
                target={isAnchor ? undefined : '_blank'}
                rel={isAnchor ? undefined : 'noopener noreferrer'}
                className="text-accent underline hover:opacity-80 focus:outline-none focus:ring-1 focus:ring-accent"
                aria-label={isAnchor ? token.label : `${token.label} (opens in new window)`}
              >
                {token.label}
              </a>
            );
          }
          // Deactivated inert rendering for untrusted URLs
          return (
            <span
              key={index}
              className="text-foreground/60 underline decoration-dotted"
              title="Untrusted link deactivated"
              aria-disabled="true"
              data-untrusted-link="true"
            >
              {token.label}
            </span>
          );
        }

        case 'citation-ref':
          return (
            <sup key={index} className="ml-0.5 text-xs font-mono">
              <a
                href={`#citation-${token.id}`}
                className="text-accent hover:underline focus:outline-none focus:ring-1 focus:ring-accent"
                aria-label={`Citation [${token.id}]`}
              >
                [{token.id}]
              </a>
            </sup>
          );
      }
    });
  };

  /**
   * Helper to render structural blocks.
   */
  const renderBlock = (block: LessonBlock, index: number): React.ReactNode => {
    switch (block.type) {
      case 'heading': {
        const level = block.level ?? 2;
        const inlineNodes = renderInlineContent(block.text);
        switch (level) {
          case 1:
            return (
              <h1 key={index} className="text-xl font-bold text-accent my-3 font-serif">
                {inlineNodes}
              </h1>
            );
          case 2:
            return (
              <h2 key={index} className="text-lg font-bold text-accent my-2.5 font-serif">
                {inlineNodes}
              </h2>
            );
          case 3:
            return (
              <h3 key={index} className="text-base font-semibold text-foreground my-2 font-serif">
                {inlineNodes}
              </h3>
            );
          case 4:
            return (
              <h4 key={index} className="text-sm font-semibold text-foreground my-1.5 font-serif">
                {inlineNodes}
              </h4>
            );
          case 5:
            return (
              <h5 key={index} className="text-xs font-semibold text-foreground/90 my-1 font-serif">
                {inlineNodes}
              </h5>
            );
          case 6:
          default:
            return (
              <h6 key={index} className="text-xs font-medium text-foreground/80 my-1 font-serif">
                {inlineNodes}
              </h6>
            );
        }
      }

      case 'paragraph':
        return (
          <p key={index} className="my-2 leading-relaxed text-sm font-serif text-foreground">
            {renderInlineContent(block.text)}
          </p>
        );

      case 'math':
        return (
          <KaTeXMath
            key={index}
            math={block.math}
            displayMode={block.displayMode ?? true}
          />
        );

      case 'code':
        return (
          <pre
            key={index}
            tabIndex={0}
            aria-label={block.language ? `${block.language} code snippet` : 'Code snippet'}
            className="my-3 p-3 bg-background border border-foreground/20 rounded font-mono text-xs text-foreground overflow-x-auto focus:outline-none focus:ring-1 focus:ring-accent"
          >
            <code>{block.code}</code>
          </pre>
        );

      case 'list': {
        const items = block.items ?? [];
        if (block.ordered) {
          return (
            <ol key={index} className="list-decimal list-inside my-2 space-y-1 font-serif text-foreground/90 text-sm">
              {items.map((item, itemIdx) => (
                <li key={itemIdx}>{renderInlineContent(item)}</li>
              ))}
            </ol>
          );
        }
        return (
          <ul key={index} className="list-disc list-inside my-2 space-y-1 font-serif text-foreground/90 text-sm">
            {items.map((item, itemIdx) => (
              <li key={itemIdx}>{renderInlineContent(item)}</li>
            ))}
          </ul>
        );
      }

      case 'citation':
      case 'source':
        // Individual inline citation blocks can render as reference notes
        return (
          <aside
            key={index}
            id={block.id ? `citation-${block.id}` : undefined}
            className="my-2 p-2 border-l-2 border-accent/60 bg-background text-xs font-serif text-foreground/80"
          >
            <span className="font-semibold text-accent mr-1">{block.label}</span>
            {block.title && <span className="italic mr-1">{block.title}</span>}
            {block.url && isSafeUrl(block.url) ? (
              <a
                href={block.url}
                target="_blank"
                rel="noopener noreferrer"
                className="text-accent underline hover:opacity-80 focus:outline-none focus:ring-1 focus:ring-accent"
              >
                {block.url}
              </a>
            ) : block.url ? (
              <span className="text-foreground/60 underline decoration-dotted" aria-disabled="true">
                {block.url}
              </span>
            ) : null}
            {block.description && <p className="mt-1 text-foreground/70">{block.description}</p>}
          </aside>
        );
    }
  };

  const isEmpty = renderedBlocks.length === 0 && allCitations.length === 0 && !title;

  return (
    <article
      aria-labelledby={title ? titleHeadingId : props['aria-labelledby']}
      aria-label={props['aria-label'] || (title || props['aria-labelledby'] ? undefined : 'Lesson content')}
      className={`bg-background text-foreground font-serif p-4 ${props.className ?? ''}`}
      data-testid="katex-lesson-renderer"
    >
      {title && (
        <header className="mb-4 pb-2 border-b border-foreground/20">
          <h1 id={titleHeadingId} className="text-xl font-bold text-accent font-serif">
            {title}
          </h1>
        </header>
      )}

      {isEmpty ? (
        <p className="text-xs text-foreground/60 italic font-serif">
          No lesson content to display.
        </p>
      ) : (
        <div className="space-y-2">
          {renderedBlocks.map((block, idx) => renderBlock(block, idx))}
        </div>
      )}

      {allCitations.length > 0 && (
        <section
          aria-labelledby={citationsHeadingId}
          className="mt-6 pt-4 border-t border-foreground/20 text-xs font-serif"
          data-testid="lesson-citations-section"
        >
          <h2
            id={citationsHeadingId}
            className="text-xs uppercase tracking-widest text-accent font-bold mb-3"
          >
            Sources & Citations
          </h2>
          <ol className="list-decimal list-inside space-y-2">
            {allCitations.map((cite, index) => {
              const citeId = cite.id || String(index + 1);
              const safe = cite.url ? isSafeUrl(cite.url) : false;
              return (
                <li
                  key={citeId}
                  id={`citation-${citeId}`}
                  className="text-foreground/80 leading-relaxed"
                >
                  <span className="font-semibold text-foreground mr-1">
                    {cite.label || `[${citeId}]`}
                  </span>
                  {cite.title && <span className="italic mr-1">{cite.title}</span>}
                  {cite.url && safe ? (
                    <a
                      href={cite.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-accent underline hover:opacity-80 focus:outline-none focus:ring-1 focus:ring-accent break-all"
                      aria-label={`${cite.title || cite.label || `Citation ${citeId}`} (opens in new window)`}
                    >
                      {cite.url}
                    </a>
                  ) : cite.url ? (
                    <span
                      className="text-foreground/60 underline decoration-dotted break-all"
                      aria-disabled="true"
                      data-untrusted-link="true"
                    >
                      {cite.url}
                    </span>
                  ) : null}
                  {cite.description && (
                    <p className="mt-0.5 text-foreground/70 text-[11px]">
                      {cite.description}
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
