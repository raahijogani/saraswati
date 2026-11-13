import { useState, useRef, useEffect, useCallback } from "react";
import type {
  FocusRegistryOptions,
  FocusRegistryState,
  HintItem,
} from "./types";
import {
  DEFAULT_HINT_ALPHABET,
  generateHintLabels,
  calculateTargetRect,
} from "./hints";
import {
  shouldBypassKeyboard,
  queryRegisteredPanels,
  queryRegisteredTargets,
  isTargetEligible,
} from "./dom";

export function useFocusRegistry(
  options: FocusRegistryOptions = {},
): FocusRegistryState & {
  exitHintMode: (jumped?: boolean, targetLabel?: string, restoreFocus?: boolean) => void;
  enterHintMode: () => void;
  navigatePanel: (direction: 1 | -1) => void;
  navigateTarget: (direction: 1 | -1) => void;
} {
  const {
    rootRef,
    alphabet = DEFAULT_HINT_ALPHABET,
    enabled = true,
    onHintModeChange,
    onFocusChange,
  } = options;

  const [activePanelId, setActivePanelId] = useState<string | null>(null);
  const [activeTargetId, setActiveTargetId] = useState<string | null>(null);
  const [isHintMode, setIsHintMode] = useState<boolean>(false);
  const [typedQuery, setTypedQuery] = useState<string>("");
  const [hints, setHints] = useState<HintItem[]>([]);
  const [announcement, setAnnouncement] = useState<string>("");

  const priorFocusElementRef = useRef<HTMLElement | null>(null);
  const lastFocusedPanelIdRef = useRef<string | null>(null);
  const lastFocusedTargetIdRef = useRef<string | null>(null);

  const isHintModeRef = useRef<boolean>(false);
  const typedQueryRef = useRef<string>("");
  const hintsRef = useRef<HintItem[]>([]);

  // Keep ref sync with state
  useEffect(() => {
    isHintModeRef.current = isHintMode;
    onHintModeChange?.(isHintMode);
  }, [isHintMode, onHintModeChange]);

  useEffect(() => {
    typedQueryRef.current = typedQuery;
  }, [typedQuery]);

  useEffect(() => {
    hintsRef.current = hints;
  }, [hints]);

  useEffect(() => {
    lastFocusedPanelIdRef.current = activePanelId;
    lastFocusedTargetIdRef.current = activeTargetId;
    onFocusChange?.(activePanelId, activeTargetId);
  }, [activePanelId, activeTargetId, onFocusChange]);

  const getRoot = useCallback((): ParentNode => {
    return rootRef?.current || document;
  }, [rootRef]);

  const checkFocusFallback = useCallback(() => {
    const active = document.activeElement;
    if (!active || active === document.body) {
      if (lastFocusedPanelIdRef.current) {
        const root = getRoot();
        const panel = root.querySelector<HTMLElement>(
          `[data-focus-panel="${lastFocusedPanelIdRef.current}"]`,
        );
        if (panel && isTargetEligible(panel)) {
          panel.focus();
        }
      }
    }
  }, [getRoot]);

  const exitHintMode = useCallback(
    (jumped = false, targetLabel?: string, restoreFocus = true) => {
      isHintModeRef.current = false;
      setIsHintMode(false);
      typedQueryRef.current = "";
      setTypedQuery("");
      hintsRef.current = [];
      setHints([]);

      if (jumped) {
        // "Escape cancels and restores prior focus; Escape after focus jump should not unexpectedly move focus again."
        priorFocusElementRef.current = null;
        setAnnouncement(`Focus jumped to ${targetLabel ?? "target"}. Hint mode closed.`);
      } else {
        const prior = priorFocusElementRef.current;
        priorFocusElementRef.current = null;
        const isPriorConnected = prior ? (prior.isConnected ?? document.contains(prior)) : false;
        if (
          restoreFocus &&
          prior &&
          isPriorConnected &&
          isTargetEligible(prior) &&
          typeof prior.focus === "function"
        ) {
          prior.focus();
        } else if (restoreFocus) {
          checkFocusFallback();
        }
        setAnnouncement("Hint mode cancelled.");
      }
    },
    [checkFocusFallback],
  );

  // When disabling, close any existing hints WITHOUT restoring prior focus
  useEffect(() => {
    if (!enabled && (isHintModeRef.current || hintsRef.current.length > 0)) {
      exitHintMode(false, undefined, false);
    }
  }, [enabled, exitHintMode]);

  const enterHintMode = useCallback(() => {
    if (!enabled || isHintModeRef.current) return;

    const root = getRoot();
    const eligibleTargets = queryRegisteredTargets(root);

    if (eligibleTargets.length === 0) {
      setAnnouncement("Hint mode: No focus targets available.");
      return;
    }

    priorFocusElementRef.current = (
      document.activeElement && document.activeElement !== document.body
        ? document.activeElement
        : null
    ) as HTMLElement | null;

    const labels = generateHintLabels(eligibleTargets.length, alphabet);
    const hintItems: HintItem[] = eligibleTargets.map((el, i) => ({
      id: el.getAttribute("data-focus-target") || `target-${i}`,
      label: labels[i],
      element: el,
      rect: calculateTargetRect(el),
    }));

    hintsRef.current = hintItems;
    setHints(hintItems);
    typedQueryRef.current = "";
    setTypedQuery("");
    isHintModeRef.current = true;
    setIsHintMode(true);
    setAnnouncement(
      `Hint mode activated. ${hintItems.length} targets available. Type label to jump, or Escape to cancel.`,
    );
  }, [alphabet, enabled, getRoot]);

  const navigatePanel = useCallback(
    (direction: 1 | -1) => {
      const root = getRoot();
      const panels = queryRegisteredPanels(root);
      if (panels.length === 0) return;

      const activeEl =
        document.activeElement && document.activeElement !== document.body
          ? (document.activeElement as HTMLElement)
          : null;
      const enclosingPanel = activeEl?.closest<HTMLElement>("[data-focus-panel]");

      let currentIndex = enclosingPanel ? panels.indexOf(enclosingPanel) : -1;
      if (currentIndex === -1 && lastFocusedPanelIdRef.current) {
        currentIndex = panels.findIndex(
          (p) => p.getAttribute("data-focus-panel") === lastFocusedPanelIdRef.current,
        );
      }

      let nextIndex = 0;
      if (currentIndex === -1) {
        nextIndex = direction === 1 ? 0 : panels.length - 1;
      } else {
        nextIndex = (currentIndex + direction + panels.length) % panels.length;
      }

      const targetPanel = panels[nextIndex];
      if (!targetPanel.hasAttribute("tabIndex") && targetPanel.tabIndex === -1) {
        targetPanel.setAttribute("tabIndex", "0");
      }
      targetPanel.focus();

      const panelId = targetPanel.getAttribute("data-focus-panel");
      if (panelId && panelId !== lastFocusedPanelIdRef.current) {
        lastFocusedPanelIdRef.current = panelId;
        setActivePanelId(panelId);
      }
    },
    [getRoot],
  );

  const navigateTarget = useCallback(
    (direction: 1 | -1) => {
      const root = getRoot();
      const activeEl =
        document.activeElement && document.activeElement !== document.body
          ? (document.activeElement as HTMLElement)
          : null;
      let activePanel = activeEl?.closest<HTMLElement>("[data-focus-panel]");

      if (!activePanel && lastFocusedPanelIdRef.current) {
        activePanel = root.querySelector<HTMLElement>(
          `[data-focus-panel="${lastFocusedPanelIdRef.current}"]`,
        );
      }

      if (!activePanel) {
        const panels = queryRegisteredPanels(root);
        activePanel = panels[0] || null;
      }

      if (!activePanel) return;

      const targets = queryRegisteredTargets(activePanel);
      if (targets.length === 0) {
        if (document.activeElement !== activePanel) {
          activePanel.focus();
        }
        return;
      }

      const currentTargetIndex = activeEl ? targets.indexOf(activeEl) : -1;
      let nextTargetIndex = 0;
      if (currentTargetIndex === -1) {
        nextTargetIndex = direction === 1 ? 0 : targets.length - 1;
      } else {
        nextTargetIndex = (currentTargetIndex + direction + targets.length) % targets.length;
      }

      const targetEl = targets[nextTargetIndex];
      if (!targetEl.hasAttribute("tabIndex") && targetEl.tabIndex === -1) {
        targetEl.setAttribute("tabIndex", "0");
      }
      targetEl.focus();

      const targetId = targetEl.getAttribute("data-focus-target");
      if (targetId && targetId !== lastFocusedTargetIdRef.current) {
        lastFocusedTargetIdRef.current = targetId;
        setActiveTargetId(targetId);
      }
    },
    [getRoot],
  );

  // Global keydown handler and observers
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (!enabled) {
        return;
      }

      // Safety bypass checks apply in EVERY mode (modifiers, defaultPrevented, IME, typing, iframe, etc.)
      if (shouldBypassKeyboard(e)) {
        return;
      }

      // 1. Hint mode interaction
      if (isHintModeRef.current) {
        if (e.key === "Escape") {
          e.preventDefault();
          exitHintMode(false);
          return;
        }

        if (e.key === "Backspace") {
          e.preventDefault();
          if (typedQueryRef.current.length > 0) {
            const nextQuery = typedQueryRef.current.slice(0, -1);
            typedQueryRef.current = nextQuery;
            setTypedQuery(nextQuery);
          }
          return;
        }

        if (e.key === "Tab") {
          // The browser owns native Tab navigation; do not restore an old target.
          exitHintMode(false, undefined, false);
          return;
        }

        if (["Shift", "Control", "Alt", "Meta", "CapsLock"].includes(e.key)) {
          return;
        }

        // Alphabet matching
        const char = e.key.toLowerCase();
        if (alphabet.includes(char)) {
          e.preventDefault();
          const nextQuery = typedQueryRef.current + char;

          // Check exact match
          const exact = hintsRef.current.find((h) => h.label === nextQuery);
          if (exact) {
            const isConnected = exact.element.isConnected ?? document.contains(exact.element);
            if (!isConnected || !isTargetEligible(exact.element)) {
              exitHintMode(false);
              return;
            }

            if (!exact.element.hasAttribute("tabIndex") && exact.element.tabIndex === -1) {
              exact.element.setAttribute("tabIndex", "0");
            }
            exact.element.focus();

            const panel = exact.element.closest<HTMLElement>("[data-focus-panel]");
            if (panel) {
              const panelId = panel.getAttribute("data-focus-panel");
              if (panelId && panelId !== lastFocusedPanelIdRef.current) {
                lastFocusedPanelIdRef.current = panelId;
                setActivePanelId(panelId);
              }
            }
            const targetId = exact.element.getAttribute("data-focus-target");
            if (targetId && targetId !== lastFocusedTargetIdRef.current) {
              lastFocusedTargetIdRef.current = targetId;
              setActiveTargetId(targetId);
            }

            exitHintMode(true, exact.label);
            return;
          }

          // Check prefix match
          const hasPrefix = hintsRef.current.some(
            (h) =>
              h.label.startsWith(nextQuery) &&
              (h.element.isConnected ?? document.contains(h.element)) &&
              isTargetEligible(h.element),
          );
          if (hasPrefix) {
            typedQueryRef.current = nextQuery;
            setTypedQuery(nextQuery);
            return;
          }

          // If no match, prevent default and remain in hint mode
          return;
        }

        // Any other key in hint mode
        if (!e.ctrlKey && !e.altKey && !e.metaKey) {
          e.preventDefault();
        }
        return;
      }

      const key = e.key;

      if (key === "f" || key === "F") {
        if (e.repeat) return; // Ignore repeat keydown for entering hint mode
        e.preventDefault();
        enterHintMode();
        return;
      }

      if (key === "h" || key === "H") {
        e.preventDefault();
        navigatePanel(-1);
        return;
      }

      if (key === "l" || key === "L") {
        e.preventDefault();
        navigatePanel(1);
        return;
      }

      if (key === "j" || key === "J") {
        e.preventDefault();
        navigateTarget(1);
        return;
      }

      if (key === "k" || key === "K") {
        e.preventDefault();
        navigateTarget(-1);
        return;
      }
    };

    const handleFocusIn = (e: FocusEvent) => {
      const target = e.target as HTMLElement | null;
      if (!target || typeof target.closest !== "function") return;

      const panel = target.closest<HTMLElement>("[data-focus-panel]");
      if (panel) {
        const pId = panel.getAttribute("data-focus-panel");
        if (pId && pId !== lastFocusedPanelIdRef.current) {
          lastFocusedPanelIdRef.current = pId;
          setActivePanelId(pId);
        }
      }

      const focusTarget = target.closest<HTMLElement>("[data-focus-target]");
      if (focusTarget) {
        const tId = focusTarget.getAttribute("data-focus-target");
        if (tId && tId !== lastFocusedTargetIdRef.current) {
          lastFocusedTargetIdRef.current = tId;
          setActiveTargetId(tId);
        }
      }
    };

    const handleFocusOut = () => {
      checkFocusFallback();
    };

    window.addEventListener("keydown", handleKeyDown);
    document.addEventListener("focusin", handleFocusIn);
    document.addEventListener("focusout", handleFocusOut);

    // MutationObserver to maintain focus when active target disappears
    let observer: MutationObserver | null = null;
    if (typeof MutationObserver !== "undefined" && typeof document !== "undefined") {
      observer = new MutationObserver(() => {
        checkFocusFallback();
      });
      if (document.body) {
        observer.observe(document.body, { childList: true, subtree: true });
      }
    }

    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      document.removeEventListener("focusin", handleFocusIn);
      document.removeEventListener("focusout", handleFocusOut);
      observer?.disconnect();
    };
  }, [
    alphabet,
    checkFocusFallback,
    enabled,
    enterHintMode,
    exitHintMode,
    navigatePanel,
    navigateTarget,
  ]);

  return {
    activePanelId,
    activeTargetId,
    isHintMode,
    typedQuery,
    hints,
    announcement,
    exitHintMode,
    enterHintMode,
    navigatePanel,
    navigateTarget,
  };
}
