/**
 * Saraswati Visual Design Tokens
 *
 * Strict color palette and font definition per SPECS.md and task requirements.
 * Note: `correct` (#9ece6a) and `incorrect` (#f7768e) are RESERVED exclusively
 * for right/wrong answer feedback and are NOT used for generic UI status.
 */
export const TOKENS = {
  colors: {
    background: "#1a1b26",
    foreground: "#c0caf5",
    accent: "#ff9e64",
    correct: "#9ece6a",
    incorrect: "#f7768e",
  },
  fontFamily: {
    computerModern: '"CMU Serif", serif',
    computerModernMono: '"CMU Typewriter Text", monospace',
  },
} as const;

export type TokenColor = keyof typeof TOKENS.colors;
