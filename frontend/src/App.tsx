import { useState, useRef, useCallback, useMemo } from "react";
import { useFocusRegistry, HintOverlay } from "./keyboard";
import { CommandPalette, createScaffoldActions, useCommandShortcut } from "./commands";
import { BackendAccountPanel } from "./settings/BackendAccountPanel";
import { useBackendSession } from "./settings/useBackendSession";
import { ConceptGraphWorkspace } from "./graph/ConceptGraphWorkspace";
import { LessonPlanCatalogPanel } from "./lessonPlans/LessonPlanCatalogPanel";
import { LessonPlanGraphPanel } from "./lessonPlans/LessonPlanGraphPanel";

type CenterView = "concept" | "lesson-plan" | "closed";

interface CenterViewSnapshot {
  readonly generation: symbol;
  readonly view: CenterView;
}

export default function App(): JSX.Element {
  const [isPaletteOpen, setIsPaletteOpen] = useState(false);
  const triggerButtonRef = useRef<HTMLButtonElement | null>(null);
  const priorElementRef = useRef<HTMLElement | null>(null);

  const {
    backend,
    signedInBackend,
    signOutResult,
    onUseOrigin,
    acceptSession,
    onSignedOut,
  } = useBackendSession();

  const backendGeneration = useMemo(() => Symbol(), [signedInBackend]);

  const [openedCatalogGeneration, setOpenedCatalogGeneration] = useState<symbol | null>(null);
  const isCatalogOpen = signedInBackend !== null && openedCatalogGeneration === backendGeneration;

  const [selectedPlanSnapshot, setSelectedPlanSnapshot] = useState<{
    readonly generation: symbol;
    readonly planId: string;
  } | null>(null);
  const selectedPlanId =
    signedInBackend !== null && selectedPlanSnapshot?.generation === backendGeneration
      ? selectedPlanSnapshot.planId
      : null;

  const handleSelectPlan = useCallback(
    (planId: string) => {
      setSelectedPlanSnapshot({ generation: backendGeneration, planId });
    },
    [backendGeneration],
  );

  const [centerViewSnapshot, setCenterViewSnapshot] = useState<CenterViewSnapshot | null>(null);
  const activeCenterView: CenterView =
    signedInBackend !== null && centerViewSnapshot?.generation === backendGeneration
      ? centerViewSnapshot.view
      : "closed";

  const isConceptGraphOpen = activeCenterView === "concept";
  const isLessonPlanGraphOpen =
    activeCenterView === "lesson-plan" && selectedPlanId !== null;
  const isAnyGraphOpen = isConceptGraphOpen || isLessonPlanGraphOpen;

  const signOutNotice =
    signOutResult === "confirmed"
      ? "Signed out."
      : signOutResult === "unconfirmed"
      ? "Signed out locally. Server sign-out could not be confirmed."
      : "";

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
      <style>{`.backend-settings:not([open]) > .backend-settings-panel { display: none; }`}</style>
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
      <header className="relative flex min-h-10 flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-foreground/20 px-4 py-1 text-xs tracking-wider">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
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

          <details className="backend-settings">
            <summary className="cursor-pointer select-none rounded border border-foreground/20 bg-background px-2 py-0.5 text-[11px] text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent font-serif">
              Backend settings
            </summary>
            <div className="backend-settings-panel absolute right-4 top-full z-30 mt-1.5 max-h-[calc(100dvh-6rem)] w-80 max-w-[calc(100vw-2rem)] overflow-y-auto rounded border border-foreground/20 bg-background font-serif shadow-lg">
              <BackendAccountPanel
                initialOrigin={backend?.origin ?? "http://127.0.0.1:8000"}
                backend={backend}
                signedInBackend={signedInBackend}
                onUseOrigin={onUseOrigin}
                acceptSession={acceptSession}
                onSignedOut={onSignedOut}
              />
            </div>
          </details>
        </div>
        <span className="text-foreground/60">
          {selectedPlanId !== null ? "Lesson plan selected" : "Startup: No lesson plan selected"}
        </span>
      </header>
      <div
        role="status"
        aria-label="Account activity"
        className={signOutNotice ? "px-4 py-1 text-xs text-foreground/80" : "sr-only"}
      >
        {signOutNotice}
      </div>

      {/* Main Workspace: Split between Left (Lesson Plans) and Center (Knowledge Graph) */}
      <main className="flex flex-1 min-h-0 overflow-hidden">
        {/* Left: Lesson Plans Panel */}
        <section
          aria-labelledby="lesson-plans-heading"
          data-focus-panel="lesson-plans"
          data-focus-panel-order="1"
          tabIndex={0}
          className={`w-72 shrink-0 border-r border-foreground/20 p-4 flex flex-col focus:outline-none focus:ring-1 focus:ring-accent ${
            isCatalogOpen ? "gap-4 overflow-y-auto" : signedInBackend === null ? "justify-between" : "gap-3"
          }`}
        >
          <div className={signedInBackend === null ? "" : "flex flex-wrap items-center justify-between gap-2"}>
            <h2
              id="lesson-plans-heading"
              className={`text-xs uppercase tracking-widest text-accent font-bold ${signedInBackend === null ? "mb-3" : ""}`}
            >
              Lesson Plans
            </h2>
            {signedInBackend === null ? (
              <div
                tabIndex={0}
                data-focus-target="lesson-plans-placeholder"
                data-focus-target-order="1"
                className="border border-dashed border-foreground/20 p-3 rounded text-xs text-foreground/60 focus:outline-none focus:ring-1 focus:ring-accent"
              >
                No lesson plans yet. Request a topic below to begin.
              </div>
            ) : (
                <button
                  type="button"
                  aria-expanded={isCatalogOpen}
                  data-focus-target="lesson-plans-placeholder"
                  data-focus-target-order="1"
                  onClick={(event) => {
                    event.currentTarget.focus();
                    setOpenedCatalogGeneration(isCatalogOpen ? null : backendGeneration);
                  }}
                  className="rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent font-serif"
                >
                  {isCatalogOpen ? "Close lesson plans" : "Open lesson plans"}
                </button>
            )}
          </div>
          {signedInBackend === null && (
            <div className="text-[11px] text-foreground/40 font-mono">
              Empty placeholder
            </div>
          )}
          {isCatalogOpen && (
            <LessonPlanCatalogPanel
              api={signedInBackend.lessonPlanApi}
              planningApi={signedInBackend.planningJobApi ?? null}
              selectedPlanId={selectedPlanId}
              onSelectPlan={handleSelectPlan}
            />
          )}
        </section>

        {/* Center: Knowledge Graph Overview Placeholder */}
        <section
          aria-labelledby="knowledge-graph-heading"
          data-focus-panel="knowledge-graph"
          data-focus-panel-order="2"
          tabIndex={0}
          className={`flex-1 min-w-0 overflow-y-auto p-4 flex flex-col border-foreground/20 focus:outline-none focus:ring-1 focus:ring-accent ${
            isAnyGraphOpen ? "gap-4" : "items-center justify-center"
          }`}
        >
          <div
            className={
              isAnyGraphOpen
                ? "flex flex-wrap items-center justify-between gap-4"
                : "max-w-md text-center"
            }
          >
            <h2
              id="knowledge-graph-heading"
              className="text-xs uppercase tracking-widest text-accent font-bold mb-2"
            >
              Knowledge Graph
            </h2>
            {signedInBackend === null ? (
              <>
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
              </>
            ) : (
              <div className="flex flex-wrap items-center justify-center gap-2">
                <button
                  type="button"
                  aria-expanded={isConceptGraphOpen}
                  data-focus-target="knowledge-graph-canvas"
                  data-focus-target-order="1"
                  onClick={(event) => {
                    event.currentTarget.focus();
                    setCenterViewSnapshot(
                      isConceptGraphOpen
                        ? { generation: backendGeneration, view: "closed" }
                        : { generation: backendGeneration, view: "concept" },
                    );
                  }}
                  className="rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent font-serif"
                >
                  {isConceptGraphOpen ? "Close concept graph" : "Open concept graph"}
                </button>
                {selectedPlanId !== null && (
                  <button
                    type="button"
                    aria-expanded={isLessonPlanGraphOpen}
                    onClick={(event) => {
                      event.currentTarget.focus();
                      setCenterViewSnapshot(
                        isLessonPlanGraphOpen
                          ? { generation: backendGeneration, view: "closed" }
                          : { generation: backendGeneration, view: "lesson-plan" },
                      );
                    }}
                    className="rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent font-serif"
                  >
                    {isLessonPlanGraphOpen
                      ? "Close lesson-plan graph"
                      : "Open lesson-plan graph"}
                  </button>
                )}
              </div>
            )}
          </div>
          {signedInBackend !== null && isConceptGraphOpen && (
            <ConceptGraphWorkspace
              conceptApi={signedInBackend.conceptApi}
              neighborhoodApi={signedInBackend.neighborhoodApi}
              learnerApi={signedInBackend.learnerApi}
            />
          )}
          {signedInBackend !== null && isLessonPlanGraphOpen && (
            <LessonPlanGraphPanel
              planId={selectedPlanId}
              subgraphApi={signedInBackend.lessonPlanSubgraphApi}
              conceptApi={signedInBackend.conceptApi}
              learnerApi={signedInBackend.learnerApi}
            />
          )}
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
