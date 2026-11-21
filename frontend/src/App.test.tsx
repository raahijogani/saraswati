import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";
import React, { useState } from "react";
import App from "./App";
import { TOKENS } from "./tokens";
import {
  generateHintLabels,
  DEFAULT_HINT_ALPHABET,
  useFocusRegistry,
  HintOverlay,
} from "./keyboard";

// Polyfill ResizeObserver and scrollIntoView for jsdom
if (typeof window !== "undefined" && !window.ResizeObserver) {
  window.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}
if (typeof Element !== "undefined" && !Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => {};
}

describe("Saraswati Minimal Desktop Shell & Visual Tokens", () => {
  it("renders startup layout placeholders", () => {
    render(<App />);

    // Left: Lesson plans placeholder
    const lessonHeading = screen.getByRole("heading", { name: /lesson plans/i });
    expect(lessonHeading).toBeInTheDocument();
    expect(screen.getByText(/no lesson plans yet/i)).toBeInTheDocument();

    // Center: Knowledge graph placeholder
    const graphHeading = screen.getByRole("heading", { name: /knowledge graph/i });
    expect(graphHeading).toBeInTheDocument();
    expect(screen.getByText(/knowledge graph overview is empty/i)).toBeInTheDocument();

    // Bottom: learning request input with label
    const requestLabel = screen.getByLabelText(/lesson plan request/i);
    expect(requestLabel).toBeInTheDocument();

    // Bottom: document upload placeholder with label
    const uploadLabel = screen.getByLabelText(/upload supporting documents/i);
    expect(uploadLabel).toBeInTheDocument();
  });

  it("verifies design tokens comply with SPECS palette", () => {
    expect(TOKENS.colors.background).toBe("#1a1b26");
    expect(TOKENS.colors.foreground).toBe("#c0caf5");
    expect(TOKENS.colors.accent).toBe("#ff9e64");
    expect(TOKENS.colors.correct).toBe("#9ece6a");
    expect(TOKENS.colors.incorrect).toBe("#f7768e");
    expect(TOKENS.fontFamily.computerModern).toContain("CMU Serif");
  });

  it("ensures green and red are reserved and not used for generic shell elements", () => {
    const { container } = render(<App />);
    const html = container.innerHTML;

    // Ensure correct (#9ece6a) and incorrect (#f7768e) are not used in startup shell
    expect(html).not.toContain("#9ece6a");
    expect(html).not.toContain("#f7768e");
    expect(html).not.toContain("text-correct");
    expect(html).not.toContain("bg-correct");
    expect(html).not.toContain("text-incorrect");
    expect(html).not.toContain("bg-incorrect");
  });
});

