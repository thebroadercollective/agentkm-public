import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { ConfigRow } from "../../api/types";
import { Thresholds, parseConfigInput } from "./Thresholds";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, listAdminConfig: vi.fn(), updateAdminConfig: vi.fn() };
});
import { listAdminConfig, updateAdminConfig } from "../../api/client";

const listMock = vi.mocked(listAdminConfig);
const updateMock = vi.mocked(updateAdminConfig);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const FLOAT_ROW: ConfigRow = {
  key: "retrieval.rerank_gate",
  value: 0.42,
  value_type: "float",
  description: "Rerank precision gate",
  effective_value: 0.42,
  updated_by: null,
  updated_at: null,
  source: "toml",
};

const INT_ROW: ConfigRow = {
  key: "orchestrator.pools.extract",
  value: 8,
  value_type: "int",
  description: "Extract worker pool size",
  effective_value: 8,
  updated_by: "alice",
  updated_at: "2026-07-10T12:00:00Z",
  source: "db",
};

const ROWS = [FLOAT_ROW, INT_ROW];

// --- parseConfigInput mirror ------------------------------------------------
describe("parseConfigInput — backend validation mirror", () => {
  it("accepts a float in [0, 1]", () => {
    expect(parseConfigInput("k", "0.5", "float")).toEqual({ ok: true, value: 0.5 });
  });
  it("rejects a float above 1", () => {
    const r = parseConfigInput("k", "1.5", "float");
    expect(r.ok).toBe(false);
    expect(r.error).toMatch(/\[0, 1\]/);
  });
  it("rejects a float below 0", () => {
    expect(parseConfigInput("k", "-0.1", "float").ok).toBe(false);
  });
  it("requires strictly positive ints by default", () => {
    expect(parseConfigInput("orchestrator.pools.extract", "0", "int").ok).toBe(false);
    expect(parseConfigInput("orchestrator.pools.extract", "3", "int")).toEqual({
      ok: true,
      value: 3,
    });
  });
  it("allows 0 for the INT_ZERO_OK keys", () => {
    expect(parseConfigInput("synth.lint_regen_max", "0", "int")).toEqual({ ok: true, value: 0 });
    expect(parseConfigInput("synth.diff_claim_delta_max", "0", "int")).toEqual({
      ok: true,
      value: 0,
    });
  });
  it("rejects a non-integer int", () => {
    expect(parseConfigInput("k", "3.5", "int").ok).toBe(false);
  });
  it("parses bool and json", () => {
    expect(parseConfigInput("k", "true", "bool")).toEqual({ ok: true, value: true });
    expect(parseConfigInput("k", '{"a":1}', "json")).toEqual({ ok: true, value: { a: 1 } });
    expect(parseConfigInput("k", "not json", "json").ok).toBe(false);
  });
});

// --- states -----------------------------------------------------------------
describe("Thresholds — states", () => {
  it("shows a spinner while loading", () => {
    listMock.mockReturnValue(new Promise(() => {}));
    render(<Thresholds />);
    expect(screen.getByRole("status", { name: /Loading config/ })).toBeTruthy();
  });

  it("renders the admin-only message on 403", async () => {
    listMock.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<Thresholds />);
    expect(await screen.findByText(/Admin role required/)).toBeTruthy();
  });

  it("surfaces a non-403 load error with a retry", async () => {
    listMock.mockRejectedValue(new Error("network down"));
    render(<Thresholds />);
    expect(await screen.findByText(/Couldn't load config: network down/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Retry/ })).toBeTruthy();
  });

  it("renders an empty state when no rows are editable", async () => {
    listMock.mockResolvedValue([]);
    render(<Thresholds />);
    expect(await screen.findByText(/No editable thresholds/)).toBeTruthy();
  });

  it("renders config rows with their audit provenance", async () => {
    listMock.mockResolvedValue(ROWS);
    render(<Thresholds />);
    expect(await screen.findByText("retrieval.rerank_gate")).toBeTruthy();
    expect(screen.getByText("toml default")).toBeTruthy();
    expect(screen.getByText(/alice/)).toBeTruthy(); // db-edited row's updated_by
  });
});

// --- editing ----------------------------------------------------------------
describe("Thresholds — editing", () => {
  async function openEditor(row = FLOAT_ROW) {
    listMock.mockResolvedValue(ROWS);
    render(<Thresholds />);
    await screen.findByText(row.key);
    const editButtons = screen.getAllByRole("button", { name: /Edit…/ });
    fireEvent.click(editButtons[0]);
    await screen.findByRole("dialog");
  }

  it("blocks an out-of-range value client-side (no PUT)", async () => {
    await openEditor();
    fireEvent.change(screen.getByLabelText("New value"), { target: { value: "2.0" } });
    fireEvent.change(screen.getByLabelText("Change note"), { target: { value: "bump it" } });
    fireEvent.click(screen.getByRole("button", { name: /Save and audit/ }));
    expect(await screen.findByText(/float must be in \[0, 1\]/)).toBeTruthy();
    expect(updateMock).not.toHaveBeenCalled();
  });

  it("requires a change note before calling the endpoint", async () => {
    await openEditor();
    fireEvent.change(screen.getByLabelText("New value"), { target: { value: "0.6" } });
    fireEvent.click(screen.getByRole("button", { name: /Save and audit/ }));
    expect(await screen.findByText(/change note is required/)).toBeTruthy();
    expect(updateMock).not.toHaveBeenCalled();
  });

  it("calls updateAdminConfig with the coerced value and the note", async () => {
    updateMock.mockResolvedValue({
      ...FLOAT_ROW,
      value: 0.6,
      effective_value: 0.6,
      source: "db",
      updated_by: "me",
    });
    await openEditor();
    fireEvent.change(screen.getByLabelText("New value"), { target: { value: "0.6" } });
    fireEvent.change(screen.getByLabelText("Change note"), { target: { value: "raise the gate" } });
    fireEvent.click(screen.getByRole("button", { name: /Save and audit/ }));
    await waitFor(() =>
      expect(updateMock).toHaveBeenCalledWith("retrieval.rerank_gate", 0.6, "raise the gate"),
    );
    expect(await screen.findByText(/Saved retrieval\.rerank_gate/)).toBeTruthy();
  });

  it("surfaces a 422 server message inline", async () => {
    updateMock.mockRejectedValue(
      new ApiError(422, "retrieval.rerank_gate: float must be in [0, 1] (got 0.99)"),
    );
    await openEditor();
    // A value the CLIENT accepts but we force the server to reject.
    fireEvent.change(screen.getByLabelText("New value"), { target: { value: "0.99" } });
    fireEvent.change(screen.getByLabelText("Change note"), { target: { value: "edge" } });
    fireEvent.click(screen.getByRole("button", { name: /Save and audit/ }));
    expect(await screen.findByText(/float must be in \[0, 1\] \(got 0\.99\)/)).toBeTruthy();
  });
});
