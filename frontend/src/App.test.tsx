import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import App from "./App";
import { TOKENS } from "./tokens";

describe("Saraswati Minimal Desktop Shell", () => {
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
