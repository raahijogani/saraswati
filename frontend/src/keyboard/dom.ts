/**
 * DOM utility functions for keyboard focus navigation and eligibility checks.
 */

/**
 * Checks whether an element is an editable input/field where keyboard shortcuts
 * must NEVER intercept normal typing.
 */
export function isEditableElement(el: HTMLElement | null): boolean {
  if (!el || typeof el.tagName !== "string") return false;

  const tagName = el.tagName.toLowerCase();

  // All input fields, textareas, and select elements
  if (tagName === "input" || tagName === "textarea" || tagName === "select") {
    return true;
  }

  // contenteditable elements and their descendants
  if (el.isContentEditable) {
    return true;
  }
  if (el.closest?.('[contenteditable="true"], [contenteditable=""]')) {
    return true;
  }

  return false;
}

/**
 * Checks whether an element or any of its ancestors is an iframe.
 * Avoids inspecting or trapping iframe contents.
 */
export function isIframeElement(el: HTMLElement | null): boolean {
  if (!el || typeof el.tagName !== "string") return false;
  return el.tagName.toLowerCase() === "iframe" || Boolean(el.closest?.("iframe"));
}

/**
 * Checks whether an element is visible in the DOM.
 * Walks ancestors for hidden, aria-hidden, display:none, and visibility:hidden/collapse
 * checking both inline and computed style.
 */
export function isTargetVisible(el: HTMLElement): boolean {
  if (!el || typeof el.getAttribute !== "function") return false;

  let current: HTMLElement | null = el;
  while (current && current.nodeType === 1) {
    if (current.hidden || current.hasAttribute("hidden")) {
      return false;
    }
    if (current.getAttribute("aria-hidden") === "true") {
      return false;
    }

    // Check inline style
    if (current.style) {
      if (current.style.display === "none") {
        return false;
      }
      const vis = current.style.visibility;
      if (vis === "hidden" || vis === "collapse") {
        return false;
      }
    }

    // Check computed style if in an environment that supports it
    if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
      try {
        const style = window.getComputedStyle(current);
        if (style.display === "none") {
          return false;
        }
        if (style.visibility === "hidden" || style.visibility === "collapse") {
          return false;
        }
      } catch {
        // Ignore if element is not in active document style engine
      }
    }

    current = current.parentElement;
  }

  return true;
}

/**
 * Checks whether an element is enabled and not inert/disabled.
 * Walks ancestors to check disabled properties, inert, and disabled fieldset.
 */
export function isTargetEnabled(el: HTMLElement): boolean {
  if (!el || typeof el.getAttribute !== "function") return false;

  let current: HTMLElement | null = el;
  while (current && current.nodeType === 1) {
    // Check disabled property (e.g. HTMLButtonElement, HTMLInputElement) or fieldset ancestor
    if (
      "disabled" in current &&
      (current === el || current.tagName.toLowerCase() === "fieldset") &&
      Boolean((current as HTMLInputElement | HTMLButtonElement).disabled)
    ) {
      return false;
    }

    if (current.getAttribute("aria-disabled") === "true") {
      return false;
    }

    // Check inert property / attribute
    if (
      ("inert" in current && Boolean((current as HTMLElement & { inert?: boolean }).inert)) ||
      current.hasAttribute("inert")
    ) {
      return false;
    }

    current = current.parentElement;
  }

  return true;
}

/**
 * Checks whether an element is eligible for focus navigation and hint overlays.
 */
export function isTargetEligible(el: HTMLElement): boolean {
  return isTargetVisible(el) && isTargetEnabled(el);
}

/**
 * Checks if a keyboard event should bypass keyboard navigation shortcuts.
 */
export function shouldBypassKeyboard(e: KeyboardEvent): boolean {
  // 1. Already defaultPrevented
  if (e.defaultPrevented) return true;

  // 2. IME composition in progress
  if (e.isComposing || e.keyCode === 229) return true;

  // 3. Modifiers (Ctrl, Alt, Meta)
  if (e.ctrlKey || e.altKey || e.metaKey) return true;

  const rawTarget = e.target;
  const target =
    rawTarget && typeof rawTarget === "object" && "tagName" in rawTarget
      ? (rawTarget as HTMLElement)
      : document.activeElement && "tagName" in document.activeElement
      ? (document.activeElement as HTMLElement)
      : null;

  // 4. Target is an iframe or inside an iframe
  if (isIframeElement(target)) return true;

  // 5. Target is an editable input or inside contenteditable
  if (isEditableElement(target)) return true;

  // 6. Target is disabled, inert, or hidden (if targeting a specific non-body element)
  if (
    target &&
    target !== document.body &&
    (!isTargetVisible(target) || !isTargetEnabled(target))
  ) {
    return true;
  }

  return false;
}

/**
 * Queries all eligible registered panels within a container or document.
 */
export function queryRegisteredPanels(root: ParentNode = document): HTMLElement[] {
  const elements = Array.from(root.querySelectorAll<HTMLElement>("[data-focus-panel]"));
  const eligible = elements.filter(isTargetEligible);

  return eligible.sort((a, b) => {
    const orderA = a.getAttribute("data-focus-panel-order");
    const orderB = b.getAttribute("data-focus-panel-order");
    if (orderA !== null && orderB !== null) {
      return Number(orderA) - Number(orderB);
    }
    if (orderA !== null) return -1;
    if (orderB !== null) return 1;
    return 0;
  });
}

/**
 * Queries all eligible registered targets within a panel, container, or document.
 */
export function queryRegisteredTargets(scope: ParentNode = document): HTMLElement[] {
  const elements = Array.from(scope.querySelectorAll<HTMLElement>("[data-focus-target]"));
  const eligible = elements.filter(isTargetEligible);

  return eligible.sort((a, b) => {
    const orderA = a.getAttribute("data-focus-target-order");
    const orderB = b.getAttribute("data-focus-target-order");
    if (orderA !== null && orderB !== null) {
      return Number(orderA) - Number(orderB);
    }
    if (orderA !== null) return -1;
    if (orderB !== null) return 1;
    return 0;
  });
}
