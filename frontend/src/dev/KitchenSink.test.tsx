import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { KitchenSink } from "./KitchenSink";

afterEach(cleanup);

describe("KitchenSink", () => {
  // Replaces the Wave 6a single-sheet assertion ("renders every primitive section without
  // throwing"): the default view now renders a light sheet AND a dark sheet.
  it("renders every primitive section in a light and a dark sheet", () => {
    render(<KitchenSink />);
    expect(screen.getByRole("heading", { name: "Kitchen sink" })).toBeTruthy();
    const light = screen.getByRole("region", { name: "Light theme" });
    const dark = screen.getByRole("region", { name: "Dark theme" });
    expect(light.getAttribute("data-theme")).toBe("light");
    expect(dark.getAttribute("data-theme")).toBe("dark");
    for (const sheet of [light, dark]) {
      const s = within(sheet);
      expect(s.getByRole("tablist")).toBeTruthy();
      expect(s.getByRole("table", { name: "Tensions" })).toBeTruthy();
      expect(s.getByRole("button", { name: "Open resolve form" })).toBeTruthy();
      expect(s.getByRole("button", { name: "Open sources drawer" })).toBeTruthy();
      expect(s.getByRole("radiogroup", { name: "Window" })).toBeTruthy();
      expect(s.getByRole("button", { name: "Copy answer" })).toBeTruthy();
    }
  });

  it("switches to a single sheet in the current theme", () => {
    render(<KitchenSink />);
    fireEvent.click(screen.getByRole("radio", { name: "Current theme" }));
    expect(screen.queryByRole("region", { name: "Dark theme" })).toBeNull();
    const sheet = screen.getByRole("region", { name: "Current theme" });
    expect(sheet.hasAttribute("data-theme")).toBe(false);
    expect(within(sheet).getByRole("tablist")).toBeTruthy();
  });
});
