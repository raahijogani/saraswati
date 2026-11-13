import type { CommandAction } from "./types";
import { isTargetEligible } from "../keyboard/dom";

export interface ScaffoldActionOptions {
  triggerRef?: React.RefObject<HTMLElement | null>;
}

export function createScaffoldActions(options?: ScaffoldActionOptions): CommandAction[] {
  const focusElement = (selector: string) => {
    const el = document.querySelector<HTMLElement>(selector);
    const isConnected = el ? (el.isConnected ?? document.contains(el)) : false;
    if (el && isConnected && isTargetEligible(el) && typeof el.focus === "function") {
      el.focus();
    } else if (
      options?.triggerRef?.current &&
      isTargetEligible(options.triggerRef.current) &&
      typeof options.triggerRef.current.focus === "function"
    ) {
      options.triggerRef.current.focus();
    }
  };

  return [
    {
      id: "focus-lesson-plans",
      label: "Focus Lesson Plans Panel",
      keywords: ["lesson", "plans", "panel", "navigation"],
      group: "Navigation",
      onSelect: () => focusElement('[data-focus-panel="lesson-plans"]'),
    },
    {
      id: "focus-knowledge-graph",
      label: "Focus Knowledge Graph Panel",
      keywords: ["knowledge", "graph", "panel", "canvas", "navigation"],
      group: "Navigation",
      onSelect: () => focusElement('[data-focus-panel="knowledge-graph"]'),
    },
    {
      id: "focus-request-input",
      label: "Focus Lesson Plan Request Input",
      keywords: ["request", "input", "topic", "concept", "navigation"],
      group: "Navigation",
      onSelect: () => focusElement('[data-focus-target="learning-request-input"]'),
    },
    {
      id: "create-request",
      label: "Create Request",
      keywords: ["create", "request", "topic", "lesson"],
      group: "Actions",
      disabled: true,
      disabledReason: "Backend request service unavailable in initial scaffold",
    },
    {
      id: "select-lesson-plan",
      label: "Select Lesson Plan",
      keywords: ["select", "lesson", "plan", "choose"],
      group: "Actions",
      disabled: true,
      disabledReason: "No lesson plans available",
    },
    {
      id: "current-lesson",
      label: "Current Lesson",
      keywords: ["current", "lesson", "active", "resume"],
      group: "Actions",
      disabled: true,
      disabledReason: "No active lesson selected",
    },
  ];
}
