// UI review B1: "Run anyway (recorded with the run)" must reach POST /api/runs as run_anyway (v1.1 C1).
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { setTransport } from "../api/client";
import { PACKS, preflightFor } from "../api/mock/data";
import type { CreateRunRequest } from "../api/types";
import { renderAt } from "../test/utils";
import { NewEvaluation } from "./NewEvaluation";

afterEach(() => {
  cleanup();
  setTransport(null);
});

function setup() {
  const posts: CreateRunRequest[] = [];
  setTransport(async (method, path, body) => {
    if (path === "/api/packs") return { status: 200, body: PACKS };
    if (path === "/api/preflight") return { status: 200, body: preflightFor("think-model", "http://h:8000/v1") };
    if (method === "POST" && path === "/api/runs") {
      posts.push(body as CreateRunRequest);
      return { status: 201, body: { id: "r-new" } };
    }
    return { status: 404, body: { detail: "no route" } };
  });
  renderAt(<NewEvaluation />);
  return posts;
}

async function fillAndCheck() {
  fireEvent.change(screen.getByLabelText("Endpoint URL"), { target: { value: "http://h:8000/v1" } });
  fireEvent.change(screen.getByLabelText("Model at that URL"), { target: { value: "think-model" } });
  fireEvent.change(screen.getByLabelText("Display name"), { target: { value: "Think" } });
  fireEvent.change(screen.getByLabelText("Quantisation"), { target: { value: "FP8" } });
  const extract = await screen.findByRole("checkbox", { name: /km-extract/ });
  fireEvent.click(extract);
  fireEvent.click(screen.getByRole("checkbox", { name: /km-generate/ }));
  fireEvent.click(screen.getByRole("button", { name: /Run preflight/ }));
  await screen.findByText(/Blocked by preflight/);
}

describe("NewEvaluation run anyway", () => {
  it("sends a ticked blocked suite as run_anyway", async () => {
    const posts = setup();
    await fillAndCheck();
    fireEvent.click(screen.getByRole("checkbox", { name: "Run km-extract anyway (recorded with the run)" }));
    fireEvent.click(screen.getByRole("button", { name: "Start evaluation" }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].suites).toEqual(["extract", "generate"]);
    expect(posts[0].run_anyway).toEqual(["extract"]);
  });

  it("leaves a blocked suite out, and run_anyway empty, when it is not ticked", async () => {
    const posts = setup();
    await fillAndCheck();
    fireEvent.click(screen.getByRole("button", { name: "Start evaluation" }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].suites).toEqual(["generate"]);
    expect(posts[0].run_anyway).toEqual([]);
  });
});
