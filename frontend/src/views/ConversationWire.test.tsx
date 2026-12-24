// Session 141 lane UIWIRE (plan §4 UIWIRE rows 1-3; DESIGN §4.2-§4.4): Consolidate, Export Markdown, Copy
// conversation, the KB-changed notice, "interrupted — retry", a turn still running elsewhere, [n] marks outside the
// answers, and a page source at the revision it was cited. Mocked at the api / endpoints / sse boundary, as the
// UISHELL tests are (API-CONTRACT v1.1 shapes).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AskHandlers } from "../api/sse";
import type {
  AskRequestBody,
  Citation,
  ConversationDetail,
  ConversationTurn,
  UserCtx,
} from "../api/types";

vi.mock("../api/sse", () => ({ askStream: vi.fn() }));
vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, api: vi.fn(), chunkView: vi.fn() };
});
vi.mock("../api/endpoints", () => ({
  getAnswerLanguages: vi.fn(),
  getTrace: vi.fn(),
  getVerifyConfig: vi.fn(),
  verifyAnswer: vi.fn(),
  listVerifications: vi.fn(),
  listSaved: vi.fn(),
  saveAnswer: vi.fn(),
  getPageSources: vi.fn(),
  getAnswerSources: vi.fn(),
  getConversation: vi.fn(),
  patchConversation: vi.fn(),
  listConversations: vi.fn(),
  fetchConversationExport: vi.fn(),
  fetchConversationExportFile: vi.fn(),
  cancelConversationTurn: vi.fn(),
  getPage: vi.fn(),
  getPageAtRevision: vi.fn(),
}));

import { api, chunkView } from "../api/client";
import * as endpoints from "../api/endpoints";
import { askStream } from "../api/sse";
import { resetConversationsLever } from "../components/shell/lever";
import { Ask } from "./Ask";
import { KB_CHANGED_TEXT } from "./ask/KbChangedNotice";

const askStreamMock = vi.mocked(askStream);
const apiMock = vi.mocked(api);
const ep = vi.mocked(endpoints);

const USER: UserCtx = { user_id: "u2", display: "V", role: "user", can_adjudicate: false };

const cite = (n: number, title = `Doc ${n}`): Citation => ({
  cite_id: n,
  kind: "chunk",
  ref_id: `chunk-${n}`,
  title,
  page_kind: null,
  source_type: "techdoc",
  language: "en",
  page: 1,
  visual: false,
});

const pageCite = (n: number, rev: number | null): Citation => ({
  cite_id: n,
  kind: "page",
  ref_id: `page-${n}`,
  title: `Page ${n}`,
  page_kind: "entity",
  source_type: null,
  language: "en",
  page: null,
  visual: false,
  rev,
});

const answer = (markdown: string, citations: Citation[]) => ({
  answer_id: "a",
  markdown,
  status: "confirmed" as const,
  answer_language: "en",
  answer_language_requested: "auto",
  created_at: "2026-11-07T10:00:00Z",
  composer_version: "v",
  coverage: null,
  citations,
  citations_reason: "persisted" as const,
  tensions_rendered: [],
  post_check: null,
});

const storedTurn = (i: number, over: Partial<ConversationTurn> = {}): ConversationTurn => ({
  trace_id: `t-${i}`,
  turn_index: i,
  attempt: 1,
  turn_kind: i === 0 ? "initial" : "drilldown",
  user_text: `Question ${i}`,
  standalone_query: null,
  interpretation: null,
  finished_at: "2026-11-07T10:00:00Z",
  turn_error: null,
  interrupted: false,
  answer: answer(`Answer ${i} [${i + 1}].`, [cite(i + 1)]),
  attempts: 1,
  ...over,
});

function detail(
  turns: ConversationTurn[],
  over: Partial<ConversationDetail> = {},
): ConversationDetail {
  return {
    conversation: {
      conversation_id: "c-1",
      title: "Pump rating",
      answer_language: null,
      starred: false,
      archived: false,
      created_at: "2026-11-07T10:00:00Z",
      updated_at: "2026-11-07T10:05:00Z",
    },
    kb_changed: false,
    sources: [1, 2, 3].map((n) => ({
      cite_n: n,
      kind: "chunk" as const,
      ref_id: `chunk-${n}`,
      rev: null,
      first_trace_id: "t-0",
      available: true,
      payload: cite(n),
    })),
    turns,
    ...over,
  };
}

