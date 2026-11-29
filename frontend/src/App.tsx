import { useState, useRef, useCallback, useMemo, useEffect } from "react";
import type { ChangeEvent, FormEvent } from "react";
import { useFocusRegistry, HintOverlay } from "./keyboard";
import { CommandPalette, createScaffoldActions, useCommandShortcut } from "./commands";
import { BackendAccountPanel } from "./settings/BackendAccountPanel";
import { useBackendSession } from "./settings/useBackendSession";
import { ConceptGraphWorkspace } from "./graph/ConceptGraphWorkspace";
import { LessonPlanCatalogPanel } from "./lessonPlans/LessonPlanCatalogPanel";
import { LessonPlanGraphPanel } from "./lessonPlans/LessonPlanGraphPanel";
import { TeachingAssessmentPanel } from "./teaching/TeachingAssessmentPanel";
import { TeachingSessionPanel } from "./teaching/TeachingSessionPanel";
import { LearningStatusPanel } from "./teaching/LearningStatusPanel";
import { ArtifactReferencePanel } from "./artifacts/ArtifactReferencePanel";
import type { ArtifactReference } from "./artifacts/ArtifactReferencePanel";
import { mapArtifactMetadataToReference } from "./api/artifacts";
import {
  MAX_DOCUMENT_BYTES,
  normalizeDocumentMediaType,
  validateDocumentDisplayName,
  type DocumentMetadata,
  type DocumentMediaType,
} from "./api/documents";
import type { PlanningJobStatus } from "./api/planningJobs";
import { ApiTransportError } from "./api/transport";

type CenterView = "concept" | "lesson-plan" | "closed";

interface CenterViewSnapshot {
  readonly generation: symbol;
  readonly view: CenterView;
}

type UploadState =
  | { readonly status: "idle" }
  | { readonly status: "uploading"; readonly displayName: string }
  | { readonly status: "uploaded"; readonly metadata: DocumentMetadata }
  | { readonly status: "error"; readonly message: string };

type PlanningState =
  | { readonly status: "idle" }
  | { readonly status: "submitting" }
  | { readonly status: "accepted"; readonly jobStatus: PlanningJobStatus }
  | { readonly status: "error" };

interface ScopedState<T> {
  readonly generation: symbol;
  readonly value: T;
}

interface ArtifactReferenceSnapshot {
  readonly generation: symbol;
  readonly references: readonly ArtifactReference[];
}

