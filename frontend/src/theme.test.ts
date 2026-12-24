import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { applyTheme, getStoredTheme, storeTheme, useThemePreference } from "./theme";

function reset() {
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
}

beforeEach(reset);
afterEach(reset);

describe("theme storage", () => {
  it("defaults to system when nothing is stored", () => {
    expect(getStoredTheme()).toBe("system");
  });

  it("round-trips an explicit preference", () => {
    storeTheme("dark");
    expect(getStoredTheme()).toBe("dark");
    storeTheme("light");
    expect(getStoredTheme()).toBe("light");
  });

  it("clears storage when set back to system", () => {
    storeTheme("dark");
    storeTheme("system");
    expect(getStoredTheme()).toBe("system");
    expect(window.localStorage.getItem("km-theme")).toBeNull();
  });

  it("ignores a corrupt stored value", () => {
    window.localStorage.setItem("km-theme", "purple");
    expect(getStoredTheme()).toBe("system");
  });
});

describe("applyTheme", () => {
  it("sets data-theme for an explicit preference", () => {
    applyTheme("dark");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    applyTheme("light");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  });

  it("removes data-theme for system", () => {
    applyTheme("dark");
    applyTheme("system");
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });
});

describe("useThemePreference", () => {
  it("applies the stored preference on mount", () => {
    storeTheme("dark");
    renderHook(() => useThemePreference());
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  });

  it("persists and applies a new preference", () => {
    const { result } = renderHook(() => useThemePreference());
    act(() => {
      result.current[1]("dark");
    });
    expect(result.current[0]).toBe("dark");
    expect(getStoredTheme()).toBe("dark");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  });

  it("returns to system and clears the attribute", () => {
    const { result } = renderHook(() => useThemePreference());
    act(() => {
      result.current[1]("light");
    });
    act(() => {
      result.current[1]("system");
    });
    expect(result.current[0]).toBe("system");
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });
});
