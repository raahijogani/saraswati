import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";
import { useState, useRef } from "react";
import { CommandPalette } from "./CommandPalette";
import { createScaffoldActions } from "./actions";
import { isCommandPaletteShortcut, useCommandShortcut } from "./useCommandShortcut";
import type { CommandAction } from "./types";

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

describe("CommandPalette Component & Accessibility", () => {
  it("renders Radix Dialog.Title, description, labeled search input, and cmdk list when open", () => {
    const handleOpenChange = vi.fn();
    const actions = createScaffoldActions();

    render(
      <CommandPalette
        open={true}
        onOpenChange={handleOpenChange}
        actions={actions}
      />
    );

    // Radix Dialog.Title and Description with screen-reader labels
    const title = screen.getByText("Command Palette");
    expect(title).toBeInTheDocument();
    expect(title.className).toContain("sr-only");

    const description = screen.getByText(/search and execute commands/i);
    expect(description).toBeInTheDocument();
    expect(description.className).toContain("sr-only");

    // Labeled search input
    const searchInput = screen.getByRole("combobox", { name: /search commands/i });
    expect(searchInput).toBeInTheDocument();

    // List and items
    const list = screen.getByRole("listbox");
    expect(list).toBeInTheDocument();
    expect(screen.getByText("Focus Lesson Plans Panel")).toBeInTheDocument();
    expect(screen.getByText("Focus Knowledge Graph Panel")).toBeInTheDocument();
    expect(screen.getByText("Focus Lesson Plan Request Input")).toBeInTheDocument();
  });

  it("strictly complies with design tokens: background/80 overlay, no black/gray or green/red classes", () => {
    const actions = createScaffoldActions();
    const { baseElement } = render(
      <CommandPalette
        open={true}
        onOpenChange={vi.fn()}
        actions={actions}
      />
    );

    const html = baseElement.innerHTML;

    // Overlay has background/80
    expect(html).toContain("bg-background/80");

    // Computer Modern fonts used
    expect(html).toContain("font-serif");

    // No forbidden colors
    expect(html).not.toContain("#9ece6a");
    expect(html).not.toContain("#f7768e");
    expect(html).not.toContain("text-correct");
    expect(html).not.toContain("bg-correct");
    expect(html).not.toContain("text-incorrect");
    expect(html).not.toContain("bg-incorrect");

    // No implicit black/gray shadcn classes
    expect(html).not.toContain("bg-black");
    expect(html).not.toContain("bg-gray-");
    expect(html).not.toContain("bg-slate-");
    expect(html).not.toContain("text-black");
  });

  it("filters actions by typing and shows empty state when nothing matches", () => {
    const actions = createScaffoldActions();
    render(
      <CommandPalette
        open={true}
        onOpenChange={vi.fn()}
        actions={actions}
      />
    );

    const searchInput = screen.getByRole("combobox", { name: /search commands/i });

    // Initial state shows all items
    expect(screen.getByText("Focus Lesson Plans Panel")).toBeInTheDocument();
    expect(screen.getByText("Focus Knowledge Graph Panel")).toBeInTheDocument();

    // Type filter for 'knowledge'
    fireEvent.change(searchInput, { target: { value: "knowledge" } });
    expect(screen.getByText("Focus Knowledge Graph Panel")).toBeInTheDocument();
    expect(screen.queryByText("Focus Lesson Plans Panel")).not.toBeInTheDocument();

    // Type something that doesn't match
    fireEvent.change(searchInput, { target: { value: "xyznonexistent" } });
    expect(screen.getByText(/no commands found/i)).toBeInTheDocument();
    expect(screen.queryByText("Focus Knowledge Graph Panel")).not.toBeInTheDocument();
  });

  it("disables inactive actions with honest reasons and prevents execution", () => {
    const handleAction = vi.fn();
    const actions: CommandAction[] = [
      {
        id: "create-req",
        label: "Create Request",
        disabled: true,
        disabledReason: "Backend request service unavailable in initial scaffold",
        onSelect: handleAction,
      },
      {
        id: "loading-action",
        label: "Loading Item",
        loading: true,
        onSelect: handleAction,
      },
    ];

    render(
      <CommandPalette
        open={true}
        onOpenChange={vi.fn()}
        actions={actions}
      />
    );

    // Honest reason rendered
    expect(screen.getByText("Backend request service unavailable in initial scaffold")).toBeInTheDocument();
    expect(screen.getByText("Loading...")).toBeInTheDocument();

    const disabledItem = screen.getByText("Create Request").closest('[role="option"]');
    expect(disabledItem).toHaveAttribute("aria-disabled", "true");

    // Attempt to click or select disabled item
    if (disabledItem) {
      fireEvent.click(disabledItem);
    }
    expect(handleAction).not.toHaveBeenCalled();
  });

  it("ArrowDown and Enter executes an eligible action exactly once", async () => {
    const handleSelect = vi.fn();
    const onOpenChangeSpy = vi.fn();
    const actions: CommandAction[] = [
      {
        id: "action-1",
        label: "First Action",
        onSelect: handleSelect,
      },
      {
        id: "action-2",
        label: "Second Action",
        onSelect: vi.fn(),
      },
    ];

    function ControlledHost() {
      const [open, setOpen] = useState(true);
      return (
        <CommandPalette
          open={open}
          onOpenChange={(next) => {
            onOpenChangeSpy(next);
            setOpen(next);
          }}
          actions={actions}
        />
      );
    }

    render(<ControlledHost />);

    const searchInput = screen.getByRole("combobox", { name: /search commands/i });

    // ArrowDown moves selection, Enter executes
    act(() => {
      fireEvent.keyDown(searchInput, { key: "ArrowDown" });
      fireEvent.keyDown(searchInput, { key: "Enter" });
    });

    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });

    expect(onOpenChangeSpy).toHaveBeenCalledWith(false);
    expect(handleSelect).toHaveBeenCalledTimes(1);
  });
});