describe("Vim-style Focus Navigation & Panels (h/l and j/k)", () => {
  it("navigates across visible panels using h and l with visible accent focus", () => {
    const { container } = render(<App />);

    const lessonPanel = container.querySelector('[data-focus-panel="lesson-plans"]') as HTMLElement;
    const graphPanel = container.querySelector('[data-focus-panel="knowledge-graph"]') as HTMLElement;
    const inputsPanel = container.querySelector('[data-focus-panel="learning-inputs"]') as HTMLElement;

    expect(lessonPanel).toHaveAttribute("tabindex", "0");
    expect(graphPanel).toHaveAttribute("tabindex", "0");
    expect(inputsPanel).toHaveAttribute("tabindex", "0");

    // All panels should have accent ring focus styles
    expect(lessonPanel.className).toContain("focus:ring-accent");
    expect(graphPanel.className).toContain("focus:ring-accent");
    expect(inputsPanel.className).toContain("focus:ring-accent");

    // 1. Initial 'l' moves focus to the first panel
    fireEvent.keyDown(window, { key: "l" });
    expect(document.activeElement).toBe(lessonPanel);

    // 2. Next 'l' moves focus to second panel
    fireEvent.keyDown(window, { key: "l" });
    expect(document.activeElement).toBe(graphPanel);

    // 3. Next 'l' moves focus to third panel
    fireEvent.keyDown(window, { key: "l" });
    expect(document.activeElement).toBe(inputsPanel);

    // 4. Wrapping: next 'l' wraps back to first panel
    fireEvent.keyDown(window, { key: "l" });
    expect(document.activeElement).toBe(lessonPanel);

    // 5. 'h' moves backwards across panels (wraps to inputsPanel)
    fireEvent.keyDown(window, { key: "h" });
    expect(document.activeElement).toBe(inputsPanel);

    // 6. Next 'h' moves back to graphPanel
    fireEvent.keyDown(window, { key: "h" });
    expect(document.activeElement).toBe(graphPanel);

    // 7. Next 'h' moves back to lessonPanel
    fireEvent.keyDown(window, { key: "h" });
    expect(document.activeElement).toBe(lessonPanel);
  });

  it("navigates among eligible targets within a panel using j and k", () => {
    const { container } = render(<App />);

    const lessonPanel = container.querySelector('[data-focus-panel="lesson-plans"]') as HTMLElement;
    const lessonTarget = container.querySelector('[data-focus-target="lesson-plans-placeholder"]') as HTMLElement;

    // Focus lessonPanel
    act(() => {
      lessonPanel.focus();
    });
    expect(document.activeElement).toBe(lessonPanel);

    // Press 'j' to navigate into eligible target within panel
    fireEvent.keyDown(window, { key: "j" });
    expect(document.activeElement).toBe(lessonTarget);

    // Press 'k' to cycle back or stay within eligible target
    fireEvent.keyDown(window, { key: "k" });
    expect(document.activeElement).toBe(lessonTarget);

    // Navigate to knowledge graph panel via 'l'
    fireEvent.keyDown(window, { key: "l" });
    const graphPanel = container.querySelector('[data-focus-panel="knowledge-graph"]') as HTMLElement;
    expect(document.activeElement).toBe(graphPanel);

    // Press 'j' inside knowledge graph panel
    const graphTarget = container.querySelector('[data-focus-target="knowledge-graph-canvas"]') as HTMLElement;
    fireEvent.keyDown(window, { key: "j" });
    expect(document.activeElement).toBe(graphTarget);
  });

  it("handles multi-target panels cycling with j and k", () => {
    function MultiTargetPanel() {
      const { hints, typedQuery, announcement, isHintMode } = useFocusRegistry();
      return (
        <div data-focus-panel="multi" tabIndex={0}>
          <HintOverlay hints={hints} typedQuery={typedQuery} announcement={announcement} isHintMode={isHintMode} />
          <button data-focus-target="target-1">Target 1</button>
          <button data-focus-target="target-2">Target 2</button>
          <button data-focus-target="target-3">Target 3</button>
        </div>
      );
    }

    const { getByText } = render(<MultiTargetPanel />);
    const t1 = getByText("Target 1");
    const t2 = getByText("Target 2");
    const t3 = getByText("Target 3");

    act(() => {
      t1.focus();
    });
    expect(document.activeElement).toBe(t1);

    // j moves to t2
    fireEvent.keyDown(window, { key: "j" });
    expect(document.activeElement).toBe(t2);

    // j moves to t3
    fireEvent.keyDown(window, { key: "j" });
    expect(document.activeElement).toBe(t3);

    // j wraps to t1
    fireEvent.keyDown(window, { key: "j" });
    expect(document.activeElement).toBe(t1);

    // k wraps backward to t3
    fireEvent.keyDown(window, { key: "k" });
    expect(document.activeElement).toBe(t3);

    // k moves backward to t2
    fireEvent.keyDown(window, { key: "k" });
    expect(document.activeElement).toBe(t2);
  });
});

describe("Hint Mode (enter, cancel, jump, Escape preservation)", () => {
  it("enters hint mode with 'f', displays badges, announces via screen reader, and cancels with Escape restoring prior focus", () => {
    const { container } = render(<App />);

    const lessonTarget = container.querySelector('[data-focus-target="lesson-plans-placeholder"]') as HTMLElement;
    act(() => {
      lessonTarget.focus();
    });
    expect(document.activeElement).toBe(lessonTarget);

    // Press 'f' to enter hint mode
    fireEvent.keyDown(window, { key: "f" });

    // Live announcement for entering hints
    const liveRegion = screen.getByRole("status", { name: "" });
    expect(liveRegion).toHaveTextContent(/hint mode activated/i);

    // Badges must be rendered for visible enabled targets
    const badgeA = screen.getByTestId("hint-badge-a");
    const badgeS = screen.getByTestId("hint-badge-s");
    expect(badgeA).toBeInTheDocument();
    expect(badgeS).toBeInTheDocument();

    // Verify badges use approved colors, no shadows outside palette, and no forbidden green/red
    expect(badgeA.style.backgroundColor).toBe("rgb(26, 27, 38)"); // #1a1b26
    expect(badgeA.style.color).toBe("rgb(255, 158, 100)"); // #ff9e64
    expect(badgeA.className).not.toContain("shadow");
    expect(badgeS.className).not.toContain("shadow");
    expect(badgeA.innerHTML).not.toContain("#9ece6a");
    expect(badgeA.innerHTML).not.toContain("#f7768e");

    // Press Escape to cancel hint mode
    fireEvent.keyDown(window, { key: "Escape" });

    // Badges should be removed
    expect(screen.queryByTestId("hint-badge-a")).not.toBeInTheDocument();
    expect(liveRegion).toHaveTextContent(/hint mode cancelled/i);

    // Focus restored to prior focused element
    expect(document.activeElement).toBe(lessonTarget);
  });

  it("jumps focus on typing hint label, and subsequent Escape does not unexpectedly move focus", () => {
    const { container } = render(<App />);

    const lessonTarget = container.querySelector('[data-focus-target="lesson-plans-placeholder"]') as HTMLElement;
    const graphTarget = container.querySelector('[data-focus-target="knowledge-graph-canvas"]') as HTMLElement;

    act(() => {
      lessonTarget.focus();
    });
    expect(document.activeElement).toBe(lessonTarget);

    // Enter hint mode
    fireEvent.keyDown(window, { key: "f" });
    expect(screen.getByTestId("hint-badge-s")).toHaveAttribute("data-hint-label", "s");

    // Type 's' to jump to knowledge-graph-canvas
    fireEvent.keyDown(window, { key: "s" });

    // Focus should now be jumped to graphTarget
    expect(document.activeElement).toBe(graphTarget);

    // Hint overlay is closed
    expect(screen.queryByTestId("hint-badge-s")).not.toBeInTheDocument();
    const liveRegion = screen.getByRole("status", { name: "" });
    expect(liveRegion).toHaveTextContent(/focus jumped to s/i);

    // Press Escape AFTER jump: must NOT unexpectedly move focus back to lessonTarget
    fireEvent.keyDown(window, { key: "Escape" });
    expect(document.activeElement).toBe(graphTarget);
  });
});

