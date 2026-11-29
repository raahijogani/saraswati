import { useEffect, useMemo, useState } from 'react';
import {
  SafePlotRenderer,
  isSafeUrl,
  validatePlotPayload,
  type SafePlotPayload,
} from './SafePlotRenderer';

const MAX_REFERENCES = 24;
const MAX_TEXT = 128_000;

export type ArtifactReferenceKind = 'document' | 'plot' | 'diagram' | 'widget' | 'video';

export interface ArtifactReference {
  readonly id: string;
  readonly kind: ArtifactReferenceKind;
  readonly title: string;
  readonly generation: symbol;
  readonly documentMediaType?: 'text/plain' | 'text/markdown' | 'application/pdf';
  readonly content?: Uint8Array;
  readonly plot?: SafePlotPayload;
  readonly url?: string;
}

export interface ArtifactReferencePanelProps {
  readonly generation: symbol;
  readonly references: readonly ArtifactReference[];
  readonly onClose?: () => void;
}

function safeReference(reference: ArtifactReference, generation: symbol): boolean {
  if (reference.generation !== generation || reference.id.length < 1 || reference.id.length > 128) return false;
  if (reference.title.length < 1 || reference.title.length > 256) return false;
  if (reference.url !== undefined && !isSafeUrl(reference.url)) return false;
  if (reference.kind === 'plot' || reference.kind === 'diagram') {
    if (reference.plot === undefined) return true;
    const validated = validatePlotPayload(reference.plot);
    if (!validated.isValid) return false;
    if ((reference.kind === 'diagram') !== (validated.payload.type === 'diagram')) return false;
  }
  if (reference.kind === 'document') {
    if (reference.documentMediaType === undefined) return false;
    if (reference.content !== undefined && reference.content.byteLength > 1_048_576) return false;
  }
  return true;
}

function documentText(reference: ArtifactReference): string | null {
  if (reference.content === undefined || reference.documentMediaType === 'application/pdf') return null;
  try {
    const text = new TextDecoder('utf-8', { fatal: true }).decode(reference.content);
    return text.length <= MAX_TEXT ? text : null;
  } catch {
    return null;
  }
}

export function ArtifactReferencePanel({ generation, references, onClose }: ArtifactReferencePanelProps): JSX.Element {
  const safeReferences = useMemo(
    () => references.slice(0, MAX_REFERENCES).filter((reference) => safeReference(reference, generation)),
    [generation, references],
  );
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [split, setSplit] = useState(false);
  useEffect(() => {
    setSelectedId(null);
  }, [generation]);
  const selected = safeReferences.find((reference) => reference.id === selectedId) ?? null;
  const text = selected?.kind === 'document' ? documentText(selected) : null;

  return (
    <section aria-label="Artifact and reference pane" className="border border-foreground/20 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xs uppercase tracking-widest text-accent font-bold">References</h2>
        <div className="flex gap-2">
          <button type="button" onClick={() => setSplit((value) => !value)} aria-pressed={split} className="rounded border border-foreground/20 px-2 py-1 text-xs focus:outline-none focus:ring-1 focus:ring-accent">
            {split ? 'Close split reference' : 'Open split reference'}
          </button>
          {onClose && <button type="button" onClick={onClose} className="rounded border border-foreground/20 px-2 py-1 text-xs focus:outline-none focus:ring-1 focus:ring-accent">Return to lesson</button>}
        </div>
      </div>
      {safeReferences.length === 0 ? (
        <p role="status" className="mt-3 text-xs text-foreground/60">No safe references are available for this lesson.</p>
      ) : (
        <div className={split ? 'mt-3 grid gap-3 md:grid-cols-2' : 'mt-3'}>
          <div role="list" aria-label="Available references" className="space-y-1">
            {safeReferences.map((reference) => (
              <button
                key={reference.id}
                type="button"
                aria-pressed={reference.id === selectedId}
                onClick={() => setSelectedId(reference.id)}
                className="block w-full rounded border border-foreground/20 px-2 py-1 text-left text-xs focus:outline-none focus:ring-1 focus:ring-accent"
              >
                {reference.title} <span className="text-foreground/50">({reference.kind})</span>
              </button>
            ))}
          </div>
          <div aria-live="polite" className="min-h-20 border border-dashed border-foreground/20 p-3 text-xs">
            {selected === null ? 'Select a reference to open it.' : selected.kind === 'document' && text !== null ? (
              <pre className="max-h-80 overflow-auto whitespace-pre-wrap">{text}</pre>
            ) : (selected.kind === 'plot' || selected.kind === 'diagram') && selected.plot !== undefined ? (
              <SafePlotRenderer payload={selected.plot} />
            ) : (
              <p role="status">This reference is unavailable or requires a supported typed payload.</p>
            )}
            {selected?.url && <p className="mt-2 text-foreground/60">External navigation is unavailable in the safe reference pane.</p>}
          </div>
        </div>
      )}
    </section>
  );
}
