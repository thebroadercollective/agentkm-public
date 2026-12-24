// Session 141 lane UISHELL row 2: the rail's Conversations list (DESIGN §4.4) and the lever switch in AppShell —
// lever on: Conversations replaces Saved + Recent; off / absent: today's rail (AppShell.test.tsx stays green too).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn(), logout: vi.fn() };
});
vi.mock("../../api/endpoints", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/endpoints")>();
  return {
    ...actual,
    getAnswerLanguages: vi.fn(),
    listConversations: vi.fn(),
    patchConversation: vi.fn(),
  };
});

import { api } from "../../api/client";
import { getAnswerLanguages, listConversations, patchConversation } from "../../api/endpoints";
import type { ConversationSummary, UserCtx } from "../../api/types";
import { AppShell } from "./AppShell";
import { resetConversationsLever } from "./lever";
import { THREADS_CHANGED_EVENT } from "./useThreads";
import { conversationHref, filterQuery } from "./useConversations";

const apiMock = vi.mocked(api);
const langMock = vi.mocked(getAnswerLanguages);
const listMock = vi.mocked(listConversations);
const patchMock = vi.mocked(patchConversation);

const USER: UserCtx = { user_id: "u", display: "Dana", role: "user", can_adjudicate: false };

const row = (over: Partial<ConversationSummary> = {}): ConversationSummary => ({
  conversation_id: "c-1",
  title: "Pump rating",
  created_at: "2026-11-07T10:00:00Z",
  updated_at: "2026-11-07T10:05:00Z",
  turns: 2,
  starred: false,
  archived: false,
  materialised: true,
  ...over,
});

function lever(on: boolean | undefined) {
  langMock.mockResolvedValue({
    default: "auto",
    languages: [],
    ...(on === undefined ? {} : { conversations: on }),
  });
}

/** The Conversations list once its rows have arrived (the list renders empty first). */
async function loadedList(name = "Pump rating") {
  const list = await screen.findByRole("list", { name: "Conversations" });
  await within(list).findByText(name);
  return list;
}