describe("Deterministic Collision-Free Labels for >Alphabet Targets", () => {
  it("generates uniform-length, prefix-free labels for any target count", () => {
    // 1. Target count <= alphabet size (9) -> all length 1
    const labels9 = generateHintLabels(9);
    expect(labels9).toEqual(["a", "s", "d", "f", "g", "h", "j", "k", "l"]);
    expect(new Set(labels9).size).toBe(9);

    // 2. Target count = 15 (> 9) -> all uniform length 2
    const labels15 = generateHintLabels(15);
    expect(labels15.length).toBe(15);
    expect(new Set(labels15).size).toBe(15);
    labels15.forEach((label) => {
      expect(label.length).toBe(2);
      expect(DEFAULT_HINT_ALPHABET).toContain(label[0]);
      expect(DEFAULT_HINT_ALPHABET).toContain(label[1]);
    });

    // Check that no label is a prefix of any other label
    for (let i = 0; i < labels15.length; i++) {
      for (let j = 0; j < labels15.length; j++) {
        if (i !== j) {
          expect(labels15[j].startsWith(labels15[i])).toBe(false);
        }
      }
    }

    // 3. Target count = 85 (> 81) -> all uniform length 3
    const labels85 = generateHintLabels(85);
    expect(labels85.length).toBe(85);
    expect(new Set(labels85).size).toBe(85);
    labels85.forEach((label) => {
      expect(label.length).toBe(3);
    });

    // Empty count returns empty array
    expect(generateHintLabels(0)).toEqual([]);
    expect(generateHintLabels(-5)).toEqual([]);
  });

  it("validates alphabet configuration and prevents infinite loops with RangeError", () => {
    // Single-symbol alphabet with count 2 throws RangeError without hanging
    expect(() => generateHintLabels(2, ["a"])).toThrow(RangeError);

    // Duplicate symbols throw RangeError without hanging
    expect(() => generateHintLabels(2, ["a", "a"])).toThrow(RangeError);
    expect(() => generateHintLabels(1, ["a", "a"])).toThrow(RangeError);

    // Invalid non-lowercase or multi-char symbols throw RangeError
    expect(() => generateHintLabels(2, ["A", "B"])).toThrow(RangeError);
    expect(() => generateHintLabels(2, ["ab", "cd"])).toThrow(RangeError);

    // Nonempty unique single lowercase characters work normally
    const customLabels = generateHintLabels(4, ["x", "y"]);
    expect(customLabels).toEqual(["xx", "xy", "yx", "yy"]);

    // Preserves single-symbol alphabet with count 1
    expect(generateHintLabels(1, ["a"])).toEqual(["a"]);

    // Preserves normal default/asdfghjkl behavior and empty-count result
    expect(generateHintLabels(9)).toEqual(["a", "s", "d", "f", "g", "h", "j", "k", "l"]);
    expect(generateHintLabels(0)).toEqual([]);
    expect(generateHintLabels(0, ["a"])).toEqual([]);
    expect(generateHintLabels(-3, ["a"])).toEqual([]);
  });

  it("supports multi-character typed hint jump in DOM", () => {
    function ManyTargetsPanel() {
      const { hints, typedQuery, announcement, isHintMode } = useFocusRegistry();
      // Generate 12 targets (> 9)
      const items = Array.from({ length: 12 }, (_, i) => `item-${i + 1}`);

      return (
        <div data-focus-panel="panel-many" tabIndex={0}>
          <HintOverlay hints={hints} typedQuery={typedQuery} announcement={announcement} isHintMode={isHintMode} />
          {items.map((id) => (
            <button key={id} data-focus-target={id}>
              {id}
            </button>
          ))}
        </div>
      );
    }

    const { getByText } = render(<ManyTargetsPanel />);
    const item10 = getByText("item-10"); // Index 9 -> label 'sa'

    // Enter hint mode
    fireEvent.keyDown(window, { key: "f" });

    // Badges should have 2-character labels (e.g. 'aa', 'as', ..., 'sa', 'ss', 'sd')
    expect(screen.getByTestId("hint-badge-aa")).toBeInTheDocument();
    expect(screen.getByTestId("hint-badge-sa")).toBeInTheDocument();

    // Type first character 's' (prefix match)
    fireEvent.keyDown(window, { key: "s" });
    // item-10 is not focused yet (waiting for second char)
    expect(document.activeElement).not.toBe(item10);

    // Type second character 'a' -> exact match for 'sa'
    fireEvent.keyDown(window, { key: "a" });
    expect(document.activeElement).toBe(item10);
    expect(screen.queryByTestId("hint-badge-sa")).not.toBeInTheDocument();
  });
});

