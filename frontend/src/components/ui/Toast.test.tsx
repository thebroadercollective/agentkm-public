import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Toast } from "./Toast";

afterEach(cleanup);

describe("Toast", () => {
  it("renders the message", () => {
    render(<Toast tone="ok" message="Tension resolved." onDismiss={() => {}} />);
    expect(screen.getByText("Tension resolved.")).toBeTruthy();
  });

  it("calls onDismiss when the close button is clicked", () => {
    const onDismiss = vi.fn();
    render(<Toast tone="error" message="Publish failed." onDismiss={onDismiss} />);
    fireEvent.click(screen.getByRole("button", { name: /dismiss/i }));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it("uses role=alert for tone=error and role=status otherwise", () => {
    const { rerender } = render(<Toast tone="ok" message="Saved." onDismiss={() => {}} />);
    expect(screen.getByRole("status")).toBeTruthy();
    rerender(<Toast tone="error" message="Failed." onDismiss={() => {}} />);
    expect(screen.getByRole("alert")).toBeTruthy();
  });
});