function renderShell(path = "/ask", user: UserCtx | null = USER) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route
          path="*"
          element={
            <AppShell user={user} isReviewer={false} isAdmin={false}>
              <p>page body</p>
            </AppShell>
          }
        />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  resetConversationsLever();
  window.localStorage.clear();
  apiMock.mockResolvedValue([]);
  listMock.mockResolvedValue([
    row(),
    row({ conversation_id: "c-2", title: "Valve list", starred: true }),
    row({ conversation_id: null, trace_id: "t-old", title: "Old question", materialised: false }),
  ]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("helpers", () => {
  it("filterQuery: all hides archived; starred; archived", () => {
    expect(filterQuery("all")).toMatchObject({ archived: false });
    expect(filterQuery("starred")).toMatchObject({ starred: true, archived: false });
    expect(filterQuery("archived")).toMatchObject({ archived: true });
    expect(filterQuery("archived")).not.toHaveProperty("starred");
  });

  it("conversationHref: a conversation, else its pre-0063 trace", () => {
    expect(conversationHref(row())).toBe("/ask/c/c-1");
    expect(conversationHref(row({ conversation_id: null, trace_id: "t 1" }))).toBe("/ask/t%201");
    expect(conversationHref(row({ conversation_id: null }))).toBeNull();
  });
});

describe("AppShell with the lever", () => {
  for (const flag of [false, undefined]) {
    it(`conversations=${String(flag)}: today's Saved + Recent, no Conversations, no list call`, async () => {
      lever(flag);
      renderShell();
      await waitFor(() => expect(langMock).toHaveBeenCalled());
      expect(screen.getByRole("button", { name: "Saved" })).toBeTruthy();
      expect(screen.getByRole("button", { name: "Recent" })).toBeTruthy();
      expect(screen.queryByRole("button", { name: /Conversations/ })).toBeNull();
      expect(listMock).not.toHaveBeenCalled();
      expect(window.localStorage.getItem("km-rail-conversations")).toBeNull();
    });
  }

  it("never reads the lever before sign-in", async () => {
    lever(true);
    renderShell("/ask", null);
    await act(async () => {});
    expect(langMock).not.toHaveBeenCalled();
  });

  it("lever on: Conversations replaces Saved + Recent and lists newest first as given", async () => {
    lever(true);
    renderShell("/ask/c/c-1");
    const list = await loadedList();
    expect(screen.queryByRole("button", { name: "Recent" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Saved" })).toBeNull();
    const links = within(list).getAllByRole("link");
    expect(links.map((l) => l.textContent)).toEqual(["Pump rating", "Valve list", "Old question"]);
    expect(links[0].getAttribute("href")).toBe("/ask/c/c-1");
    expect(links[0].getAttribute("aria-current")).toBe("page");
    expect(links[2].getAttribute("href")).toBe("/ask/t-old");
    expect(listMock).toHaveBeenCalledWith(filterQuery("all"));
    // A pre-0063 trace row has no actions (no conversation id to PATCH).
    expect(within(list).queryByRole("button", { name: "Star Old question" })).toBeNull();
  });

  it("star / archive PATCH the conversation and refresh the list", async () => {
    lever(true);
    patchMock.mockResolvedValue({} as never);
    const refreshed = vi.fn();
    window.addEventListener(THREADS_CHANGED_EVENT, refreshed);
    renderShell();
    const list = await loadedList();
    const star = within(list).getByRole("button", { name: "Star Pump rating" });
    expect(star.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(star);
    await waitFor(() => expect(patchMock).toHaveBeenCalledWith("c-1", { starred: true }));
    expect(
      within(list).getByRole("button", { name: "Unstar Valve list" }).getAttribute("aria-pressed"),
    ).toBe("true");
    fireEvent.click(within(list).getByRole("button", { name: "Archive Valve list" }));
    await waitFor(() => expect(patchMock).toHaveBeenCalledWith("c-2", { archived: true }));
    await waitFor(() => expect(refreshed).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(listMock.mock.calls.length).toBeGreaterThanOrEqual(3));
    window.removeEventListener(THREADS_CHANGED_EVENT, refreshed);
  });

  it("inline rename: Enter saves the trimmed title, Escape cancels", async () => {
    lever(true);
    patchMock.mockResolvedValue({} as never);
    renderShell();
    const list = await loadedList();
    fireEvent.click(within(list).getByRole("button", { name: "Rename Pump rating" }));
    const input = within(list).getByRole("textbox", { name: "Conversation title" });
    expect(document.activeElement).toBe(input);
    fireEvent.keyDown(input, { key: "Escape" });
    expect(within(list).queryByRole("textbox")).toBeNull();
    expect(patchMock).not.toHaveBeenCalled();
    fireEvent.click(within(list).getByRole("button", { name: "Rename Pump rating" }));
    const again = within(list).getByRole("textbox", { name: "Conversation title" });
    fireEvent.change(again, { target: { value: "  Pump P-1 rating  " } });
    fireEvent.submit(again.closest("form")!);
    await waitFor(() =>
      expect(patchMock).toHaveBeenCalledWith("c-1", { title: "Pump P-1 rating" }),
    );
  });

  it("rename after a refresh pre-fills the NEW title and an untouched submit PATCHes nothing (U-4)", async () => {
    lever(true);
    patchMock.mockResolvedValue({} as never);
    renderShell();
    const list = await loadedList();
    fireEvent.click(within(list).getByRole("button", { name: "Rename Pump rating" }));
    fireEvent.keyDown(within(list).getByRole("textbox", { name: "Conversation title" }), {
      key: "Escape",
    });
    // Renamed elsewhere (e.g. on /saved): the list refreshes, the Row (keyed by id) persists.
    listMock.mockResolvedValue([row({ title: "Renamed elsewhere" })]);
    await act(async () => {
      window.dispatchEvent(new Event(THREADS_CHANGED_EVENT));
    });
    await within(list).findByText("Renamed elsewhere");
    fireEvent.click(within(list).getByRole("button", { name: "Rename Renamed elsewhere" }));
    const input = within(list).getByRole("textbox", {
      name: "Conversation title",
    }) as HTMLInputElement;
    expect(input.value).toBe("Renamed elsewhere");
    fireEvent.submit(input.closest("form")!);
    expect(patchMock).not.toHaveBeenCalled();
  });

  it("a failed PATCH says so on the row", async () => {
    lever(true);
    patchMock.mockRejectedValue(new Error("403"));
    renderShell();
    const list = await loadedList();
    fireEvent.click(within(list).getByRole("button", { name: "Star Pump rating" }));
    expect(await within(list).findByText("Could not update.")).toBeTruthy();
  });

  it("the Archived filter lists archived conversations (with Restore)", async () => {
    lever(true);
    renderShell();
    await loadedList();
    listMock.mockResolvedValue([row({ archived: true })]);
    fireEvent.click(screen.getByRole("radio", { name: "Archived" }));
    await waitFor(() => expect(listMock).toHaveBeenLastCalledWith(filterQuery("archived")));
    expect(await screen.findByRole("button", { name: "Restore Pump rating" })).toBeTruthy();
  });

  it("collapsing the section is remembered under its own key", async () => {
    lever(true);
    renderShell();
    const toggle = await screen.findByRole("button", { name: /Conversations/ });
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(window.localStorage.getItem("km-rail-conversations")).toBe("closed");
    expect(window.localStorage.getItem("km-rail-lists")).toBeNull();
  });
});