describe("Filtering Hidden, Disabled and Inert Targets", () => {
  it("filters out disabled input in App", () => {
    const { container } = render(<App />);

    const disabledInput = container.querySelector('[data-focus-target="document-upload-input"]') as HTMLInputElement;
    expect(disabledInput).toBeDisabled();

    // Enter hint mode
    fireEvent.keyDown(window, { key: "f" });

    // There should be only 3 hints (lesson-plans-placeholder, knowledge-graph-canvas, learning-request-input)
    // The disabled input must NOT have a hint
    const badges = screen.getAllByTestId(/^hint-badge-/);
    expect(badges.length).toBe(3);
    const labels = badges.map((b) => b.getAttribute("data-hint-label"));
    expect(labels).toEqual(["a", "s", "d"]);
  });

  it("filters hidden, aria-hidden, and inert targets", () => {
    function FilterTestComponent() {
      const { hints, typedQuery, announcement, isHintMode } = useFocusRegistry();
      return (
        <div data-focus-panel="filter-panel" tabIndex={0}>
          <HintOverlay hints={hints} typedQuery={typedQuery} announcement={announcement} isHintMode={isHintMode} />
          <button data-focus-target="visible-1">Visible 1</button>
          <button data-focus-target="hidden-1" hidden>Hidden 1</button>
          <button data-focus-target="hidden-2" style={{ display: "none" }}>Hidden 2</button>
          <button data-focus-target="hidden-3" aria-hidden="true">Hidden 3</button>
          <button data-focus-target="disabled-1" disabled>Disabled 1</button>
          <button
            data-focus-target="inert-1"
            ref={(el) => {
              if (el) el.setAttribute("inert", "");
            }}
          >
            Inert 1
          </button>
          <button data-focus-target="visible-2">Visible 2</button>
        </div>
      );
    }

    render(<FilterTestComponent />);

    fireEvent.keyDown(window, { key: "f" });

    // Only visible-1 and visible-2 should be eligible
    const badges = screen.getAllByTestId(/^hint-badge-/);
    expect(badges.length).toBe(2);
    expect(badges[0]).toHaveAttribute("data-hint-label", "a");
    expect(badges[1]).toHaveAttribute("data-hint-label", "s");
  });
});

describe("Bypass and Safety Rules (Editable, Modifiers, IME, Repeat, Iframe)", () => {
  it("never intercepts ordinary typing when focus is inside input/textarea/select/contenteditable", () => {
    const { container } = render(<App />);

    const requestInput = container.querySelector("#learning-request") as HTMLInputElement;
    act(() => {
      requestInput.focus();
    });
    expect(document.activeElement).toBe(requestInput);

    // Typing 'h', 'l', 'j', 'k', 'f' inside input must NOT trigger focus navigation or hint mode
    fireEvent.keyDown(requestInput, { key: "h" });
    expect(document.activeElement).toBe(requestInput);

    fireEvent.keyDown(requestInput, { key: "l" });
    expect(document.activeElement).toBe(requestInput);

    fireEvent.keyDown(requestInput, { key: "j" });
    expect(document.activeElement).toBe(requestInput);

    fireEvent.keyDown(requestInput, { key: "k" });
    expect(document.activeElement).toBe(requestInput);

    fireEvent.keyDown(requestInput, { key: "f" });
    expect(screen.queryByTestId("hint-badge-a")).not.toBeInTheDocument();
  });

  it("bypasses typing inside contenteditable elements", () => {
    function ContentEditableTest() {
      const { hints, typedQuery, announcement, isHintMode } = useFocusRegistry();
      return (
        <div data-focus-panel="ce-panel" tabIndex={0}>
          <HintOverlay hints={hints} typedQuery={typedQuery} announcement={announcement} isHintMode={isHintMode} />
          <button data-focus-target="btn">Button</button>
          <div
            data-testid="ce-editor"
            contentEditable
            tabIndex={0}
            suppressContentEditableWarning
          >
            Type here
          </div>
        </div>
      );
    }

    const { getByTestId } = render(<ContentEditableTest />);
    const editor = getByTestId("ce-editor");
    act(() => {
      editor.focus();
    });

    fireEvent.keyDown(editor, { key: "f" });
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();

    fireEvent.keyDown(editor, { key: "l" });
    expect(document.activeElement).toBe(editor);
  });

  it("bypasses modifier shortcuts (Ctrl, Alt, Meta)", () => {
    render(<App />);

    // Ctrl+f, Alt+f, Meta+f should NOT activate hint mode
    fireEvent.keyDown(window, { key: "f", ctrlKey: true });
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();

    fireEvent.keyDown(window, { key: "f", altKey: true });
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();

    fireEvent.keyDown(window, { key: "f", metaKey: true });
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();
  });

  it("bypasses IME composition and defaultPrevented events", () => {
    render(<App />);

    // IME composition
    fireEvent.keyDown(window, { key: "f", isComposing: true });
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();

    // Already defaultPrevented
    const event = new KeyboardEvent("keydown", { key: "f", cancelable: true });
    event.preventDefault();
    window.dispatchEvent(event);
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();
  });

  it("ignores repeat keydown for entering hint mode", () => {
    render(<App />);

    fireEvent.keyDown(window, { key: "f", repeat: true });
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();
  });

  it("does not access iframe contents or trap iframe keys", () => {
    function IframeTest() {
      const { hints, typedQuery, announcement, isHintMode } = useFocusRegistry();
      return (
        <div data-focus-panel="iframe-panel" tabIndex={0}>
          <HintOverlay hints={hints} typedQuery={typedQuery} announcement={announcement} isHintMode={isHintMode} />
          <iframe title="editor-frame" data-testid="iframe" />
        </div>
      );
    }

    const { getByTestId } = render(<IframeTest />);
    const iframe = getByTestId("iframe");

    // Firing keydown directly on iframe should be safely bypassed without accessing contentDocument
    fireEvent.keyDown(iframe, { key: "f" });
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();
  });
});

