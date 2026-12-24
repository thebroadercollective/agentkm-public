import { act, cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setTransport } from "../api/client";
import type { Progress, RunDetail } from "../api/types";
import { renderAt } from "../test/utils";
import { POLL_MS, RunLive } from "./RunLive";

const RUN: RunDetail = {
  id: "r-1",
  created_at: 0,
  status: "running",
  model_name: "Model X",
  quantization: "FP8",
  candidate_model: "model-x",
  suites: ["generate"],
  pack_ids: { generate: "generate-v3" },
  km_sha: "abc",
  saved: false,
  name: null,
  description: null,
  headline: null,
  preflight: null,
  deviations: [],
  scorings: [],
};

function progress(done: number, status: Progress["status"], issues: Record<string, number> = {}): Progress {
  return {
    status,
    suites: { generate: { stage: status === "complete" ? "done" : "generate", done, total: 80, out_tokens: done * 3000, plan_tokens: 240000, issues } },
    elapsed_s: done,
    log_tail: [],
  };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  cleanup();
  setTransport(null);
  vi.useRealTimers();
});

describe("RunLive progress polling", () => {
  it("polls every 2 s, shows issues as they fire, and stops when the run completes", async () => {
    const script = [progress(10, "running"), progress(20, "running", { "G-LANG": 1 }), progress(80, "complete", { "G-LANG": 2 })];
    let progressCalls = 0;
    setTransport(async (_m, path) => {
      if (path.endsWith("/progress")) {
        const p = script[Math.min(progressCalls, script.length - 1)];
        progressCalls += 1;
        return { status: 200, body: p };
      }
      return { status: 200, body: RUN };
    });
    renderAt(<RunLive />, "/runs/r-1/live", "/runs/:id/live");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(progressCalls).toBe(1);
    expect(screen.getByText("10")).toBeTruthy();
    expect(screen.queryByText("Wrong language")).toBeNull();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS - 10);
    });
    expect(progressCalls).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(progressCalls).toBe(2);
    expect(screen.getByText("Wrong language")).toBeTruthy();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    expect(progressCalls).toBe(3);
    expect(screen.getByText("The run has finished and is scored.")).toBeTruthy();

    // Complete: no more polls.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS * 5);
    });
    expect(progressCalls).toBe(3);
  });

  it("marks a failed suite as failed, never in progress, and shows the run's error (M2, M3)", async () => {
    const failed: Progress = {
      status: "failed",
      error: "worker generate exited 1 (see the run dir generate.log)",
      suites: {
        generate: { status: "failed", stage: "generate", done: 37, total: 80, out_tokens: 1, plan_tokens: 2, issues: {}, last_error: "worker generate exited 1 (see the run dir generate.log)" },
      },
      elapsed_s: 10,
      log_tail: [],
    };
    setTransport(async (_m, path) => ({ status: 200, body: path.endsWith("/progress") ? failed : { ...RUN, status: "failed" } }));
    renderAt(<RunLive />, "/runs/r-1/live", "/runs/:id/live");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const panel = screen.getByTestId("live-suite-generate");
    expect(panel.className).toContain("live-suite-failed");
    expect(panel.textContent).toContain("Failed");
    expect(panel.textContent).toContain("(failed here)");
    expect(panel.textContent).not.toContain("(in progress)");
    expect(panel.querySelector('[aria-current="step"]')).toBeNull();
    expect(screen.getByTestId("run-error").textContent).toBe("worker generate exited 1 (see the run dir generate.log)");
    expect(screen.queryByText(/See the last error/)).toBeNull();
  });

  it("marks unfinished suites of a cancelled run as not finished, and skipped ones as skipped (M2)", async () => {
    const cancelled: Progress = {
      status: "cancelled",
      error: null,
      suites: {
        extract: { status: "skipped", stage: "generate", done: 4, total: 9, out_tokens: 1, plan_tokens: 2, issues: {} },
        generate: { status: "running", stage: "generate", done: 3, total: 80, out_tokens: 1, plan_tokens: 2, issues: {} },
      },
      elapsed_s: 10,
      log_tail: [],
    };
    setTransport(async (_m, path) => ({ status: 200, body: path.endsWith("/progress") ? cancelled : { ...RUN, status: "cancelled", suites: ["extract", "generate"] } }));
    renderAt(<RunLive />, "/runs/r-1/live", "/runs/:id/live");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByTestId("live-suite-extract").textContent).toContain("Skipped");
    const gen = screen.getByTestId("live-suite-generate");
    expect(gen.textContent).toContain("Not finished");
    expect(gen.textContent).not.toContain("(in progress)");
  });

  it("says which run a queued run waits for, and nothing about waiting when nothing holds its serve (v1.5)", async () => {
    const queued: Progress = {
      ...progress(0, "queued"),
      queued_behind: { id: "e1ddf8d7a73f4acc", model_name: "Model Y", name: null, status: "running" },
    };
    setTransport(async (_m, path) => ({ status: 200, body: path.endsWith("/progress") ? queued : { ...RUN, status: "queued" } }));
    renderAt(<RunLive />, "/runs/r-1/live", "/runs/:id/live");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText("Queued behind another run on the same model.")).toBeTruthy();
    const why = screen.getByTestId("queued-behind");
    expect(why.textContent).toContain("e1ddf8d7");
    expect(why.textContent).toContain("Model Y");
    expect(why.querySelector("a")?.getAttribute("href")).toBe("/runs/e1ddf8d7a73f4acc/live");
    cleanup();
    setTransport(async (_m, path) => ({ status: 200, body: path.endsWith("/progress") ? { ...queued, queued_behind: null } : { ...RUN, status: "queued" } }));
    renderAt(<RunLive />, "/runs/r-1/live", "/runs/:id/live");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText("Queued. The runner starts it within a few seconds.")).toBeTruthy();
    expect(screen.queryByTestId("queued-behind")).toBeNull();
  });

  it("does not promise a last error when the failed run carries none (M3)", async () => {
    const failed = { ...progress(5, "failed"), error: null };
    setTransport(async (_m, path) => ({ status: 200, body: path.endsWith("/progress") ? failed : { ...RUN, status: "failed" } }));
    renderAt(<RunLive />, "/runs/r-1/live", "/runs/:id/live");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText(/kmeval recorded no reason for this failure/)).toBeTruthy();
    expect(screen.queryByText(/See the last error/)).toBeNull();
  });

  it("keeps polling through a transient error and says so", async () => {
    let n = 0;
    setTransport(async (_m, path) => {
      if (path.endsWith("/progress")) {
        n += 1;
        return n === 2 ? { status: 503, body: { detail: "restarting" } } : { status: 200, body: progress(n * 10, "running") };
      }
      return { status: 200, body: RUN };
    });
    renderAt(<RunLive />, "/runs/r-1/live", "/runs/:id/live");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    expect(screen.getByText(/Lost contact with kmeval/)).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    expect(n).toBe(3);
    expect(screen.queryByText(/Lost contact/)).toBeNull();
  });
});

describe("CallActivity (owner requests: granular progress + ETA)", () => {
  it("shows live call counters and an ETA only when the server provides one", async () => {
    const { render, screen } = await import("@testing-library/react");
    const { CallActivity } = await import("./RunLive");
    const base = { stage: "generate", status: "running", done: 1, total: 18, out_tokens: 0, plan_tokens: 1, issues: {} } as const;
    const { rerender } = render(<CallActivity p={{ ...base, calls_done: 5, calls_running: 2, oldest_running_s: 192, eta_s: null }} />);
    expect(screen.getByTestId("call-activity").textContent).toMatch(/5 finished, 2 in flight \(longest 3 min 12 s\)/);
    expect(screen.getByTestId("call-activity").textContent).toMatch(/shown once enough items have finished/);
    rerender(<CallActivity p={{ ...base, done: 4, calls_done: 20, calls_running: 0, eta_s: 5400 }} />);
    expect(screen.getByTestId("call-activity").textContent).toMatch(/About 1 h 30 min of generation left/);
  });
});
