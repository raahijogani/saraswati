import { useState, useRef, useCallback, useMemo } from "react";
import { useFocusRegistry, HintOverlay } from "./keyboard";
import { CommandPalette, createScaffoldActions, useCommandShortcut } from "./commands";

export default function App(): JSX.Element {
  const [isPaletteOpen, setIsPaletteOpen] = useState(false);
  const triggerButtonRef = useRef<HTMLButtonElement | null>(null);
  const priorElementRef = useRef<HTMLElement | null>(null);

  const { hints, typedQuery, announcement, isHintMode } = useFocusRegistry({
    enabled: !isPaletteOpen,
  });

  const openPalette = useCallback(() => {
    priorElementRef.current = (
      document.activeElement && document.activeElement !== document.body
        ? document.activeElement
        : null
    ) as HTMLElement | null;
    setIsPaletteOpen(true);
  }, []);

  const closePalette = useCallback(() => {
    setIsPaletteOpen(false);
  }, []);

  const handleOpenChange = useCallback(
    (open: boolean) => {
      if (open) {
        openPalette();
      } else {
        closePalette();
      }
    },
    [openPalette, closePalette],
  );

  const togglePalette = useCallback(() => {
    if (isPaletteOpen) {
      closePalette();
    } else {
      openPalette();
    }
  }, [isPaletteOpen, openPalette, closePalette]);

  useCommandShortcut(togglePalette, true);

  const actions = useMemo(() => {
    return createScaffoldActions({ triggerRef: triggerButtonRef });
  }, []);

  return (
    <div className="relative flex h-screen w-screen flex-col bg-background text-foreground font-serif selection:bg-accent/30 selection:text-foreground">
      {/* Screen-reader live announcement region and hint badges */}
      <HintOverlay
        hints={hints}
        typedQuery={typedQuery}
        announcement={announcement}
        isHintMode={isHintMode}
      />

      {/* Accessible controlled Command Palette */}
      <CommandPalette
        open={isPaletteOpen}
        onOpenChange={handleOpenChange}
        actions={actions}
        triggerRef={triggerButtonRef}
        priorElementRef={priorElementRef}
      />

      {/* Top Application Header */}
      <header className="flex h-10 items-center justify-between border-b border-foreground/20 px-4 text-xs tracking-wider">
        <div className="flex items-center gap-4">
          <span className="font-bold text-accent">SARASWATI</span>
          <button
            ref={triggerButtonRef}
            type="button"
            onClick={() => handleOpenChange(!isPaletteOpen)}
            className="flex items-center gap-1.5 rounded border border-foreground/20 bg-background px-2 py-0.5 text-[11px] text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent font-serif"
            aria-label="Commands"
          >
            <span>Commands</span>
            <kbd className="text-[10px] text-foreground/40 font-serif">Ctrl+K</kbd>
          </button>
        </div>
        <span className="text-foreground/60">Startup: No lesson plan selected</span>
      </header>

      {/* Main Workspace: Split between Left (Lesson Plans) and Center (Knowledge Graph) */}
      <main className="flex flex-1 min-h-0 overflow-hidden">
        {/* Left: Lesson Plans Panel Placeholder */}
        <section
          aria-labelledby="lesson-plans-heading"
          data-focus-panel="lesson-plans"
          data-focus-panel-order="1"
          tabIndex={0}
          className="w-72 shrink-0 border-r border-foreground/20 p-4 flex flex-col justify-between focus:outline-none focus:ring-1 focus:ring-accent"
        >
          <div>
            <h2
              id="lesson-plans-heading"
              className="text-xs uppercase tracking-widest text-accent font-bold mb-3"
            >
              Lesson Plans
            </h2>
            <div
              tabIndex={0}
              data-focus-target="lesson-plans-placeholder"
              data-focus-target-order="1"
              className="border border-dashed border-foreground/20 p-3 rounded text-xs text-foreground/60 focus:outline-none focus:ring-1 focus:ring-accent"
            >
              No lesson plans yet. Request a topic below to begin.
            </div>
          </div>
          <div className="text-[11px] text-foreground/40 font-mono">
            Empty placeholder
          </div>
        </section>

        {/* Center: Knowledge Graph Overview Placeholder */}
        <section
          aria-labelledby="knowledge-graph-heading"
          data-focus-panel="knowledge-graph"
          data-focus-panel-order="2"
          tabIndex={0}
          className="flex-1 p-4 flex flex-col items-center justify-center border-foreground/20 focus:outline-none focus:ring-1 focus:ring-accent"
        >
          <div className="max-w-md text-center">
            <h2
              id="knowledge-graph-heading"
              className="text-xs uppercase tracking-widest text-accent font-bold mb-2"
            >
              Knowledge Graph
            </h2>
            <p className="text-xs text-foreground/70 mb-4">
              Knowledge graph overview is empty. Select or create a lesson plan
              to visualize concepts and learner mastery.
            </p>
            <div
              tabIndex={0}
              data-focus-target="knowledge-graph-canvas"
              data-focus-target-order="1"
              className="h-32 w-full border border-dashed border-foreground/20 rounded flex items-center justify-center text-xs text-foreground/40 font-mono focus:outline-none focus:ring-1 focus:ring-accent"
            >
              [ Graph canvas placeholder ]
            </div>
          </div>
        </section>
      </main>

      {/* Bottom: Learning Request and Document Upload Input Area */}
      <footer
        data-focus-panel="learning-inputs"
        data-focus-panel-order="3"
        tabIndex={0}
        className="border-t border-foreground/20 p-4 bg-background focus:outline-none focus:ring-1 focus:ring-accent"
      >
        <form onSubmit={(e) => e.preventDefault()} className="space-y-3">
          <div>
            <label
              htmlFor="learning-request"
              className="block text-xs uppercase tracking-wider text-accent font-bold mb-1"
            >
              Lesson Plan Request
            </label>
            <input
              id="learning-request"
              type="text"
              readOnly
              data-focus-target="learning-request-input"
              data-focus-target-order="1"
              placeholder="Enter a concept to learn (e.g., Eigenvectors, Gradient Descent)..."
              className="w-full bg-background border border-foreground/30 rounded px-3 py-2 text-xs text-foreground placeholder-foreground/40 focus:outline-none focus:border-accent focus:ring-1 focus:ring-accent"
            />
          </div>

          <div>
            <label
              htmlFor="document-upload"
              className="block text-xs uppercase tracking-wider text-accent font-bold mb-1"
            >
              Upload Supporting Documents
            </label>
            <input
              id="document-upload"
              type="file"
              disabled
              data-focus-target="document-upload-input"
              data-focus-target-order="2"
              className="block w-full text-xs text-foreground/50 file:mr-3 file:py-1.5 file:px-3 file:rounded file:border file:border-foreground/20 file:bg-foreground/5 file:text-foreground file:text-xs file:font-serif focus:outline-none focus:ring-1 focus:ring-accent"
            />
          </div>
        </form>
      </footer>
    </div>
  );
}
