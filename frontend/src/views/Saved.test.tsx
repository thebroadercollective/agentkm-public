// /saved (session 138 lane L-FIX, frontend review m4): open, rename and delete saved answers (B3's PATCH/DELETE),
// so the Save dialog's 409 hint "Rename it from the Saved list" is true.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { SavedAnswer } from "../api/types";

vi.mock("../api/endpoints", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/endpoints")>();
  return { ...actual, listSaved: vi.fn(), renameSaved: vi.fn(), deleteSaved: vi.fn() };
});
import { deleteSaved, listSaved, renameSaved } from "../api/endpoints";
import { THREADS_CHANGED_EVENT } from "../components/shell/useThreads";
import { Saved } from "./Saved";

const listMock = vi.mocked(listSaved);
const renameMock = vi.mocked(renameSaved);
const deleteMock = vi.mocked(deleteSaved);

function row(id: string, name: string): SavedAnswer {
  return {
    trace_id: id,
    name,
    created_at: "2026-11-01T10:00:00Z",
    query: `question ${id}`,
    ts: "2026-11-01T09:59:00Z",
    has_answer: true,
  };
}

const renderSaved = () =>
  render(
    <MemoryRouter>
      <Saved />
    </MemoryRouter>,
  );

beforeEach(() => {
  listMock.mockResolvedValue([row("t-1", "Pump rating"), row("t-2", "Valve list")]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("Saved", () => {
  it("lists saved answers, each opening its trace in Ask", async () => {
    renderSaved();
    const link = await screen.findByRole("link", { name: "Pump rating" });
    expect(link.getAttribute("href")).toBe("/ask/t-1");
    expect(screen.getByText(/question t-1/)).toBeTruthy();
  });

  it("renames inline (PATCH) and tells the rail to refresh", async () => {
    renameMock.mockResolvedValue(row("t-1", "Pump rating v2"));
    const changed = vi.fn();
    window.addEventListener(THREADS_CHANGED_EVENT, changed);
    renderSaved();
    fireEvent.click(await screen.findByRole("button", { name: "Rename Pump rating" }));
    const input = screen.getByLabelText("Name") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "Pump rating v2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(renameMock).toHaveBeenCalledWith("t-1", "Pump rating v2"));
    expect(await screen.findByRole("link", { name: "Pump rating v2" })).toBeTruthy();
    expect(changed).toHaveBeenCalled();
    window.removeEventListener(THREADS_CHANGED_EVENT, changed);
  });

  it("Escape cancels a rename without a request", async () => {
    renderSaved();
    fireEvent.click(await screen.findByRole("button", { name: "Rename Valve list" }));
    fireEvent.keyDown(screen.getByLabelText("Name"), { key: "Escape" });
    expect(renameMock).not.toHaveBeenCalled();
    expect(screen.getByRole("link", { name: "Valve list" })).toBeTruthy();
  });

  it("deletes after a confirmation (DELETE) and drops the row", async () => {
    deleteMock.mockResolvedValue({ deleted: true });
    renderSaved();
    fireEvent.click(await screen.findByRole("button", { name: "Delete Valve list" }));
    expect(screen.getByRole("dialog", { name: "Delete this saved answer?" })).toBeTruthy();
    expect(deleteMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(deleteMock).toHaveBeenCalledWith("t-2"));
    await waitFor(() => expect(screen.queryByRole("link", { name: "Valve list" })).toBeNull());
    expect(screen.getByRole("link", { name: "Pump rating" })).toBeTruthy();
  });

  it("an empty list shows the empty state", async () => {
    listMock.mockResolvedValue([]);
    renderSaved();
    expect(await screen.findByText("No saved answers yet")).toBeTruthy();
  });
});