describe("CommandPalette Focus & Interaction Contract", () => {
  it("restores eligible prior focused element on Escape cancellation", async () => {
    function TestHost() {
      const [open, setOpen] = useState(false);
      const priorRef = useRef<HTMLElement | null>(null);
      const triggerRef = useRef<HTMLButtonElement | null>(null);

      const handleOpen = () => {
        priorRef.current = document.activeElement as HTMLElement;
        setOpen(true);
      };

      return (
        <div>
          <button id="prior-button" type="button">Prior Element</button>
          <button id="trigger-button" ref={triggerRef} type="button" onClick={handleOpen}>Open</button>
          <CommandPalette
            open={open}
            onOpenChange={setOpen}
            actions={createScaffoldActions()}
            triggerRef={triggerRef}
            priorElementRef={priorRef}
          />
        </div>
      );
    }

    render(<TestHost />);
    const priorButton = document.getElementById("prior-button") as HTMLElement;
    const triggerButton = document.getElementById("trigger-button") as HTMLElement;

    // Focus prior button and open
    act(() => { priorButton.focus(); });
    expect(document.activeElement).toBe(priorButton);

    act(() => { triggerButton.click(); });
    const searchInput = screen.getByRole("combobox", { name: /search commands/i });
    expect(searchInput).toBeInTheDocument();

    // Escape closes palette and restores prior button
    act(() => {
      fireEvent.keyDown(searchInput, { key: "Escape" });
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });
    expect(document.activeElement).toBe(priorButton);
  });

  it("falls back to trigger button when prior focused target is detached or disabled", async () => {
    function TestHost() {
      const [open, setOpen] = useState(false);
      const [buttonDetached, setButtonDetached] = useState(false);
      const priorRef = useRef<HTMLElement | null>(null);
      const triggerRef = useRef<HTMLButtonElement | null>(null);

      const handleOpen = () => {
        priorRef.current = document.activeElement as HTMLElement;
        setOpen(true);
      };

      return (
        <div>
          {!buttonDetached && <button id="stale-button" type="button">Stale Element</button>}
          <button id="trigger-btn" ref={triggerRef} type="button" onClick={handleOpen}>Trigger</button>
          <button id="detach-btn" type="button" onClick={() => setButtonDetached(true)}>Detach</button>
          <CommandPalette
            open={open}
            onOpenChange={setOpen}
            actions={createScaffoldActions()}
            triggerRef={triggerRef}
            priorElementRef={priorRef}
          />
        </div>
      );
    }

    render(<TestHost />);
    const staleButton = document.getElementById("stale-button") as HTMLElement;
    const triggerBtn = document.getElementById("trigger-btn") as HTMLElement;
    const detachBtn = document.getElementById("detach-btn") as HTMLElement;

    act(() => { staleButton.focus(); });
    expect(document.activeElement).toBe(staleButton);

    act(() => { triggerBtn.click(); });
    const searchInput = screen.getByRole("combobox", { name: /search commands/i });

    // Detach prior element while dialog is open
    act(() => { detachBtn.click(); });

    // Cancel with Escape: should safely fallback to trigger button
    act(() => {
      fireEvent.keyDown(searchInput, { key: "Escape" });
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });
    expect(document.activeElement).toBe(triggerBtn);
  });

  it("executes focus action and target focus survives modal closure", async () => {
    function TestHost() {
      const [open, setOpen] = useState(true);
      const priorRef = useRef<HTMLElement | null>(null);
      const triggerRef = useRef<HTMLButtonElement | null>(null);

      const actions: CommandAction[] = [
        {
          id: "focus-panel",
          label: "Focus Target Panel",
          onSelect: () => {
            const el = document.getElementById("destination-panel");
            el?.focus();
          },
        },
      ];

      return (
        <div>
          <section id="destination-panel" tabIndex={0}>Target Panel</section>
          <button ref={triggerRef}>Trigger</button>
          <CommandPalette
            open={open}
            onOpenChange={setOpen}
            actions={actions}
            triggerRef={triggerRef}
            priorElementRef={priorRef}
          />
        </div>
      );
    }

    render(<TestHost />);
    const targetPanel = document.getElementById("destination-panel") as HTMLElement;

    const item = screen.getByText("Focus Target Panel").closest('[role="option"]');
    expect(item).toBeInTheDocument();

    // Select the focus action inside act
    act(() => {
      if (item) {
        fireEvent.click(item);
      }
    });

    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });

    // Modal closes and targetPanel maintains focus
    expect(document.activeElement).toBe(targetPanel);
  });
});

