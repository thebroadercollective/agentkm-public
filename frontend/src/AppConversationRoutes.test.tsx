// Session 141 lane UISHELL row 2: the /ask/c/:conversationId route through the real App route table, mocked at
// the api() boundary (lever from GET /ask/languages, API-CONTRACT v1 §1).
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import type { ConversationDetail, UserCtx } from "./api/types";
import { resetConversationsLever } from "./components/shell/lever";

vi.mock("./api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./api/client")>();
  return { ...actual, api: vi.fn(), chunkView: vi.fn().mockReturnValue(new Promise(() => {})) };
});
import { api } from "./api/client";

const apiMock = vi.mocked(api);
const USER: UserCtx = { user_id: "u", display: "U", role: "user", can_adjudicate: false };

const DETAIL: ConversationDetail = {
  conversation: {
    conversation_id: "c-1",
    title: "Pump rating",
    answer_language: null,
    starred: false,
    archived: false,
    created_at: "2026-11-07T10:00:00Z",
    updated_at: "2026-11-07T10:00:00Z",
  },
  kb_changed: false,
  sources: [],
  turns: [],
};

let path = "";
function Probe() {
  path = useLocation().pathname;
  return null;
}

// `undefined` = the key ABSENT: the lever-off body since API-CONTRACT v1.3 §7 (and a pre-141 server).
function mockApi(conversations: boolean | undefined) {
  apiMock.mockImplementation(async (p: string) => {
    if (p === "/auth/me") return USER;
    if (p === "/ask/languages")
      return {
        default: "auto",
        languages: [],
        ...(conversations === undefined ? {} : { conversations }),
      };
    if (p === "/conversations/c-1") return DETAIL;
    if (p.startsWith("/conversations")) return [];
    if (p === "/saved" || p.startsWith("/traces")) return [];
    throw new Error(`unexpected ${p}`);
  });
}

const renderAt = (at: string) =>
  render(
    <MemoryRouter initialEntries={[at]}>
      <Probe />
      <App />
    </MemoryRouter>,
  );

beforeEach(() => resetConversationsLever());
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  window.sessionStorage.clear();
});

describe("/ask/c/:conversationId", () => {
  it("lever on: opens the conversation inside the shell", async () => {
    mockApi(true);
    renderAt("/ask/c/c-1");
    // The views are React.lazy chunks: allow for the first import under a loaded test runner.
    expect(
      await screen.findByRole("heading", { name: "Pump rating" }, { timeout: 4000 }),
    ).toBeTruthy();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy();
    expect(apiMock).toHaveBeenCalledWith("/conversations/c-1");
  });

  for (const flag of [false, undefined]) {
    it(`lever off (conversations=${String(flag)}): falls back to today's /ask`, async () => {
      mockApi(flag);
      renderAt("/ask/c/c-1");
      await waitFor(() => expect(path).toBe("/ask"), { timeout: 4000 });
      expect(await screen.findByLabelText("Example questions", {}, { timeout: 4000 })).toBeTruthy();
      expect(apiMock).not.toHaveBeenCalledWith("/conversations/c-1");
    });
  }
});
