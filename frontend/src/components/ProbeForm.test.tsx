import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { DocumentHit, ProbeResult } from "../api/types";
import { ProbeForm } from "./ProbeForm";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, api: vi.fn(), searchDocuments: vi.fn() };
});
import { api, searchDocuments } from "../api/client";

const apiMock = vi.mocked(api);
const searchMock = vi.mocked(searchDocuments);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const hits: DocumentHit[] = [
  { doc_id: "d-1", filename: "gost-12.pdf", title: "ГОСТ 12", status: "quarantined" },
  { doc_id: "d-2", filename: "steel.md", title: null, status: "active" },
];

const probeResult: ProbeResult = {
  doc_id: "d-1",
  trace_id: "t-1",
  best_chunk_id: "c-9",
  arm_scores: { dense_text: 0.42, dense_visual: null, fts: 0.01 },
  rerank_score: 0.18,
  would_be_rank: 57,
  doc_status: "quarantined",
  retrievable_chunks: 0,
  explanation: "Document is quarantined; its chunks are excluded from retrieval.",
};

describe("ProbeForm", () => {
  it("debounces the document search: rapid typing yields one call with the final query", async () => {
    searchMock.mockResolvedValue(hits);
    render(<ProbeForm traceId="t-1" debounceMs={50} />);
    const input = screen.getByLabelText(/document/i);
    fireEvent.change(input, { target: { value: "g" } });
    fireEvent.change(input, { target: { value: "go" } });
    fireEvent.change(input, { target: { value: "gost" } });
    expect(searchMock).not.toHaveBeenCalled();
    await waitFor(() => expect(searchMock).toHaveBeenCalledTimes(1));
    expect(searchMock).toHaveBeenCalledWith("gost");
    expect(await screen.findByText(/gost-12\.pdf/)).toBeTruthy();
  });

  it("submits POST /probe for the selected doc and renders the result", async () => {
    searchMock.mockResolvedValue(hits);
    apiMock.mockResolvedValue(probeResult);
    render(<ProbeForm traceId="t-1" debounceMs={0} />);
    fireEvent.change(screen.getByLabelText(/document/i), { target: { value: "gost" } });
    fireEvent.click(await screen.findByRole("button", { name: /gost-12\.pdf/ }));
    fireEvent.click(screen.getByRole("button", { name: /^probe$/i }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith("/probe", {
        method: "POST",
        body: JSON.stringify({ trace_id: "t-1", doc_id: "d-1" }),
      }),
    );
    expect(await screen.findByText(/Document is quarantined/)).toBeTruthy();
    expect(screen.getByText(/would-be rank/i)).toBeTruthy();
    expect(screen.getByText("57")).toBeTruthy();
    expect(screen.getByText(/retrievable chunks/i)).toBeTruthy();
  });

  it("renders n/a (—) for a null would_be_rank instead of a horizon claim (T9-DA-3)", async () => {
    // AC-4 absence case: doc has no scoreable chunk at all — null does NOT mean
    // "beyond stored horizon"; the explanation carries the wording.
    searchMock.mockResolvedValue(hits);
    apiMock.mockResolvedValue({
      ...probeResult,
      best_chunk_id: null,
      arm_scores: { dense_text: null, dense_visual: null, fts: null },
      rerank_score: null,
      would_be_rank: null,
      retrievable_chunks: 0,
      explanation: "Document has no retrievable chunks.",
    } satisfies ProbeResult);
    render(<ProbeForm traceId="t-1" debounceMs={0} />);
    fireEvent.change(screen.getByLabelText(/document/i), { target: { value: "gost" } });
    fireEvent.click(await screen.findByRole("button", { name: /gost-12\.pdf/ }));
    fireEvent.click(screen.getByRole("button", { name: /^probe$/i }));
    expect(await screen.findByText(/no retrievable chunks/i)).toBeTruthy();
    expect(screen.queryByText(/beyond stored horizon/i)).toBeNull();
    // the would-be rank cell renders the n/a placeholder
    const dt = screen.getByText(/would-be rank/i);
    expect((dt.nextElementSibling as HTMLElement).textContent).toBe("—");
  });

  it("disables Probe until a document is selected", async () => {
    searchMock.mockResolvedValue(hits);
    render(<ProbeForm traceId="t-1" debounceMs={0} />);
    const probeBtn = screen.getByRole("button", { name: /^probe$/i });
    expect((probeBtn as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText(/document/i), { target: { value: "st" } });
    fireEvent.click(await screen.findByRole("button", { name: /steel\.md/ }));
    expect((probeBtn as HTMLButtonElement).disabled).toBe(false);
  });

  it("shows an error when the probe call fails", async () => {
    searchMock.mockResolvedValue(hits);
    apiMock.mockRejectedValue(new Error("trace not found"));
    render(<ProbeForm traceId="t-x" debounceMs={0} />);
    fireEvent.change(screen.getByLabelText(/document/i), { target: { value: "st" } });
    fireEvent.click(await screen.findByRole("button", { name: /steel\.md/ }));
    fireEvent.click(screen.getByRole("button", { name: /^probe$/i }));
    expect(await screen.findByText(/trace not found/)).toBeTruthy();
  });
});
