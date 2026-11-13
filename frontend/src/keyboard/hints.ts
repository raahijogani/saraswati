export const DEFAULT_HINT_ALPHABET = [
  "a",
  "s",
  "d",
  "f",
  "g",
  "h",
  "j",
  "k",
  "l",
] as const;

/**
 * Generates deterministic, collision-free, and prefix-free hint labels.
 * When the number of targets exceeds the alphabet size, uniform-length labels
 * are used so that no label is a prefix of any other label.
 */
export function generateHintLabels(
  count: number,
  alphabet: readonly string[] = DEFAULT_HINT_ALPHABET,
): string[] {
  if (count <= 0) {
    return [];
  }

  if (!alphabet || alphabet.length === 0) {
    throw new RangeError("Invalid hint alphabet: alphabet must not be empty.");
  }

  for (const char of alphabet) {
    if (typeof char !== "string" || char.length !== 1 || !/^[a-z]$/.test(char)) {
      throw new RangeError(
        "Invalid hint alphabet: must consist of single lowercase characters [a-z].",
      );
    }
  }

  const unique = new Set(alphabet);
  if (unique.size !== alphabet.length) {
    throw new RangeError("Invalid hint alphabet: characters must be unique.");
  }

  const base = alphabet.length;

  if (count > 1 && base < 2) {
    throw new RangeError(
      "Invalid hint alphabet: alphabet base must be at least 2 for multiple targets.",
    );
  }

  // Determine uniform length L such that base^L >= count
  let length = 1;
  let capacity = base;
  while (capacity < count) {
    length++;
    capacity *= base;
  }

  const labels: string[] = [];
  for (let i = 0; i < count; i++) {
    let num = i;
    const chars: string[] = [];
    for (let pos = length - 1; pos >= 0; pos--) {
      const divisor = Math.pow(base, pos);
      const digit = Math.floor(num / divisor) % base;
      chars.push(alphabet[digit]);
      num = num % divisor;
    }
    labels.push(chars.join(""));
  }

  return labels;
}

/**
 * Safely calculates bounding client rect of an element.
 */
export function calculateTargetRect(element: HTMLElement): DOMRect {
  if (typeof element.getBoundingClientRect === "function") {
    return element.getBoundingClientRect();
  }
  return {
    top: 0,
    left: 0,
    bottom: 0,
    right: 0,
    width: 0,
    height: 0,
    x: 0,
    y: 0,
    toJSON: () => ({}),
  } as DOMRect;
}