function documentMediaType(file: File): DocumentMediaType {
  if (file.type) return normalizeDocumentMediaType(file.type);
  const extension = file.name.toLowerCase().split(".").pop();
  if (extension === "pdf") return "application/pdf";
  if (extension === "txt") return "text/plain";
  if (extension === "md" || extension === "markdown") return "text/markdown";
  throw new ApiTransportError("configuration");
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
  const backendGenerationRef = useRef(backendGeneration);
  backendGenerationRef.current = backendGeneration;
  const [target, setTarget] = useState("");
  const [uploadSnapshot, setUploadSnapshot] = useState<ScopedState<UploadState> | null>(null);
  const [planningSnapshot, setPlanningSnapshot] = useState<ScopedState<PlanningState> | null>(null);
  const activeUploadRef = useRef<{ readonly generation: symbol; readonly controller: AbortController } | null>(null);
  const activePlanningRef = useRef<{ readonly generation: symbol; readonly controller: AbortController } | null>(null);
  const uploadState =
    uploadSnapshot?.generation === backendGeneration ? uploadSnapshot.value : { status: "idle" as const };
  const planningState =
    planningSnapshot?.generation === backendGeneration ? planningSnapshot.value : { status: "idle" as const };

  useEffect(() => {
    setTarget("");
    setUploadSnapshot(null);
    setPlanningSnapshot(null);
    return () => {
      activeUploadRef.current?.controller.abort();
      activeUploadRef.current = null;
      activePlanningRef.current?.controller.abort();
      activePlanningRef.current = null;
    };
  }, [backendGeneration]);

  const handleUpload = useCallback(async (file: File): Promise<void> => {
    if (signedInBackend === null) return;
    activeUploadRef.current?.controller.abort();
    const controller = new AbortController();
    const generation = Symbol();
    const currentBackendGeneration = backendGeneration;
    activeUploadRef.current = { generation, controller };
    const isCurrent = () =>
      activeUploadRef.current?.generation === generation &&
      currentBackendGeneration === backendGenerationRef.current &&
      !controller.signal.aborted;
    try {
      const displayName = validateDocumentDisplayName(file.name);
      if (file.size < 1 || file.size > MAX_DOCUMENT_BYTES) {
        throw new ApiTransportError("configuration");
      }
      const mediaType = documentMediaType(file);
      const documentApi = signedInBackend.documentApi;
      if (documentApi === undefined) throw new ApiTransportError("configuration");
      setUploadSnapshot({
        generation: backendGeneration,
        value: { status: "uploading", displayName },
      });
      const bytes = new Uint8Array(await file.arrayBuffer());
      if (!isCurrent()) return;
      const metadata = await documentApi.uploadDocument(
        { displayName, mediaType, bytes },
        controller.signal,
      );
      if (isCurrent()) {
        activeUploadRef.current = null;
        setUploadSnapshot({
          generation: backendGeneration,
          value: { status: "uploaded", metadata },
        });
      }
    } catch {
      if (isCurrent()) {
        activeUploadRef.current = null;
        setUploadSnapshot({
          generation: backendGeneration,
          value: {
            status: "error",
            message: "Document upload failed. Check the file and backend, then try again.",
          },
        });
      }
    }
  }, [backendGeneration, signedInBackend]);

  const handleTargetSubmit = useCallback((event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    if (signedInBackend === null || activePlanningRef.current !== null) return;
    const topic = target.trim();
    const length = Array.from(topic).length;
    if (length < 3 || length > 512) {
      setPlanningSnapshot({
        generation: backendGeneration,
        value: { status: "error" },
      });
      return;
    }
    const controller = new AbortController();
    const generation = Symbol();
    const currentBackendGeneration = backendGeneration;
    activePlanningRef.current = { generation, controller };
    setPlanningSnapshot({ generation: backendGeneration, value: { status: "submitting" } });
    void Promise.resolve()
      .then(() =>
        signedInBackend.planningJobApi?.createPlanningJob({ topic }, controller.signal),
      )
      .then((result) => {
        const isCurrent =
          activePlanningRef.current?.generation === generation &&
          currentBackendGeneration === backendGenerationRef.current &&
          !controller.signal.aborted;
        if (!isCurrent) return;
        activePlanningRef.current = null;
        if (result === undefined) {
          setPlanningSnapshot({ generation: backendGeneration, value: { status: "error" } });
          return;
        }
        setPlanningSnapshot({
          generation: backendGeneration,
          value: { status: "accepted", jobStatus: result.status },
        });
        if (result.status === "completed") {
          setOpenedCatalogGeneration(backendGeneration);
        }
      })
      .catch(() => {
        if (
          activePlanningRef.current?.generation === generation &&
          currentBackendGeneration === backendGenerationRef.current &&
          !controller.signal.aborted
        ) {
          activePlanningRef.current = null;
          setPlanningSnapshot({ generation: backendGeneration, value: { status: "error" } });
        }
      });
  }, [backendGeneration, signedInBackend, target]);

  const handleUploadInput = useCallback((event: ChangeEvent<HTMLInputElement>): void => {
    const file = event.currentTarget.files?.[0];
    event.currentTarget.value = "";
    if (file) void handleUpload(file);
  }, [handleUpload]);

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
  const selectedPlanGeneration = useMemo(
    () => Symbol(),
    [backendGeneration, selectedPlanId],
  );
  const selectedPlanGenerationRef = useRef(selectedPlanGeneration);
  selectedPlanGenerationRef.current = selectedPlanGeneration;
  const [artifactReferenceSnapshot, setArtifactReferenceSnapshot] =
    useState<ArtifactReferenceSnapshot | null>(null);
  const activeArtifactRef = useRef<{
    readonly generation: symbol;
    readonly controller: AbortController;
  } | null>(null);
  const artifactReferences =
    artifactReferenceSnapshot?.generation === selectedPlanGeneration
      ? artifactReferenceSnapshot.references
      : [];

  useEffect(() => {
    activeArtifactRef.current?.controller.abort();
    activeArtifactRef.current = null;
    setArtifactReferenceSnapshot({
      generation: selectedPlanGeneration,
      references: [],
    });

    if (
      signedInBackend === null ||
      selectedPlanId === null ||
      signedInBackend.artifactApi === undefined
    ) {
      return;
    }

    const controller = new AbortController();
    const generation = selectedPlanGeneration;
    activeArtifactRef.current = { generation, controller };
    const isCurrent = () =>
      activeArtifactRef.current?.generation === generation &&
      selectedPlanGenerationRef.current === generation &&
      !controller.signal.aborted;

    void signedInBackend.artifactApi
      .listArtifacts({ limit: 24, lessonPlanId: selectedPlanId }, controller.signal)
      .then(async (page) => {
        if (!isCurrent()) return;
        const references: ArtifactReference[] = [];
        for (let index = 0; index < page.items.length; index += 1) {
          if (!isCurrent()) return;
          const item = page.items[index];
          const mapped = mapArtifactMetadataToReference(item, generation, index);
          if (mapped === null) continue;
          if (mapped.kind === 'document') {
            let content: Uint8Array | undefined;
            if (signedInBackend.documentApi !== undefined) {
              try {
                const document = await signedInBackend.documentApi.readDocumentContent(
                  item.artifact_id,
                  controller.signal,
                );
                if (
                  document.contentType === item.media_type
                ) {
                  content = document.bytes;
                }
              } catch {
                content = undefined;
              }
            }
            if (!isCurrent()) return;
            references.push({
              ...mapped,
              ...(content === undefined ? {} : { content }),
            });
          } else {
            references.push(mapped);
          }
        }
        if (isCurrent()) {
          activeArtifactRef.current = null;
          setArtifactReferenceSnapshot({ generation, references });
        }
      })
      .catch(() => {
        if (isCurrent()) {
          activeArtifactRef.current = null;
          setArtifactReferenceSnapshot({ generation, references: [] });
        }
      });

    return () => {
      if (activeArtifactRef.current?.generation === generation) {
        controller.abort();
        activeArtifactRef.current = null;
      }
    };
  }, [selectedPlanId, selectedPlanGeneration, signedInBackend]);

  const [centerViewSnapshot, setCenterViewSnapshot] = useState<CenterViewSnapshot | null>(null);

  const handleSelectPlan = useCallback(
    (planId: string) => {
      setSelectedPlanSnapshot({ generation: backendGeneration, planId });
      setCenterViewSnapshot({ generation: backendGeneration, view: "closed" });
    },
    [backendGeneration],
  );

  const activeCenterView: CenterView =
    signedInBackend !== null && centerViewSnapshot?.generation === backendGeneration
      ? centerViewSnapshot.view
      : "closed";

  const isConceptGraphOpen = activeCenterView === "concept";
  const isLessonPlanGraphOpen =
    activeCenterView === "lesson-plan" && selectedPlanId !== null;
  const hasSelectedPlan = signedInBackend !== null && selectedPlanId !== null;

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

      {/* Main Workspace: lesson plans remain alongside the current learning view. */}
      <main className="flex flex-1 min-h-0 overflow-hidden max-md:flex-col">
        {/* Left: Lesson Plans Panel */}
        <section
          aria-labelledby="lesson-plans-heading"
          data-focus-panel="lesson-plans"
          data-focus-panel-order="1"
          tabIndex={0}
          className={`w-72 shrink-0 border-r border-foreground/20 p-4 flex flex-col focus:outline-none focus:ring-1 focus:ring-accent max-md:w-full max-md:max-h-[30dvh] max-md:border-r-0 max-md:border-b ${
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

        {hasSelectedPlan ? (
          <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
            <section
              aria-label="Teaching and assessment workspace"
              data-focus-panel="teaching"
              data-focus-panel-order="2"
              tabIndex={0}
              className="min-h-0 flex-1 overflow-y-auto p-4 focus:outline-none focus:ring-1 focus:ring-accent"
            >
              <div data-layout-slot="teaching">
                <TeachingSessionPanel
                  key={selectedPlanId}
                  api={signedInBackend.teachingSessionApi}
                  planId={selectedPlanId}
                />
                <LearningStatusPanel
                  planId={selectedPlanId}
                  generation={selectedPlanGeneration}
                />
                <TeachingAssessmentPanel
                  key={selectedPlanId}
                  planId={selectedPlanId}
                  lessonState={{ planId: selectedPlanId, status: "unavailable" }}
                  assessmentState={{ planId: selectedPlanId, status: "unavailable" }}
                />
                <ArtifactReferencePanel
                  generation={selectedPlanGeneration}
                  references={artifactReferences}
                />
              </div>
            </section>

            <section
              aria-labelledby="plan-graph-position-heading"
              data-focus-panel="lesson-plan-graph"
              data-focus-panel-order="3"
              tabIndex={0}
              className="max-h-[45%] min-h-36 shrink-0 overflow-y-auto border-t border-foreground/20 p-4 focus:outline-none focus:ring-1 focus:ring-accent max-md:max-h-[40%]"
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2
                  id="plan-graph-position-heading"
                  className="text-xs uppercase tracking-widest text-accent font-bold"
                >
                  Current position and lesson-plan graph
                </h2>
                <button
                  type="button"
                  aria-expanded={isLessonPlanGraphOpen}
                  data-focus-target="lesson-plan-graph-toggle"
                  data-focus-target-order="1"
                  onClick={(event) => {
                    event.currentTarget.focus();
                    setCenterViewSnapshot(
                      isLessonPlanGraphOpen
                        ? { generation: backendGeneration, view: "closed" }
                        : { generation: backendGeneration, view: "lesson-plan" },
                    );
                  }}
                  className="rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus-visible:ring-1 focus-visible:ring-accent font-serif"
                >
                  {isLessonPlanGraphOpen ? "Close lesson-plan graph" : "Open lesson-plan graph"}
                </button>
              </div>
              <p role="status" aria-live="polite" className="mt-2 text-xs text-foreground/70">
                Current lesson position is unavailable; no active teaching position is reported.
              </p>
              {!isLessonPlanGraphOpen ? (
                <p role="status" aria-live="polite" className="mt-1 text-xs text-foreground/60">
                  The plan graph has not been loaded. Open it to request the accepted plan graph.
                </p>
              ) : (
                <div data-layout-slot="plan-graph" className="mt-3">
                  <LessonPlanGraphPanel
                    planId={selectedPlanId}
                    subgraphApi={signedInBackend.lessonPlanSubgraphApi}
                    conceptApi={signedInBackend.conceptApi}
                    learnerApi={signedInBackend.learnerApi}
                  />
                </div>
              )}
            </section>
          </div>
        ) : (
          <section
            aria-labelledby="knowledge-graph-heading"
            data-focus-panel="knowledge-graph"
            data-focus-panel-order="2"
            tabIndex={0}
            className={`flex min-w-0 flex-1 flex-col overflow-y-auto border-foreground/20 p-4 focus:outline-none focus:ring-1 focus:ring-accent ${
              isConceptGraphOpen ? "gap-4" : "items-center justify-center"
            }`}
          >
            <div className={isConceptGraphOpen ? "flex flex-wrap items-center justify-between gap-4" : "max-w-md text-center"}>
              <h2
                id="knowledge-graph-heading"
                className="mb-2 text-xs uppercase tracking-widest text-accent font-bold"
              >
                Knowledge Graph
              </h2>
              {signedInBackend === null ? (
                <>
                  <p className="mb-4 text-xs text-foreground/70">
                    Knowledge graph overview is empty. Select or create a lesson plan
                    to visualize concepts and learner mastery.
                  </p>
                  <div
                    tabIndex={0}
                    data-focus-target="knowledge-graph-canvas"
                    data-focus-target-order="1"
                    className="flex h-32 w-full items-center justify-center rounded border border-dashed border-foreground/20 text-xs text-foreground/40 font-mono focus:outline-none focus:ring-1 focus:ring-accent"
                  >
                    [ Graph canvas placeholder ]
                  </div>
                </>
              ) : (
                <div className="flex max-w-lg flex-col items-center gap-3 text-center">
                  {!isConceptGraphOpen && (
                    <p className="text-xs text-foreground/70">
                      Your learning workspace is ready. Open the knowledge graph or choose a
                      lesson plan to load backend-reported concepts and learner dimensions.
                    </p>
                  )}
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
          </section>
        )}
      </main>

      {/* Bottom: Learning Request and Document Upload Input Area */}
      <footer
        data-focus-panel="learning-inputs"
        data-focus-panel-order={hasSelectedPlan ? "4" : "3"}
        tabIndex={0}
        className="border-t border-foreground/20 p-4 bg-background focus:outline-none focus:ring-1 focus:ring-accent"
      >
        <form onSubmit={handleTargetSubmit} className="space-y-3">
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
              value={target}
              onChange={(event) => {
                setTarget(event.currentTarget.value);
                setPlanningSnapshot({ generation: backendGeneration, value: { status: "idle" } });
              }}
              maxLength={1024}
              readOnly={signedInBackend === null}
              disabled={planningState.status === "submitting"}
              data-focus-target="learning-request-input"
              data-focus-target-order="1"
              placeholder="Enter a concept to learn (e.g., Eigenvectors, Gradient Descent)..."
              className="w-full bg-background border border-foreground/30 rounded px-3 py-2 text-xs text-foreground placeholder-foreground/40 focus:outline-none focus:border-accent focus:ring-1 focus:ring-accent"
            />
            <button
              type="submit"
              disabled={signedInBackend === null || planningState.status === "submitting"}
              className="mt-2 rounded border border-foreground/20 bg-background px-3 py-1.5 text-xs text-foreground/80 hover:text-accent hover:border-accent focus:outline-none focus:ring-1 focus:ring-accent disabled:opacity-40"
            >
              {planningState.status === "submitting" ? "Submitting…" : "Submit learning request"}
            </button>
            <p role="status" aria-label="Learning request status" aria-live="polite" aria-atomic="true" className="min-h-4 text-xs text-foreground/70">
              {planningState.status === "submitting"
                ? "Submitting planning request…"
                : planningState.status === "error"
                  ? Array.from(target.trim()).length < 3 || Array.from(target.trim()).length > 512
                    ? "Enter a topic with 3 to 512 characters."
                    : "Could not submit the planning request. Try again."
                  : planningState.status === "accepted"
                    ? planningState.jobStatus === "completed"
                      ? "Planning completed. Select an available lesson plan to continue."
                      : planningState.jobStatus === "failed" || planningState.jobStatus === "cancelled"
                        ? `Planning ${planningState.jobStatus}. Edit the topic to try again.`
                        : `Planning job ${planningState.jobStatus}. The lesson plan is not ready yet.`
                    : ""}
            </p>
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
              accept=".pdf,.txt,.md,.markdown,application/pdf,text/plain,text/markdown"
              onChange={handleUploadInput}
              disabled={signedInBackend === null || uploadState.status === "uploading"}
              data-focus-target="document-upload-input"
              data-focus-target-order="3"
              className="block w-full text-xs text-foreground/50 file:mr-3 file:py-1.5 file:px-3 file:rounded file:border file:border-foreground/20 file:bg-foreground/5 file:text-foreground file:text-xs file:font-serif focus:outline-none focus:ring-1 focus:ring-accent"
            />
            <p role="status" aria-label="Document upload status" aria-live="polite" aria-atomic="true" className="min-h-4 text-xs text-foreground/70">
              {uploadState.status === "uploading"
                ? `Uploading ${uploadState.displayName}…`
                : uploadState.status === "uploaded"
                  ? `Uploaded ${uploadState.metadata.display_name}. Source processing is pending; readiness is not reported by the backend.`
                  : uploadState.status === "error"
                    ? uploadState.message
                    : signedInBackend === null
                      ? "Sign in to upload a supporting document."
                      : "Optional: PDF, plain text, or Markdown; up to 1 MiB."}
            </p>
          </div>
        </form>
      </footer>
    </div>
  );
}
