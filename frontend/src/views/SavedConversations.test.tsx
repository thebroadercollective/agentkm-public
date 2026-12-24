// Session 141 lane UISHELL row 2: /saved with the lever (R-141-5 S10 — saved answers become starred conversations).
// Lever off / absent: today's saved-answers page (Saved.test.tsx stays green unchanged).
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/endpoints", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/endpoints")>();
  return {
    ...actual,
    getAnswerLanguages: vi.fn(),
    listSaved: vi.fn(),
    listConversations: vi.fn(),
    patchConversation: vi.fn(),
  };
});
import {
  getAnswerLanguages,
  listConversations,
  listSaved,
  patchConversation,
} from "../api/endpoints";
import type { ConversationSummary } from "../api/types";
import { resetConversationsLever } from "../components/shell/lever";
import { Saved } from "./Saved";

const langMock = vi.mocked(getAnswerLanguages);
const listMock = vi.mocked(listConversations);
const savedMock = vi.mocked(listSaved);
const patchMock = vi.mocked(patchConversation);

const row = (over: Partial<ConversationSummary> = {}): ConversationSummary => ({
  conversation_id: "c-1",
  title: "Pump rating",
  created_at: "2026-11-07T10:00:00Z",
  updated_at: "2026-11-07T10:05:00Z",
  turns: 3,
  starred: true,
  archived: false,
  materialised: true,
  ...over,
});

const lever = (on: boolean | undefined) =>
  langMock.mockResolvedValue({
    default: "auto",
    languages: [],
    ...(on === undefined ? {} : { conversations: on }),
  });

const renderSaved = () =>
  render(
    <MemoryRouter>
      <Saved />
    </MemoryRouter>,
  );

beforeEach(() => {
  resetConversationsLever();
  savedMock.mockResolvedValue([
    {
      trace_id: "t-1",
      name: "Saved one",
      created_at: "2026-11-01T10:00:00Z",
      query: "q",
      ts: "2026-11-01T10:00:00Z",
      has_answer: true,
    },
  ]);
  listMock.mockResolvedValue([
    row(),
    row({ conversation_id: "c-2", title: "Valve list", turns: 1 }),
  ]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("/saved and the lever", () => {
  for (const flag of [false, undefined]) {
    it(`conversations=${String(flag)}: today's saved answers`, async () => {
      lever(flag);
      renderSaved();
      expect(await screen.findByRole("list", { name: "Saved answers" })).toBeTruthy();
      expect(screen.getByText("Saved one")).toBeTruthy();
      expect(listMock).not.toHaveBeenCalled();
    });
  }

  it("lever on: starred conversations with turn counts, opening /ask/c/<id>", async () => {
    lever(true);
    renderSaved();
    const list = await screen.findByRole("list", { name: "Starred conversations" });
    // Shape, not the page size: starred and not archived (the rail's Starred filter), a limit within 1..100.
    expect(listMock).toHaveBeenCalledWith(
      expect.objectContaining({ starred: true, archived: false }),
    );
    const limit = listMock.mock.calls[0][0]?.limit;
    expect(limit).toBeGreaterThanOrEqual(1);
    expect(limit).toBeLessThanOrEqual(100);
    const link = within(list).getByRole("link", { name: "Pump rating" });
    expect(link.getAttribute("href")).toBe("/ask/c/c-1");
    expect(list.textContent).toContain("3 turns");
    expect(list.textContent).toContain("1 turn");
  });

  it("unstar removes the row; rename PATCHes the title", async () => {
    lever(true);
    patchMock.mockImplementation(async (id, p) => ({
      conversation_id: id,
      title: p.title ?? "Pump rating",
      answer_language: null,
      starred: p.starred ?? true,
      archived: false,
      created_at: "",
      updated_at: "",
    }));
    renderSaved();
    const list = await screen.findByRole("list", { name: "Starred conversations" });
    fireEvent.click(within(list).getByRole("button", { name: "Unstar Valve list" }));
    await waitFor(() => expect(within(list).queryByText("Valve list")).toBeNull());
    expect(patchMock).toHaveBeenCalledWith("c-2", { starred: false });
    fireEvent.click(within(list).getByRole("button", { name: "Rename Pump rating" }));
    const input = within(list).getByRole("textbox", { name: "Title" });
    fireEvent.change(input, { target: { value: "Pump P-1" } });
    fireEvent.click(within(list).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(within(list).getByRole("link", { name: "Pump P-1" })).toBeTruthy());
    expect(patchMock).toHaveBeenCalledWith("c-1", { title: "Pump P-1" });
  });

  it("rename re-opens with the title the server stored, and an untouched save PATCHes nothing (U-4)", async () => {
    lever(true);
    // The server stores a different title than typed (e.g. trimmed/shortened).
    patchMock.mockImplementation(async (id) => ({
      conversation_id: id,
      title: "Pump P",
      answer_language: null,
      starred: true,
      archived: false,
      created_at: "",
      updated_at: "",
    }));
    renderSaved();
    const list = await screen.findByRole("list", { name: "Starred conversations" });
    fireEvent.click(within(list).getByRole("button", { name: "Rename Pump rating" }));
    fireEvent.change(within(list).getByRole("textbox", { name: "Title" }), {
      target: { value: "Pump P-1 rating long" },
    });
    fireEvent.click(within(list).getByRole("button", { name: "Save" }));
    await within(list).findByRole("link", { name: "Pump P" });
    expect(patchMock).toHaveBeenCalledTimes(1);
    fireEvent.click(within(list).getByRole("button", { name: "Rename Pump P" }));
    expect((within(list).getByRole("textbox", { name: "Title" }) as HTMLInputElement).value).toBe(
      "Pump P",
    );
    fireEvent.click(within(list).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(within(list).queryByRole("textbox")).toBeNull());
    expect(patchMock).toHaveBeenCalledTimes(1);
  });

  it("lever on with nothing starred: an empty state", async () => {
    lever(true);
    listMock.mockResolvedValue([]);
    renderSaved();
    expect(await screen.findByText("No starred conversations yet")).toBeTruthy();
  });
});
