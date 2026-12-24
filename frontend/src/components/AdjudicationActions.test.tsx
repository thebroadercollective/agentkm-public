import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AdjudicationActions, type AdjudicationAction } from "./AdjudicationActions";

afterEach(cleanup);

function actions(publish = vi.fn(), keep = vi.fn()): AdjudicationAction[] {
  return [
    { key: "a", label: "Publish", onInvoke: publish, primary: true },
    { key: "s", label: "Keep prior", onInvoke: keep },
  ];
}

describe("AdjudicationActions", () => {
  it("renders a button per action with its key hint", () => {
    render(<AdjudicationActions actions={actions()} />);
    expect(screen.getByRole("button", { name: /Publish/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Keep prior/ })).toBeTruthy();
  });

  it("clicking a button invokes its action", () => {
    const publish = vi.fn();
    render(<AdjudicationActions actions={actions(publish)} />);
    fireEvent.click(screen.getByRole("button", { name: /Publish/ }));
    expect(publish).toHaveBeenCalledTimes(1);
  });

  it("the `a` key triggers publish and `s` triggers keep", () => {
    const publish = vi.fn();
    const keep = vi.fn();
    render(<AdjudicationActions actions={actions(publish, keep)} />);
    fireEvent.keyDown(window, { key: "a" });
    expect(publish).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(window, { key: "s" });
    expect(keep).toHaveBeenCalledTimes(1);
  });

  it("Enter triggers the primary (publish) action", () => {
    const publish = vi.fn();
    render(<AdjudicationActions actions={actions(publish)} />);
    fireEvent.keyDown(window, { key: "Enter" });
    expect(publish).toHaveBeenCalledTimes(1);
  });

  it("disabled suppresses both clicks and key bindings", () => {
    const publish = vi.fn();
    render(<AdjudicationActions actions={actions(publish)} disabled />);
    fireEvent.keyDown(window, { key: "a" });
    expect(publish).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: /Publish/ }).hasAttribute("disabled")).toBe(true);
  });

  it("ignores shortcuts while typing in an input", () => {
    const publish = vi.fn();
    render(
      <>
        <input aria-label="q" />
        <AdjudicationActions actions={actions(publish)} />
      </>,
    );
    const input = screen.getByLabelText("q");
    input.focus();
    fireEvent.keyDown(input, { key: "a" });
    expect(publish).not.toHaveBeenCalled();
  });
});