describe("Target Disappearance, Empty Registry, and Lifecycle Cleanup", () => {
  it("maintains focus on active panel when focused target disappears from DOM", async () => {
    function DynamicTargetComponent() {
      const [showTarget, setShowTarget] = useState(true);
      const { hints, typedQuery, announcement, isHintMode } = useFocusRegistry();

      return (
        <div data-focus-panel="dyn-panel" tabIndex={0} data-testid="panel">
          <HintOverlay hints={hints} typedQuery={typedQuery} announcement={announcement} isHintMode={isHintMode} />
          {showTarget ? (
            <button
              data-focus-target="dyn-target"
              data-testid="target"
              onClick={() => setShowTarget(false)}
            >
              Remove me
            </button>
          ) : (
            <div>Target removed</div>
          )}
        </div>
      );
    }

    const { getByTestId } = render(<DynamicTargetComponent />);
    const panel = getByTestId("panel");
    const target = getByTestId("target");

    act(() => {
      target.focus();
    });
    expect(document.activeElement).toBe(target);

    // Click target to remove it from DOM
    act(() => {
      target.click();
    });

    // Wait for microtask tick where focusout checks activeElement
    await new Promise((r) => setTimeout(r, 10));

    // Focus must fall back to the containing panel rather than document.body
    expect(document.activeElement).toBe(panel);
  });

  it("cancels stale hint match without focusing detached or disabled targets, restoring eligible prior focus", () => {
    function DynamicHintComponent() {
      const [disabled, setDisabled] = useState(false);
      const [removed, setRemoved] = useState(false);
      const { hints, typedQuery, announcement, isHintMode } = useFocusRegistry();

      return (
        <div data-focus-panel="dynamic-hints-panel" tabIndex={0} data-testid="panel">
          <HintOverlay hints={hints} typedQuery={typedQuery} announcement={announcement} isHintMode={isHintMode} />
          <button data-focus-target="prior-target" data-testid="prior-btn">Prior Target</button>
          {!removed && (
            <button
              data-focus-target="target-to-remove"
              data-testid="remove-btn"
              onClick={() => setRemoved(true)}
            >
              Target to Remove
            </button>
          )}
          <button
            data-focus-target="target-to-disable"
            data-testid="disable-btn"
            disabled={disabled}
            onClick={() => setDisabled(true)}
          >
            Target to Disable
          </button>
        </div>
      );
    }

    const { getByTestId } = render(<DynamicHintComponent />);
    const priorBtn = getByTestId("prior-btn");
    const removeBtn = getByTestId("remove-btn");
    const disableBtn = getByTestId("disable-btn");

    // 1. Dynamic target disappearance test
    act(() => {
      priorBtn.focus();
    });
    expect(document.activeElement).toBe(priorBtn);

    fireEvent.keyDown(window, { key: "f" });
    expect(screen.getByTestId("hint-badge-s")).toBeInTheDocument(); // remove-btn has label 's'

    // Dynamically remove the target from the DOM
    act(() => {
      removeBtn.click();
    });
    expect(screen.queryByTestId("remove-btn")).not.toBeInTheDocument();

    // Attempt to jump to stale detached target by typing 's'
    fireEvent.keyDown(window, { key: "s" });

    // Stale target must not be focused, hint mode cancelled, prior focus restored
    expect(document.activeElement).toBe(priorBtn);
    expect(screen.queryByTestId("hint-badge-s")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/hint mode cancelled/i);

    // 2. Dynamic target disable test
    fireEvent.keyDown(window, { key: "f" });
    // With removeBtn gone, disableBtn now gets label 's'
    expect(screen.getByTestId("hint-badge-s")).toBeInTheDocument();

    // Dynamically disable the target
    act(() => {
      disableBtn.click();
    });
    expect(disableBtn).toBeDisabled();

    // Attempt to jump to now-disabled target by typing 's'
    fireEvent.keyDown(window, { key: "s" });

    // Disabled target must not be focused, hint mode cancelled, prior focus restored
    expect(document.activeElement).toBe(priorBtn);
    expect(screen.queryByTestId("hint-badge-s")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/hint mode cancelled/i);
  });

  it("handles empty registry gracefully without errors", () => {
    function EmptyComponent() {
      useFocusRegistry();
      return <div>Empty shell</div>;
    }

    render(<EmptyComponent />);

    // None of these should throw or crash
    expect(() => {
      fireEvent.keyDown(window, { key: "h" });
      fireEvent.keyDown(window, { key: "l" });
      fireEvent.keyDown(window, { key: "j" });
      fireEvent.keyDown(window, { key: "k" });
      fireEvent.keyDown(window, { key: "f" });
    }).not.toThrow();
  });

  it("removes all event listeners on unmount (no global leaked state)", () => {
    const addEventListenerSpy = vi.spyOn(window, "addEventListener");
    const removeEventListenerSpy = vi.spyOn(window, "removeEventListener");

    const { unmount } = render(<App />);

    expect(addEventListenerSpy).toHaveBeenCalledWith("keydown", expect.any(Function));

    unmount();

    expect(removeEventListenerSpy).toHaveBeenCalledWith("keydown", expect.any(Function));

    addEventListenerSpy.mockRestore();
    removeEventListenerSpy.mockRestore();
  });
});

