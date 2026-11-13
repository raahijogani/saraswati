import React from "react";
import type { HintItem } from "./types";

export interface HintOverlayProps {
  hints: HintItem[];
  typedQuery: string;
  announcement: string;
  isHintMode: boolean;
}

/**
 * Screen-reader live region and local hint overlay badges.
 * Strictly adheres to approved palette (#1a1b26 background, #c0caf5 foreground, #ff9e64 accent).
 * Green and red are never used here.
 */
export const HintOverlay: React.FC<HintOverlayProps> = ({
  hints,
  typedQuery,
  announcement,
  isHintMode,
}) => {
  return (
    <>
      {/* Screen-reader live region */}
      <div
        role="status"
        aria-live="polite"
        aria-atomic="true"
        className="sr-only"
        style={{
          position: "absolute",
          width: "1px",
          height: "1px",
          padding: 0,
          margin: "-1px",
          overflow: "hidden",
          clip: "rect(0, 0, 0, 0)",
          whiteSpace: "nowrap",
          borderWidth: 0,
        }}
      >
        {announcement}
      </div>

      {/* Visual hint overlays when hint mode is active */}
      {isHintMode && hints.length > 0 && (
        <div
          data-testid="hint-overlay-container"
          aria-hidden="true"
          className="pointer-events-none fixed inset-0 z-50 overflow-hidden font-mono"
        >
          {hints.map((hint) => {
            const isMatch = hint.label.startsWith(typedQuery);
            if (!isMatch && typedQuery.length > 0) {
              return null;
            }

            const matchedPart = hint.label.slice(0, typedQuery.length);
            const remainingPart = hint.label.slice(typedQuery.length);

            const top = Math.max(0, hint.rect.top);
            const left = Math.max(0, hint.rect.left);

            return (
              <span
                key={hint.id}
                data-testid={`hint-badge-${hint.label}`}
                data-hint-label={hint.label}
                style={{
                  position: "fixed",
                  top: `${top}px`,
                  left: `${left}px`,
                  backgroundColor: "#1a1b26",
                  color: "#ff9e64",
                  borderColor: "#ff9e64",
                  fontFamily: '"CMU Typewriter Text", monospace',
                }}
                className="inline-flex items-center justify-center rounded border px-1.5 py-0.5 text-[11px] font-bold tracking-wider select-none"
              >
                {matchedPart && (
                  <span className="text-foreground underline underline-offset-2">
                    {matchedPart}
                  </span>
                )}
                <span>{remainingPart}</span>
              </span>
            );
          })}
        </div>
      )}
    </>
  );
};
