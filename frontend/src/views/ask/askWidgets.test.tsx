// Session 138 lane L-FIX: the frontend review's small Ask-widget folds — stepper copy (m5), the composer hint (m14),
// the Verify disabled reason (m2) and its no-sources line (backend MAJOR-2), copy/trace timers (m10).
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { VerificationResult } from "../../api/types";
import type { Step } from "../askReducer";
import { TraceIdChip } from "./AnswerTurn";
import { Composer } from "./Composer";
import { detail } from "./StageStepper";
import { VerifyButton, VerifyResults } from "./VerifyPanel";

vi.mock("../../api/endpoints", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/endpoints")>();
  return { ...actual, listVerifications: vi.fn().mockResolvedValue([]), verifyAnswer: vi.fn() };
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const step = (key: string, status: Step["status"]): Step => ({
  key,
  label: key,
  status,
  startedAt: null,
  endedAt: null,
});

describe("StageStepper detail (review m5)", () => {
  it("never says a base step was 'not needed' (citations are always checked)", () => {
    expect(detail(step("checking", "skipped"), null, 0)).toBeNull();
    expect(detail(step("retrieving", "skipped"), null, 0)).toBeNull();
    expect(detail(step("writing", "skipped"), null, 0)).toBeNull();
  });

  it("keeps 'not needed' for the optional steps", () => {
    expect(detail(step("reasoning", "skipped"), null, 0)).toBe("not needed");
    expect(detail(step("revising", "skipped"), null, 0)).toBe("not needed");
  });
});

describe("Composer hint (review m14)", () => {
  it("describes the question field for assistive tech", () => {
    render(
      <Composer
        value=""
        onChange={() => {}}
        onSubmit={() => {}}
        language="auto"
        onLanguageChange={() => {}}
        languages={null}
        busy={false}
        placement="docked"
      />,
    );
    const box = screen.getByRole("textbox", { name: "Ask the corpus" });
    const id = box.getAttribute("aria-describedby");
    expect(id).toBeTruthy();
    const hint = document.getElementById(id!) as HTMLElement;
    expect(hint.textContent).toMatch(/Enter to ask/);
    expect(hint.getAttribute("aria-hidden")).toBeNull();
  });
});

describe("Verify disabled reason (review m2)", () => {
  it("is the button's description and a tooltip, not a visible toolbar line", () => {
    render(
      <VerifyButton
        traceId="t"
        state={{
          kind: "ready",
          config: { enabled: false, external: false, provider: null, include_sources: true },
        }}
        onResult={() => {}}
        onBusy={() => {}}
        onError={() => {}}
        busy={false}
      />,
    );
    const btn = screen.getByRole("button", { name: /Verify this answer/ });
    const desc = document.getElementById(btn.getAttribute("aria-describedby") ?? "") as HTMLElement;
    expect(desc.textContent).toMatch(/No second-opinion model is configured/);
    expect(desc.className).toBe("visually-hidden");
    expect(btn.parentElement?.getAttribute("title")).toMatch(/No second-opinion model/);
  });
});

describe("VerifyResults without sources (backend MAJOR-2)", () => {
  it("says the answer was judged without sources when none could be sent", () => {
    const r: VerificationResult = {
      verification_id: "v",
      trace_id: "t",
      created_at: "2026-11-02T00:00:00Z",
      actor: "a",
      alias: "km-verify",
      engine_identity: "m",
      external: false,
      provider: "P",
      include_sources: false,
      verdicts: [],
      summary: "ok",
      parse_error: false,
      sources_omitted_reason: "not_reconstructible",
    };
    render(<VerifyResults traceId="t" isAdmin={false} latest={r} error={null} />);
    expect(screen.getByText(/judged without sources/)).toBeTruthy();
  });
});

describe("VerifyResults — verifier-v2 accuracy + relevance (session 139)", () => {
  const base: VerificationResult = {
    verification_id: "v",
    trace_id: "t",
    created_at: "2026-11-03T00:00:00Z",
    actor: "a",
    alias: "km-verify",
    engine_identity: "anthropic/claude-opus-5-5",
    external: true,
    provider: "Anthropic",
    include_sources: false,
    verdicts: [],
    summary: "Mostly accurate.",
    parse_error: false,
    sources_omitted_reason: null,
    schema: "verifier-v2",
  };
  const claim = (over: Partial<VerificationResult["verdicts"][number]>) => ({
    claim: "c",
    cite_ids: [],
    accuracy: "yes" as const,
    correction: null,
    indeterminate_reason: null,
    accuracy_note: "",
    relevance: "yes" as const,
    relevance_note: "",
    ...over,
  });

  it("shows both judgements per claim, the correction on an inaccurate claim, and a tally", () => {
    const r: VerificationResult = {
      ...base,
      verdicts: [
        claim({ claim: "Water boils at 100 C.", cite_ids: [2] }),
        claim({
          claim: "Water boils at 90 C at sea level.",
          accuracy: "no",
          correction: "Water boils at 100 C at sea level.",
          relevance: "tangential",
          relevance_note: "Background only.",
        }),
        claim({
          claim: "Pluto is a planet.",
          accuracy: "indeterminate",
          indeterminate_reason: "disputed",
          relevance: "no",
        }),
        claim({
          claim: "Internal memo date.",
          accuracy: "indeterminate",
          indeterminate_reason: "unknown",
          relevance: null,
        }),
      ],
    };
    render(<VerifyResults traceId="t" isAdmin={false} latest={r} error={null} />);
    const panel = screen.getByRole("region", { name: "Second opinion" });
    expect(panel.textContent).toContain(
      "Second opinion from Anthropic · anthropic/claude-opus-5-5",
    );
    expect(panel.textContent).toContain("judged on the verifier's own knowledge");
    expect(
      screen.getByText(
        "4 claims · 1 accurate · 1 inaccurate · 1 disputed · 1 unknown · 1 relevant · 1 tangential · 1 not relevant",
      ),
    ).toBeTruthy();
    expect(screen.getByText("Inaccurate")).toBeTruthy();
    expect(screen.getByText("Disputed")).toBeTruthy();
    expect(screen.getByText("Unknown to verifier")).toBeTruthy();
    expect(screen.getByText("Relevance not judged")).toBeTruthy();
    expect(panel.textContent).toContain("Correction: Water boils at 100 C at sea level.");
    expect(panel.textContent).toContain("Relevance: Background only.");
    expect(panel.textContent).not.toMatch(/\bverified\b/i);
    // the issues filter: 3 of 4 claims are not accurate (or not relevant); the accurate + relevant one hides
    const filter = screen.getByLabelText(
      /Show only claims that are not accurate or not relevant \(3\)/,
    );
    fireEvent.click(filter);
    expect(screen.queryByText("Water boils at 100 C.")).toBeNull();
    expect(screen.getByText("Pluto is a planet.")).toBeTruthy();
    fireEvent.click(filter);
    expect(screen.getByText("Water boils at 100 C.")).toBeTruthy();
  });

  it("still renders a legacy verifier-v1 row with its single verdict", () => {
    const r: VerificationResult = {
      ...base,
      schema: "verifier-v1",
      include_sources: true,
      verdicts: [
        { claim: "Old claim", verdict: "contradicted", cite_ids: [1], note: "Says otherwise." },
      ],
    };
    render(<VerifyResults traceId="t" isAdmin={false} latest={r} error={null} />);
    expect(screen.getByText("Contradicted")).toBeTruthy();
    expect(screen.getByText("Says otherwise.")).toBeTruthy();
    expect(screen.queryByText(/claims ·/)).toBeNull();
  });
});

describe("timers cleared on unmount (review m10)", () => {
  it("the trace chip's 'copied' timer is cleared when the turn unmounts", async () => {
    vi.useFakeTimers();
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
      configurable: true,
    });
    const clear = vi.spyOn(window, "clearTimeout");
    const { unmount } = render(
      <MemoryRouter>
        <TraceIdChip traceId="0123456789abcdef" />
      </MemoryRouter>,
    );
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy trace ID" }));
    });
    expect(screen.getByRole("button", { name: "Trace ID copied" })).toBeTruthy();
    unmount();
    expect(clear).toHaveBeenCalled();
    clear.mockRestore();
  });
});