describe("Global Shortcut Rules (Ctrl+K and Meta+K)", () => {
  it("recognizes Ctrl+K and Meta+K case-insensitively", () => {
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "k", ctrlKey: true }))).toBe(true);
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "K", ctrlKey: true }))).toBe(true);
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "k", metaKey: true }))).toBe(true);
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "K", metaKey: true }))).toBe(true);
  });

  it("rejects non-K keys and missing modifiers", () => {
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "j", ctrlKey: true }))).toBe(false);
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "k" }))).toBe(false);
  });

  it("rejects repeat, defaultPrevented, and IME composition", () => {
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "k", ctrlKey: true, repeat: true }))).toBe(false);
    const prevented = new KeyboardEvent("keydown", { key: "k", ctrlKey: true, cancelable: true });
    prevented.preventDefault();
    expect(isCommandPaletteShortcut(prevented)).toBe(false);
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "k", ctrlKey: true, isComposing: true }))).toBe(false);
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "k", ctrlKey: true, keyCode: 229 } as KeyboardEventInit))).toBe(false);
  });

  it("rejects alt or ctrl+meta combos", () => {
    // Alt + Ctrl + K
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "k", ctrlKey: true, altKey: true }))).toBe(false);
    // Alt + Meta + K
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "k", metaKey: true, altKey: true }))).toBe(false);
    // Ctrl + Meta + K
    expect(isCommandPaletteShortcut(new KeyboardEvent("keydown", { key: "k", ctrlKey: true, metaKey: true }))).toBe(false);
  });

  it("rejects events targeting or inside an iframe", () => {
    const iframe = document.createElement("iframe");
    document.body.appendChild(iframe);
    const event = new KeyboardEvent("keydown", { key: "k", ctrlKey: true });
    Object.defineProperty(event, "target", { value: iframe });
    expect(isCommandPaletteShortcut(event)).toBe(false);
    document.body.removeChild(iframe);
  });

  it("allows Ctrl+K from ordinary input elements when not composing", () => {
    const input = document.createElement("input");
    document.body.appendChild(input);
    const event = new KeyboardEvent("keydown", { key: "k", ctrlKey: true });
    Object.defineProperty(event, "target", { value: input });
    expect(isCommandPaletteShortcut(event)).toBe(true);
    document.body.removeChild(input);
  });

  it("hook useCommandShortcut fires toggle on shortcut", () => {
    const handleToggle = vi.fn();
    function ShortcutHost() {
      useCommandShortcut(handleToggle);
      return <div>Host</div>;
    }

    render(<ShortcutHost />);
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    expect(handleToggle).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(window, { key: "k", metaKey: true });
    expect(handleToggle).toHaveBeenCalledTimes(2);
  });
});
