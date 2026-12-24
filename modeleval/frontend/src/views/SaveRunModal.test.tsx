import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { setTransport } from "../api/client";
import type { RunSummary } from "../api/types";
import { SaveRunModal } from "./SaveRunModal";

const RUN: RunSummary = {
  id: "r-1",
  created_at: 0,
  status: "complete",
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
};

const words = (n: number) => Array.from({ length: n }, (_, i) => `w${i + 1}`).join(" ");

afterEach(() => {
  cleanup();
  setTransport(null);
});

describe("SaveRunModal word counter", () => {
  it("counts live and stops hard at 100 words", () => {
    render(<SaveRunModal run={RUN} onClose={() => {}} onSaved={() => {}} />);
    const box = screen.getByLabelText("Description") as HTMLTextAreaElement;
    const counter = screen.getByTestId("word-counter");
    expect(counter.textContent).toBe("0 / 100 words");

    fireEvent.change(box, { target: { value: words(37) } });
    expect(counter.textContent).toBe("37 / 100 words");

    fireEvent.change(box, { target: { value: words(101) } });
    expect(box.value).toBe(words(100));
    expect(counter.textContent).toBe("100 / 100 words");
    expect(screen.getByText(/stops at 100 words/)).toBeTruthy();

    fireEvent.change(box, { target: { value: words(400) } });
    expect(box.value.split(" ").length).toBe(100);
  });

  it("shows the server's 422 detail inline and does not close", async () => {
    const onSaved = vi.fn();
    const calls: unknown[] = [];
    setTransport(async (_m, path, body) => {
      calls.push({ path, body });
      return { status: 422, body: { detail: "The description has 101 words; the limit is 100." } };
    });
    render(<SaveRunModal run={RUN} onClose={() => {}} onSaved={onSaved} />);
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "short note" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Save run" }));
    });
    expect(calls).toEqual([{ path: "/api/runs/r-1/save", body: { name: "Model X FP8", description: "short note" } }]);
    expect(screen.getByRole("alert").textContent).toContain("101 words; the limit is 100");
    expect(onSaved).not.toHaveBeenCalled();
  });
});
