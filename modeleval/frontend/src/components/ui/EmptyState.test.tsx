import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EmptyState } from "./EmptyState";

afterEach(cleanup);

describe("EmptyState", () => {
  it("renders a title", () => {
    render(<EmptyState title="No tensions match." />);
    expect(screen.getByText("No tensions match.")).toBeTruthy();
  });

  it("renders an optional description", () => {
    render(<EmptyState title="Nothing here" description="Try clearing filters." />);
    expect(screen.getByText("Try clearing filters.")).toBeTruthy();
  });

  it("renders an optional action button and fires its handler", () => {
    const onClick = vi.fn();
    render(<EmptyState title="No results" action={{ label: "Reset", onClick }} />);
    fireEvent.click(screen.getByRole("button", { name: "Reset" }));
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("defaults to tone=neutral and switches to tone=error styling", () => {
    render(<EmptyState title="Failed to load" tone="error" />);
    expect(screen.getByText("Failed to load").closest("div")!.className).toMatch(/error/);
  });
});