function renderAsk(path = "/ask/c/c-1") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/ask" element={<Ask />} />
        <Route path="/ask/:traceId" element={<Ask />} />
        <Route path="/ask/c/:conversationId" element={<Ask />} />
        <Route path="/pages/:pageId" element={<p>page view</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

function captureStreams() {
  const calls: { body: AskRequestBody; h: AskHandlers }[] = [];
  askStreamMock.mockImplementation((body, h) => {
    calls.push({ body: body as AskRequestBody, h });
    return new Promise<void>(() => {});
  });
  return calls;
}

async function opened(d: ConversationDetail) {
  ep.getConversation.mockResolvedValue(d);
  renderAsk();
  await screen.findByRole("region", { name: `Turn ${d.turns.length}` });
}

beforeEach(() => {
  resetConversationsLever();
  ep.getAnswerLanguages.mockResolvedValue({ default: "auto", languages: [], conversations: true });
  apiMock.mockImplementation(async (path: string) => {
    if (path === "/auth/me") return USER;
    throw new Error(`unexpected ${path}`);
  });
  vi.mocked(chunkView).mockReturnValue(new Promise(() => {}));
  ep.getVerifyConfig.mockResolvedValue({
    enabled: false,
    external: false,
    provider: null,
    include_sources: true,
  });
  ep.listVerifications.mockResolvedValue([]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  window.sessionStorage.clear();
  window.localStorage.clear();
});

describe("Consolidate (DESIGN §4.3, §6.8)", () => {
  it("disabled with one answered turn, and says why", async () => {
    await opened(detail([storedTurn(0)]));
    const [head, foot] = screen.getAllByRole("button", { name: /^Consolidate/ });
    expect((head as HTMLButtonElement).disabled).toBe(true);
    expect((foot as HTMLButtonElement).disabled).toBe(true);
    const hint = document.getElementById(foot.getAttribute("aria-describedby") ?? "");
    expect(hint?.textContent).toBe("Available once two questions have answers.");
  });

  it("an interrupted or failed second turn does not count; two answered turns enable it", async () => {
    await opened(detail([storedTurn(0), storedTurn(1, { answer: null, interrupted: true })]));
    expect(
      (screen.getByRole("button", { name: "Consolidate" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    cleanup();
    await opened(detail([storedTurn(0), storedTurn(1)]));
    expect(
      (screen.getByRole("button", { name: "Consolidate" }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it("runs as a turn: empty query + action, no interpreter step, 'section k of n', then a consolidated turn", async () => {
    const calls = captureStreams();
    await opened(detail([storedTurn(0), storedTurn(1)]));
    fireEvent.click(screen.getByRole("button", { name: "Consolidate the conversation" }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].body).toEqual({
      query: "",
      answer_language: "auto",
      conversation_id: "c-1",
      action: "consolidate",
    });
    const running = screen.getByRole("region", { name: "Turn in progress" });
    expect(within(running).getByRole("heading").textContent).toBe("Consolidated answer");
    expect(within(running).queryByText("Reading your follow-up")).toBeNull();
    expect(within(running).queryByText("Searching")).toBeNull();
    // Only one turn at a time: both Consolidate buttons are off while it runs.
    for (const b of screen.getAllByRole("button", { name: /^Consolidate/ }))
      expect((b as HTMLButtonElement).disabled).toBe(true);
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-2", conversation_id: "c-1", turn_index: 2, attempt: 1 });
      calls[0].h.onProgress?.({ stage: "outlining" });
    });
    const steps = () => within(running).getByRole("list", { name: "Answer progress" });
    expect(within(steps()).getByText("Outlining").closest("li")?.getAttribute("data-status")).toBe(
      "active",
    );
    await act(async () => {
      calls[0].h.onProgress?.({ stage: "writing_section", section: 2, of: 3 } as never);
    });
    const sec = within(steps()).getByText("Writing sections").closest("li")!;
    expect(sec.getAttribute("data-status")).toBe("active");
    expect(sec.textContent).toContain("section 2 of 3");
    await act(async () =>
      calls[0].h.onFinal?.({
        answer_id: "a-2",
        status: "confirmed",
        markdown: "## Pump\n\nAnswer [1] and [2].",
        citations: [cite(1), cite(2)],
        query_language: "en",
        conversation_id: "c-1",
        turn_index: 2,
        attempt: 1,
        turn_kind: "consolidated",
        sources_added: [],
      }),
    );
    const t3 = screen.getByRole("region", { name: "Turn 3" });
    expect(within(t3).getAllByRole("heading")[0].textContent).toBe("Consolidated answer");
    // Its extra action: Export of THIS turn (OI-805: every turn has it); Copy text / Copy Markdown are the copies
    // without sourcing.
    expect(within(t3).getByRole("button", { name: "Export turn 3" })).toBeTruthy();
    expect(within(t3).getByRole("button", { name: "Copy Markdown" })).toBeTruthy();
  });

  it("two answers but one without evidence: the hint says why, not 'once two questions have answers' (r1 F11)", async () => {
    await opened(detail([storedTurn(0), storedTurn(1, { answer: answer("Nothing found.", []) })]));
    const foot = screen.getByRole("button", { name: "Consolidate the conversation" });
    expect((foot as HTMLButtonElement).disabled).toBe(true);
    const hint = document.getElementById(foot.getAttribute("aria-describedby") ?? "");
    expect(hint?.textContent).toBe(
      "Needs two answers with evidence (consolidations do not count).",
    );
  });

  it("Consolidate leaves an unsent draft follow-up in the composer (r1 F3)", async () => {
    const calls = captureStreams();
    await opened(detail([storedTurn(0), storedTurn(1)]));
    const box = screen.getByRole("textbox", { name: "Ask the corpus" }) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "draft follow-up" } });
    fireEvent.click(screen.getByRole("button", { name: "Consolidate the conversation" }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].body.query).toBe("");
    expect(box.value).toBe("draft follow-up");
  });

  it("the header Consolidate never points aria-describedby at a hint that is not rendered (r1 F7)", async () => {
    captureStreams();
    ep.getConversation.mockResolvedValue(detail([]));
    renderAsk();
    const head = await screen.findByRole("button", { name: "Consolidate" });
    expect((head as HTMLButtonElement).disabled).toBe(true);
    const ref = head.getAttribute("aria-describedby");
    if (ref !== null) expect(document.getElementById(ref)).not.toBeNull();
  });

  it("Retry of a consolidated last turn re-runs it as a consolidation", async () => {
    const calls = captureStreams();
    await opened(
      detail([
        storedTurn(0),
        storedTurn(1),
        storedTurn(2, {
          turn_kind: "consolidated",
          user_text: "",
          answer: answer("## A\n\nX [1].", [cite(1)]),
        }),
      ]),
    );
    fireEvent.click(
      within(screen.getByRole("region", { name: "Turn 3" })).getByRole("button", { name: "Retry" }),
    );
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].body).toEqual({
      query: "",
      answer_language: "auto",
      conversation_id: "c-1",
      retry_of_trace_id: "t-2",
      action: "consolidate",
    });
  });
});

describe("Export (OI-805: Markdown, HTML, PDF; every turn) and Copy conversation", () => {
  function stubDownloads() {
    const created: Blob[] = [];
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: vi.fn((b: Blob) => {
        created.push(b);
        return "blob:x";
      }),
      revokeObjectURL: vi.fn(),
    });
    const clicks: string[] = [];
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicks.push(this.download);
    });
    return { created, clicks, click };
  }

  it.each([
    ["Markdown", "md", "pump.md", "text/markdown"],
    ["Web page (HTML)", "html", "pump.html", "text/html"],
    ["PDF", "pdf", "pump.pdf", "application/pdf"],
  ])(
    "the header's Export -> %s fetches that format and saves it under the server's file name",
    async (item, format, filename, type) => {
      const { created, clicks, click } = stubDownloads();
      const blob = new Blob(["body"], { type });
      ep.fetchConversationExportFile.mockResolvedValue({ blob, filename });
      await opened(detail([storedTurn(0), storedTurn(1)]));
      fireEvent.click(screen.getByRole("button", { name: "Export conversation" }));
      fireEvent.click(screen.getByRole("menuitem", { name: item }));
      expect(await screen.findByText(`Exported ${filename}.`)).toBeTruthy();
      expect(ep.fetchConversationExportFile).toHaveBeenCalledWith("c-1", undefined, format);
      expect(clicks).toEqual([filename]);
      expect(created[0]).toBe(blob);
      // the menu closed after the choice
      expect(screen.queryByRole("menu")).toBeNull();
      click.mockRestore();
    },
  );

  it("a failed export says so (never silent)", async () => {
    ep.fetchConversationExportFile.mockRejectedValue(new Error("conversation not found"));
    await opened(detail([storedTurn(0)]));
    fireEvent.click(screen.getByRole("button", { name: "Export conversation" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "PDF" }));
    expect((await screen.findByRole("alert")).textContent).toBe(
      "The export failed: conversation not found",
    );
  });

  it("EVERY answered turn's head exports that turn only (not only a consolidated turn)", async () => {
    ep.fetchConversationExportFile.mockRejectedValue(new Error("x"));
    await opened(
      detail([
        storedTurn(0),
        storedTurn(1),
        storedTurn(2, { turn_kind: "consolidated", user_text: "" }),
      ]),
    );
    for (const n of [1, 2, 3]) {
      expect(
        within(screen.getByRole("region", { name: `Turn ${n}` })).getByRole("button", {
          name: `Export turn ${n}`,
        }),
      ).toBeTruthy();
    }
    fireEvent.click(
      within(screen.getByRole("region", { name: "Turn 1" })).getByRole("button", {
        name: "Export turn 1",
      }),
    );
    fireEvent.click(screen.getByRole("menuitem", { name: "Web page (HTML)" }));
    await waitFor(() =>
      expect(ep.fetchConversationExportFile).toHaveBeenCalledWith("c-1", 0, "html"),
    );
  });

  it("Escape closes the export menu without exporting", async () => {
    await opened(detail([storedTurn(0)]));
    const toggle = screen.getByRole("button", { name: "Export conversation" });
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(ep.fetchConversationExportFile).not.toHaveBeenCalled();
  });

  it("Copy conversation puts every turn and the cited sources on the clipboard", async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    await opened(detail([storedTurn(0), storedTurn(1)]));
    fireEvent.click(screen.getByRole("button", { name: "Copy conversation" }));
    expect(await screen.findByText(/copied as Markdown, with its sources/)).toBeTruthy();
    const text = (writeText.mock.calls[0] as unknown as [string])[0];
    expect(text).toBe(
      "# Pump rating\n\n## 1. Question 0\n\nAnswer 0 [1].\n\n## 2. Question 1\n\nAnswer 1 [2].\n\n## Sources\n\n[1] Doc 1\n[2] Doc 2\n",
    );
  });
});

