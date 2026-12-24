// OI-788: the composer placeholder's constant English part + cycling translation.
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CYCLE_MS, PlaceholderCycle, cycleLanguages } from "./PlaceholderCycle";

function setReducedMotion(reduce: boolean) {
  window.matchMedia = vi.fn().mockImplementation((q: string) => ({
    matches: reduce && q.includes("reduce"),
    media: q,
    addEventListener: () => {},
    removeEventListener: () => {},
  })) as unknown as typeof window.matchMedia;
}

beforeEach(() => {
  vi.useFakeTimers();
  setReducedMotion(false);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const cycling = () => screen.getByTestId("ask-placeholder").querySelector("[data-lang]")!;

describe("PlaceholderCycle", () => {
  it("keeps 'Ask the corpus… / ' constant and cycles the translation every 4 s", () => {
    render(<PlaceholderCycle languages={["ru", "zh", "es"]} visible />);
    const overlay = screen.getByTestId("ask-placeholder");
    expect(overlay.getAttribute("aria-hidden")).toBe("true");
    expect(overlay.textContent?.startsWith("Ask the corpus… / ")).toBe(true);
    expect(cycling().getAttribute("data-lang")).toBe("ru");
    act(() => {
      vi.advanceTimersByTime(CYCLE_MS + 300);
    });
    expect(cycling().getAttribute("data-lang")).toBe("zh");
    expect(cycling().getAttribute("lang")).toBe("zh");
    act(() => {
      vi.advanceTimersByTime(2 * CYCLE_MS);
    });
    expect(cycling().getAttribute("data-lang")).toBe("ru");
    expect(overlay.textContent?.startsWith("Ask the corpus… / ")).toBe(true);
  });

  it("fades only the translated part", () => {
    render(<PlaceholderCycle languages={["ru", "zh"]} visible />);
    act(() => {
      vi.advanceTimersByTime(CYCLE_MS);
    });
    expect(cycling().className).toMatch(/out/);
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(cycling().className).not.toMatch(/out/);
  });

  it("is static under prefers-reduced-motion", () => {
    setReducedMotion(true);
    render(<PlaceholderCycle languages={["ru", "zh"]} visible />);
    act(() => {
      vi.advanceTimersByTime(CYCLE_MS * 3);
    });
    expect(cycling().getAttribute("data-lang")).toBe("ru");
  });

  it("renders nothing when the field has text", () => {
    render(<PlaceholderCycle languages={["ru"]} visible={false} />);
    expect(screen.queryByTestId("ask-placeholder")).toBeNull();
  });

  it("cycles the supported languages it has a phrase for, never English", () => {
    expect(cycleLanguages(["ru", "en", "zh", "de", "es", "xx"])).toEqual(["ru", "zh", "de", "es"]);
    expect(cycleLanguages(null)).toEqual(["ru", "zh", "es"]);
    expect(cycleLanguages(["en"])).toEqual(["ru", "zh", "es"]);
  });
});