describe("Command Palette Whole-App Integration", () => {
  it("opens command palette with Ctrl+K even from readonly request input and focuses search", async () => {
    const { container } = render(<App />);

    const requestInput = container.querySelector("#learning-request") as HTMLInputElement;
    expect(requestInput).toBeInTheDocument();
    expect(requestInput).toHaveAttribute("readonly");

    act(() => {
      requestInput.focus();
    });
    expect(document.activeElement).toBe(requestInput);

    // Press Ctrl+K from the readonly request input
    act(() => {
      fireEvent.keyDown(requestInput, { key: "k", ctrlKey: true });
    });

    const searchInput = screen.getByRole("combobox", { name: /search commands/i });
    expect(searchInput).toBeInTheDocument();
    expect(document.activeElement).toBe(searchInput);
  });

  it("toggles command palette with Meta+K", async () => {
    render(<App />);

    // Initially closed
    expect(screen.queryByRole("combobox", { name: /search commands/i })).not.toBeInTheDocument();

    // Meta+K opens
    act(() => {
      fireEvent.keyDown(window, { key: "k", metaKey: true });
    });
    expect(screen.getByRole("combobox", { name: /search commands/i })).toBeInTheDocument();

    // Meta+K closes
    act(() => {
      fireEvent.keyDown(window, { key: "k", metaKey: true });
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });
    expect(screen.queryByRole("combobox", { name: /search commands/i })).not.toBeInTheDocument();

    // Meta+K re-opens
    act(() => {
      fireEvent.keyDown(window, { key: "k", metaKey: true });
    });
    expect(screen.getByRole("combobox", { name: /search commands/i })).toBeInTheDocument();
  });

  it("restores exact prior actual target upon Escape cancellation", async () => {
    const { container } = render(<App />);

    const lessonTarget = container.querySelector('[data-focus-target="lesson-plans-placeholder"]') as HTMLElement;
    act(() => {
      lessonTarget.focus();
    });
    expect(document.activeElement).toBe(lessonTarget);

    // Open palette with Ctrl+K
    act(() => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const searchInput = screen.getByRole("combobox", { name: /search commands/i });
    expect(searchInput).toBeInTheDocument();

    // Cancel with Escape
    act(() => {
      fireEvent.keyDown(searchInput, { key: "Escape" });
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });

    expect(screen.queryByRole("combobox", { name: /search commands/i })).not.toBeInTheDocument();
    expect(document.activeElement).toBe(lessonTarget);
  });

  it("focus-plan/graph/request actions close modal and focus actual target without restoration overriding selection", async () => {
    const { container } = render(<App />);

    const requestInput = container.querySelector("#learning-request") as HTMLInputElement;
    const lessonPanel = container.querySelector('[data-focus-panel="lesson-plans"]') as HTMLElement;
    const graphPanel = container.querySelector('[data-focus-panel="knowledge-graph"]') as HTMLElement;

    // Start with request input focused
    act(() => {
      requestInput.focus();
    });
    expect(document.activeElement).toBe(requestInput);

    // 1. Select 'Focus Lesson Plans Panel'
    act(() => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const lessonPlanOption = screen.getByText("Focus Lesson Plans Panel").closest('[role="option"]');
    expect(lessonPlanOption).toBeInTheDocument();
    act(() => {
      if (lessonPlanOption) fireEvent.click(lessonPlanOption);
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });

    expect(screen.queryByRole("combobox", { name: /search commands/i })).not.toBeInTheDocument();
    expect(document.activeElement).toBe(lessonPanel);
    expect(document.activeElement).not.toBe(requestInput);

    // 2. Select 'Focus Knowledge Graph Panel'
    act(() => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const graphOption = screen.getByText("Focus Knowledge Graph Panel").closest('[role="option"]');
    expect(graphOption).toBeInTheDocument();
    act(() => {
      if (graphOption) fireEvent.click(graphOption);
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });

    expect(screen.queryByRole("combobox", { name: /search commands/i })).not.toBeInTheDocument();
    expect(document.activeElement).toBe(graphPanel);

    // 3. Select 'Focus Lesson Plan Request Input'
    act(() => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const requestOption = screen.getByText("Focus Lesson Plan Request Input").closest('[role="option"]');
    expect(requestOption).toBeInTheDocument();
    act(() => {
      if (requestOption) fireEvent.click(requestOption);
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });

    expect(screen.queryByRole("combobox", { name: /search commands/i })).not.toBeInTheDocument();
    expect(document.activeElement).toBe(requestInput);
  });

  it("displays backend-only actions as disabled with honest reasons, and supports filtering and empty state", async () => {
    render(<App />);

    act(() => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });

    // Verify disabled actions with honest reasons
    const createReq = screen.getByText("Create Request").closest('[role="option"]');
    expect(createReq).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText("Backend request service unavailable in initial scaffold")).toBeInTheDocument();

    const selectPlan = screen.getByText("Select Lesson Plan").closest('[role="option"]');
    expect(selectPlan).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText("No lesson plans available")).toBeInTheDocument();

    const currentLesson = screen.getByText("Current Lesson").closest('[role="option"]');
    expect(currentLesson).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText("No active lesson selected")).toBeInTheDocument();

    // Clicking disabled action does nothing (palette stays open)
    act(() => {
      if (createReq) fireEvent.click(createReq);
    });
    expect(screen.getByRole("combobox", { name: /search commands/i })).toBeInTheDocument();

    // Filtering by search term
    const searchInput = screen.getByRole("combobox", { name: /search commands/i });
    act(() => {
      fireEvent.change(searchInput, { target: { value: "knowledge" } });
    });
    expect(screen.getByText("Focus Knowledge Graph Panel")).toBeInTheDocument();
    expect(screen.queryByText("Focus Lesson Plans Panel")).not.toBeInTheDocument();

    // Empty state
    act(() => {
      fireEvent.change(searchInput, { target: { value: "no-matching-command-xyz" } });
    });
    expect(screen.getByText("No commands found.")).toBeInTheDocument();
    expect(screen.queryByText("Focus Knowledge Graph Panel")).not.toBeInTheDocument();
  });

  it("while hints active, shortcut opens dialog, clears hints without focus restore, and Vim keys are not intercepted on dialog non-editable focus", async () => {
    const { container } = render(<App />);

    const lessonTarget = container.querySelector('[data-focus-target="lesson-plans-placeholder"]') as HTMLElement;
    act(() => {
      lessonTarget.focus();
    });
    expect(document.activeElement).toBe(lessonTarget);

    // Enter hint mode with 'f'
    fireEvent.keyDown(window, { key: "f" });
    expect(screen.getByTestId("hint-badge-a")).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "" })).toHaveTextContent(/hint mode activated/i);

    // Open palette with Ctrl+K while hints active
    act(() => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });

    // Hints should be cleared immediately
    expect(screen.queryByTestId("hint-badge-a")).not.toBeInTheDocument();

    // Search input should be opened and focused directly
    const searchInput = screen.getByRole("combobox", { name: /search commands/i });
    expect(searchInput).toBeInTheDocument();
    expect(document.activeElement).toBe(searchInput);

    // Focus a non-editable element in the dialog, e.g. the listbox
    const listbox = screen.getByRole("listbox");
    act(() => {
      listbox.focus();
    });
    expect(document.activeElement).toBe(listbox);

    // Press Vim navigation keys on non-editable dialog element
    fireEvent.keyDown(listbox, { key: "h" });
    fireEvent.keyDown(listbox, { key: "l" });
    fireEvent.keyDown(listbox, { key: "j" });
    fireEvent.keyDown(listbox, { key: "k" });
    fireEvent.keyDown(listbox, { key: "f" });

    // Focus registry should NOT intercept: hint badges not triggered
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();
    // Active element still on dialog element, not moved to background panels
    expect(document.activeElement).toBe(listbox);
  });

  it("allows typing f, h, j, k, l normally into search input without triggering Vim actions", async () => {
    render(<App />);

    act(() => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });

    const searchInput = screen.getByRole("combobox", { name: /search commands/i }) as HTMLInputElement;
    expect(searchInput).toBeInTheDocument();
    expect(document.activeElement).toBe(searchInput);

    // Typing keys 'f', 'h', 'j', 'k', 'l' on the input
    act(() => {
      fireEvent.keyDown(searchInput, { key: "f" });
      fireEvent.change(searchInput, { target: { value: "f" } });
    });
    // Hint mode must not activate
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();
    expect(searchInput.value).toBe("f");

    act(() => {
      fireEvent.keyDown(searchInput, { key: "h" });
      fireEvent.change(searchInput, { target: { value: "fh" } });
    });
    expect(searchInput.value).toBe("fh");

    act(() => {
      fireEvent.keyDown(searchInput, { key: "j" });
      fireEvent.change(searchInput, { target: { value: "fhj" } });
    });
    expect(searchInput.value).toBe("fhj");

    act(() => {
      fireEvent.keyDown(searchInput, { key: "k" });
      fireEvent.change(searchInput, { target: { value: "fhjk" } });
    });
    expect(searchInput.value).toBe("fhjk");

    act(() => {
      fireEvent.keyDown(searchInput, { key: "l" });
      fireEvent.change(searchInput, { target: { value: "fhjkl" } });
    });
    expect(searchInput.value).toBe("fhjkl");
    expect(screen.queryByTestId(/^hint-badge-/)).not.toBeInTheDocument();
  });

  it("keeps Tab and Shift-Tab inside Radix dialog, then restores prior focus on close", async () => {
    const { container } = render(<App />);

    const lessonTarget = container.querySelector('[data-focus-target="lesson-plans-placeholder"]') as HTMLElement;
    act(() => {
      lessonTarget.focus();
    });
    expect(document.activeElement).toBe(lessonTarget);

    act(() => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });

    const searchInput = screen.getByRole("combobox", { name: /search commands/i });
    expect(document.activeElement).toBe(searchInput);

    // The search input is the only tabbable item. jsdom has no native Tab
    // traversal: assert Radix prevents escape at BOTH boundaries, not merely
    // that dispatching a synthetic key leaves focus unchanged.
    for (const shiftKey of [false, true]) {
      const tab = new KeyboardEvent("keydown", {
        key: "Tab", shiftKey, bubbles: true, cancelable: true,
      });
      act(() => { searchInput.dispatchEvent(tab); });
      expect(tab.defaultPrevented).toBe(true);
      expect(screen.getByRole("dialog")).toContainElement(document.activeElement as HTMLElement);
      expect(document.activeElement).toBe(searchInput);
    }

    // Close palette with Escape
    act(() => {
      fireEvent.keyDown(document.activeElement || searchInput, { key: "Escape" });
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });

    // Prior focus element restored
    expect(document.activeElement).toBe(lessonTarget);
  });

  it("falls back to header Commands trigger button when prior element is unavailable or disconnected", async () => {
    render(<App />);

    const triggerBtn = screen.getByRole("button", { name: /commands/i });
    expect(triggerBtn).toBeInTheDocument();

    // Ensure document.body is active (no prior focused app element)
    act(() => {
      document.body.focus();
    });

    // Open palette
    act(() => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const searchInput = screen.getByRole("combobox", { name: /search commands/i });
    expect(searchInput).toBeInTheDocument();

    // Cancel with Escape
    act(() => {
      fireEvent.keyDown(searchInput, { key: "Escape" });
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });

    // Stale/missing prior falls back safely to header trigger button
    expect(document.activeElement).toBe(triggerBtn);
  });

  it("executes reliably under React.StrictMode with selected action running exactly once", async () => {
    const { container } = render(
      <React.StrictMode>
        <App />
      </React.StrictMode>
    );

    const lessonPanel = container.querySelector('[data-focus-panel="lesson-plans"]') as HTMLElement;
    const requestInput = container.querySelector("#learning-request") as HTMLInputElement;
    const panelFocus = vi.spyOn(lessonPanel, "focus");

    act(() => {
      requestInput.focus();
    });
    expect(document.activeElement).toBe(requestInput);

    // Open via Ctrl+K under StrictMode
    act(() => {
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    });
    const searchInput = screen.getByRole("combobox", { name: /search commands/i });
    expect(searchInput).toBeInTheDocument();
    expect(document.activeElement).toBe(searchInput);

    // Select Focus Lesson Plans Panel
    const option = screen.getByText("Focus Lesson Plans Panel").closest('[role="option"]');
    act(() => {
      if (option) fireEvent.click(option);
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });

    // Dialog closed and the selected action ran exactly once under StrictMode.
    expect(screen.queryByRole("combobox", { name: /search commands/i })).not.toBeInTheDocument();
    expect(document.activeElement).toBe(lessonPanel);
    expect(panelFocus).toHaveBeenCalledTimes(1);
    panelFocus.mockRestore();
  });
});