describe("Resume: KB changed, interrupted — retry, still running", () => {
  it("the KB-changed notice shows on resume when the marker moved, and can be dismissed", async () => {
    await opened(detail([storedTurn(0)], { kb_changed: true }));
    const note = screen.getByRole("note", { name: "The knowledge base changed" });
    expect(note.textContent).toContain(KB_CHANGED_TEXT);
    fireEvent.click(within(note).getByRole("button", { name: "Dismiss this notice" }));
    expect(screen.queryByRole("note", { name: "The knowledge base changed" })).toBeNull();
  });

  it("the notice goes once a follow-up has finished against the current KB (r1 F2)", async () => {
    const calls = captureStreams();
    await opened(detail([storedTurn(0)], { kb_changed: true }));
    expect(screen.getByRole("note", { name: "The knowledge base changed" })).toBeTruthy();
    const box = screen.getByRole("textbox", { name: "Ask the corpus" });
    fireEvent.change(box, { target: { value: "And the seal?" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(calls).toHaveLength(1));
    expect((box as HTMLTextAreaElement).value).toBe("");
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-1", conversation_id: "c-1", turn_index: 1, attempt: 1 });
      calls[0].h.onFinal?.({
        answer_id: "a-1",
        status: "confirmed",
        markdown: "Seal [2].",
        citations: [cite(2)],
        query_language: "en",
        conversation_id: "c-1",
        turn_index: 1,
        attempt: 1,
        turn_kind: "drilldown",
        sources_added: [],
      });
    });
    await screen.findByRole("region", { name: "Turn 2" });
    expect(screen.queryByRole("note", { name: "The knowledge base changed" })).toBeNull();
  });

  it("no notice when the marker did not move", async () => {
    await opened(detail([storedTurn(0)], { kb_changed: false }));
    expect(screen.queryByText(KB_CHANGED_TEXT)).toBeNull();
  });

  it("an interrupted last turn says 'interrupted — retry' and Retry is a new attempt of it", async () => {
    const calls = captureStreams();
    await opened(detail([storedTurn(0), storedTurn(1, { answer: null, interrupted: true })]));
    const t = screen.getByRole("region", { name: "Turn 2" });
    expect(t.textContent).toContain("interrupted before it finished — retry to run it again");
    fireEvent.click(within(t).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].body).toEqual({
      query: "Question 1",
      answer_language: "auto",
      conversation_id: "c-1",
      retry_of_trace_id: "t-1",
    });
  });

  it("a turn still running elsewhere is not 'no answer': it says so and Refresh re-reads (never re-runs)", async () => {
    const calls = captureStreams();
    await opened(detail([storedTurn(0), storedTurn(1, { answer: null, finished_at: null })]));
    const t = screen.getByRole("region", { name: "Turn 2" });
    expect(t.textContent).toContain("still running in another window or tab");
    expect(t.textContent).not.toContain("no answer");
    expect(within(t).queryByRole("button", { name: "Retry" })).toBeNull();
    ep.getConversation.mockResolvedValue(detail([storedTurn(0), storedTurn(1)]));
    fireEvent.click(within(t).getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText("Answer 1")).toBeTruthy();
    expect(ep.getConversation).toHaveBeenCalledTimes(2);
    expect(calls).toHaveLength(0);
  });
});

