import { useEffect } from "react";
import { isIframeElement } from "../keyboard/dom";

/**
 * Checks whether a keyboard event is the global Command Palette shortcut (Ctrl+K or Meta+K).
 * Strict rules:
 * - Case-insensitive 'k' / 'K'
 * - Exactly one of Ctrl or Meta (ctrlKey XOR metaKey)
 * - Alt key must NOT be pressed
 * - Ignores repeat events, defaultPrevented, and IME composition (isComposing or keyCode 229)
 * - Never hijacks events originating from or targeted at iframes
 * - Allowed from ordinary application inputs when not composing
 */
export function isCommandPaletteShortcut(e: KeyboardEvent): boolean {
  if (e.defaultPrevented) return false;
  if (e.repeat) return false;
  if (e.isComposing || e.keyCode === 229) return false;

  if (e.key?.toLowerCase() !== "k") return false;

  // Alt or ctrl+meta combos are rejected
  if (e.altKey) return false;
  const isCtrl = Boolean(e.ctrlKey);
  const isMeta = Boolean(e.metaKey);
  if (!((isCtrl || isMeta) && !(isCtrl && isMeta))) return false;

  // Never hijack iframe events
  const target = (e.target || (typeof document !== "undefined" ? document.activeElement : null)) as HTMLElement | null;
  if (target && isIframeElement(target)) return false;

  return true;
}

export function useCommandShortcut(onToggle: () => void, enabled = true): void {
  useEffect(() => {
    if (!enabled) return;

    const handleKeyDown = (e: KeyboardEvent) => {
      if (isCommandPaletteShortcut(e)) {
        e.preventDefault();
        onToggle();
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [onToggle, enabled]);
}
