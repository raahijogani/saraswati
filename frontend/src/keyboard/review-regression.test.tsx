import { afterEach, describe, expect, it } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import App from "../App";
import { isTargetVisible, queryRegisteredPanels } from "./dom";

afterEach(cleanup);

describe("Coordinator keyboard safety regressions", () => {
  it("preserves modifier shortcuts while hint mode is active", () => {
    render(<App />);
    fireEvent.keyDown(window, { key: "f" });
    expect(screen.getByTestId("hint-overlay-container")).toBeInTheDocument();
    const event = new KeyboardEvent("keydown", { key: "s", ctrlKey: true, cancelable: true });
    act(() => { window.dispatchEvent(event); });
    expect(event.defaultPrevented).toBe(false);
    expect(screen.getByTestId("hint-overlay-container")).toBeInTheDocument();
  });

  it("preserves IME composition while hint mode is active", () => {
    render(<App />);
    fireEvent.keyDown(window, { key: "f" });
    const event = new KeyboardEvent("keydown", { key: "s", isComposing: true, cancelable: true });
    act(() => { window.dispatchEvent(event); });
    expect(event.defaultPrevented).toBe(false);
    expect(screen.getByTestId("hint-overlay-container")).toBeInTheDocument();
  });

  it("does not steal typing after an editable field receives focus during hints", () => {
    render(<App />);
    fireEvent.keyDown(window, { key: "f" });
    const input = screen.getByLabelText(/lesson plan request/i);
    act(() => { input.focus(); });
    const event = new KeyboardEvent("keydown", { key: "s", bubbles: true, cancelable: true });
    act(() => { input.dispatchEvent(event); });
    expect(event.defaultPrevented).toBe(false);
    expect(document.activeElement).toBe(input);
  });

  it.each([false, true])("preserves current focus when native Tab closes hints (shift=%s)", (shiftKey) => {
    render(<App />);
    const plans = screen.getByRole("region", { name: "Lesson Plans" });
    const graph = screen.getByRole("region", { name: "Knowledge Graph" });
    act(() => { plans.focus(); });
    fireEvent.keyDown(window, { key: "f" });
    act(() => { graph.focus(); });
    const event = new KeyboardEvent("keydown", { key: "Tab", shiftKey, cancelable: true });
    act(() => { window.dispatchEvent(event); });
    expect(event.defaultPrevented).toBe(false);
    expect(document.activeElement).toBe(graph);
    expect(screen.queryByTestId("hint-overlay-container")).not.toBeInTheDocument();
  });

  it("excludes a target beneath a display-none ancestor", () => {
    const { getByText } = render(<div style={{ display: "none" }}><button>Hidden descendant</button></div>);
    expect(isTargetVisible(getByText("Hidden descendant"))).toBe(false);
  });

  it("excludes inert panels from panel navigation", () => {
    const { container } = render(<div><section data-focus-panel="enabled" tabIndex={0} /><section data-focus-panel="inert" tabIndex={0} ref={(el) => { el?.setAttribute("inert", ""); }} /></div>);
    expect(queryRegisteredPanels(container).map((el) => el.dataset.focusPanel)).toEqual(["enabled"]);
  });
});