describe("[n] outside the answers is the same source control (DESIGN §4.2)", () => {
  it("a reading's focus [1] and a [3] in the user's own text select and tint that source", async () => {
    await opened(
      detail([
        storedTurn(0),
        storedTurn(1, {
          user_text: "Compare [3] with [2024] figures",
          interpretation: {
            kind: "drilldown",
            standalone_query: "pump",
            focus_cites: [1],
            focus_turn: 0,
            correction: false,
            degraded: false,
          },
        }),
      ]),
    );
    const t2 = screen.getByRole("region", { name: "Turn 2" });
    const rail = screen.getByRole("complementary", { name: "Sources" });
    const railEntry = (n: number) =>
      within(rail)
        .getAllByRole("button", { pressed: false })
        .concat(within(rail).queryAllByRole("button", { pressed: true }))
        .find((b) => b.hasAttribute("data-rail-entry") && b.textContent?.includes(`Doc ${n}`));
    // [2024] is not a conversation number: it stays text.
    expect(within(t2).queryByRole("button", { name: /Source 2024/ })).toBeNull();
    const focus = within(t2).getByRole("button", { name: "Source 1: Doc 1" });
    expect(focus.textContent).toBe("[1]");
    fireEvent.click(focus);
    expect(focus.getAttribute("aria-pressed")).toBe("true");
    expect(railEntry(1)?.getAttribute("aria-pressed")).toBe("true");
    // The user's own [3]: hover tints the rail entry, click selects it.
    fireEvent.click(within(rail).getByRole("button", { name: /In context, not cited/ }));
    const own = within(within(t2).getAllByRole("heading")[0]).getByRole("button", {
      name: "Source 3: Doc 3",
    });
    fireEvent.mouseEnter(own);
    expect(railEntry(3)?.closest("li")?.className).toMatch(/hovered/);
    fireEvent.mouseLeave(own);
    fireEvent.click(own);
    expect(railEntry(3)?.getAttribute("aria-pressed")).toBe("true");
    expect(railEntry(1)?.getAttribute("aria-pressed")).toBe("false");
  });
});

