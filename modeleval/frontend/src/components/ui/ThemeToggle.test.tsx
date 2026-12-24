import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { ThemeToggle } from "./ThemeToggle";

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});
afterEach(cleanup);

describe("ThemeToggle", () => {
  it("starts labelled System (default, nothing stored)", () => {
    render(<ThemeToggle />);
    expect(screen.getByRole("button", { name: /system/i })).toBeTruthy();
  });

  it("cycles system -> light -> dark -> system on click, applying data-theme", () => {
    render(<ThemeToggle />);
    const btn = screen.getByRole("button");

    fireEvent.click(btn);
    expect(screen.getByRole("button", { name: /light/i })).toBeTruthy();
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");

    fireEvent.click(btn);
    expect(screen.getByRole("button", { name: /dark/i })).toBeTruthy();
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");

    fireEvent.click(btn);
    expect(screen.getByRole("button", { name: /system/i })).toBeTruthy();
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });

  it("persists the choice across remount (localStorage)", () => {
    const { unmount } = render(<ThemeToggle />);
    fireEvent.click(screen.getByRole("button"));
    unmount();
    render(<ThemeToggle />);
    expect(screen.getByRole("button", { name: /light/i })).toBeTruthy();
  });
});