describe("the running turn's question marks [n] like a stored one (r1 F10)", () => {
  it("a [1] typed in a follow-up is a source control while the turn runs", async () => {
    captureStreams();
    await opened(detail([storedTurn(0)]));
    const box = screen.getByRole("textbox", { name: "Ask the corpus" });
    fireEvent.change(box, { target: { value: "More on [1]?" } });
    fireEvent.keyDown(box, { key: "Enter" });
    const running = await screen.findByRole("region", { name: "Turn in progress" });
    const heading = within(running).getAllByRole("heading")[0];
    expect(within(heading).getByRole("button", { name: "Source 1: Doc 1" })).toBeTruthy();
  });
});

describe("a page source at the revision the turn saw (DESIGN §4.2, P10)", () => {
  const withPage = (rev: number | null, available = true) =>
    detail([storedTurn(0, { answer: answer("Rated [1].", [pageCite(1, rev)]) })], {
      sources: [
        {
          cite_n: 1,
          kind: "page",
          ref_id: "page-1",
          rev,
          first_trace_id: "t-0",
          available,
          payload: pageCite(1, rev),
        },
      ],
    });

  beforeEach(() => {
    apiMock.mockImplementation(async (path: string) => {
      if (path === "/auth/me") return USER;
      if (path.startsWith("/pages/")) return { markdown: "# Page 1\n\nNow." };
      throw new Error(`unexpected ${path}`);
    });
  });

  it("names the revision, says 'page updated since', and shows the cited revision's text", async () => {
    ep.getPage.mockResolvedValue({
      page_id: "page-1",
      kind: "entity",
      entity_id: null,
      topic_slug: null,
      title: "Page 1",
      current_rev: 5,
      markdown: "# Page 1\n\nRated 18 bar.",
      generator_version: null,
    });
    ep.getPageAtRevision.mockResolvedValue("# Page 1\n\nRated 16 bar [[c:4]].");
    await opened(withPage(2));
    fireEvent.click(screen.getByRole("button", { name: "Source 1: Page 1" }));
    const card = await screen.findByRole("region", { name: "Source 1 status" });
    await waitFor(() => expect(card.textContent).toContain("page updated since"));
    expect(card.textContent).toContain("As cited: revision 2");
    expect(card.textContent).toContain("now revision 5");
    expect(ep.getPage).toHaveBeenCalledWith("page-1");
    fireEvent.click(within(card).getByRole("button", { name: "Show as cited" }));
    const dialog = await screen.findByRole("dialog", { name: "Page 1 — revision 2" });
    await waitFor(() => expect(dialog.textContent).toContain("Rated 16 bar."));
    expect(ep.getPageAtRevision).toHaveBeenCalledWith("page-1", 2, 5);
    expect(dialog.textContent).not.toContain("[[c:4]]");
    expect(dialog.textContent).toContain("The page has been updated since");
    // DESIGN §4.2 (r1 F4): the card opens revision 2 itself — beside the current one in the revision view.
    const rev = within(card).getByRole("link", { name: /Open revision 2 beside the current page/ });
    expect(rev.getAttribute("href")).toBe("/pages/page-1/diff?from=2&to=5");
    expect(within(card).getByRole("link", { name: /Open the current page/ })).toBeTruthy();
  });

  it("the same revision: no 'updated' badge; no recorded revision: says so, no 'Show as cited'", async () => {
    ep.getPage.mockResolvedValue({
      page_id: "page-1",
      kind: "entity",
      entity_id: null,
      topic_slug: null,
      title: "Page 1",
      current_rev: 2,
      markdown: "# Page 1\n\nRated 16 bar [[c:4]].",
      generator_version: null,
    });
    await opened(withPage(2));
    fireEvent.click(screen.getByRole("button", { name: "Source 1: Page 1" }));
    let card = await screen.findByRole("region", { name: "Source 1 status" });
    await waitFor(() =>
      expect(within(card).getByRole("button", { name: "Show as cited" })).toBeTruthy(),
    );
    expect(card.textContent).not.toContain("page updated since");
    expect(within(card).queryByRole("link", { name: /beside the current page/ })).toBeNull();
    // The cited revision is the current one: its text comes from GET /pages/{id}, no diff read (r1 F9).
    fireEvent.click(within(card).getByRole("button", { name: "Show as cited" }));
    const dialog = await screen.findByRole("dialog", { name: "Page 1 — revision 2" });
    await waitFor(() => expect(dialog.textContent).toContain("Rated 16 bar."));
    expect(ep.getPageAtRevision).not.toHaveBeenCalled();
    cleanup();
    await opened(withPage(null));
    fireEvent.click(screen.getByRole("button", { name: "Source 1: Page 1" }));
    card = await screen.findByRole("region", { name: "Source 1 status" });
    expect(card.textContent).toContain("The revision this answer saw was not recorded");
    await waitFor(() => expect(ep.getPage).toHaveBeenCalled());
    expect(within(card).queryByRole("button", { name: "Show as cited" })).toBeNull();
  });

  it("a source that no longer resolves says so when selected", async () => {
    await opened(withPage(2, false));
    fireEvent.click(screen.getByRole("button", { name: "Source 1: Page 1" }));
    const card = await screen.findByRole("region", { name: "Source 1 status" });
    expect(card.textContent).toContain("This source is no longer available.");
    expect(ep.getPage).not.toHaveBeenCalled();
  });
});
