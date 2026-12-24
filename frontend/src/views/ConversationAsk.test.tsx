// Session 141 lane UISHELL: the Ask route with the conversation lever (API-CONTRACT v1, mocked at the
// api/endpoints/sse boundary). Lever OFF = today's page (the whole of Ask.test.tsx runs against it unchanged; the
// tests below add the lever-specific proof). Lever ON = the conversation thread.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { titledFinal } from "../api/displayTitles";
import type { AskHandlers } from "../api/sse";
import type {
  AskFinal,
  AskRequestBody,
  Citation,
  ConversationDetail,
  ConversationTurn,
  TraceRow,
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
  cancelConversationTurn: vi.fn(),
}));

import { ApiError, api, chunkView } from "../api/client";
import { type RequestScope, setRequestScope } from "../api/scope";
import { StaticScopeProvider } from "../components/scope/ScopeContext";
import * as endpoints from "../api/endpoints";
import { askStream } from "../api/sse";
import { Ask } from "./Ask";
import { conversationsLever, resetConversationsLever } from "../components/shell/lever";
import { CONVERSATION_PATCHED_EVENT } from "../components/shell/useConversations";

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

const LANGS = [
  { code: "ru", name: "Russian", native: "Русский" },
  { code: "en", name: "English", native: "English" },
];

function lever(on: boolean | undefined) {
  ep.getAnswerLanguages.mockResolvedValue({
    default: "auto",
    languages: LANGS,
    ...(on === undefined ? {} : { conversations: on }),
  });
}

const storedTurn = (over: Partial<ConversationTurn> = {}): ConversationTurn => ({
  trace_id: "t-0",
  turn_index: 0,
  attempt: 1,
  turn_kind: "initial",
  user_text: "What is the pump rated at?",
  standalone_query: null,
  interpretation: null,
  finished_at: "2026-11-07T10:00:00Z",
  turn_error: null,
  interrupted: false,
  answer: {
    answer_id: "a-0",
    markdown: "Rated at 16 bar [1].",
    status: "confirmed",
    answer_language: "en",
    answer_language_requested: "auto",
    created_at: "2026-11-07T10:00:00Z",
    composer_version: "v",
    coverage: null,
    citations: [cite(1), cite(2)],
    citations_reason: "persisted",
    tensions_rendered: [],
    post_check: null,
  },
  attempts: 1,
  ...over,
});

const DETAIL: ConversationDetail = {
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
  turns: [
    storedTurn(),
    storedTurn({
      trace_id: "t-1",
      turn_index: 1,
      turn_kind: "drilldown",
      user_text: "How often are the seals replaced?",
      interpretation: {
        kind: "drilldown",
        standalone_query: "pump P-1 seal replacement interval",
        focus_cites: [1],
        focus_turn: 0,
        correction: false,
        degraded: false,
      },
      answer: { ...storedTurn().answer!, markdown: "Yearly [3].", citations: [cite(3)] },
    }),
  ],
};

const FINAL0: AskFinal = {
  answer_id: "a-0",
  status: "confirmed",
  markdown: "Rated at 16 bar [1].",
  citations: [cite(1), cite(2)],
  query_language: "en",
  conversation_id: "c-new",
  turn_index: 0,
  attempt: 1,
  turn_kind: "initial",
  sources_added: [
    { cite_n: 1, ...cite(1) },
    { cite_n: 2, ...cite(2) },
  ],
};

let currentPath = "";
let currentHash = "";
let go: (to: string) => void = () => {};
function LocationProbe() {
  const l = useLocation();
  go = useNavigate();
  currentPath = l.pathname;
  currentHash = l.hash;
  return null;
}

/** PUS (session 142 lane E-UI): the scope the page is rendered in (corpus unless a test sets it). */
let pageScope: RequestScope = "corpus";

function renderAsk(path = "/ask") {
  return render(
    <StaticScopeProvider scope={pageScope}>
      <MemoryRouter initialEntries={[path]}>
        <LocationProbe />
        <Routes>
          <Route path="/ask" element={<Ask />} />
          <Route path="/ask/:traceId" element={<Ask />} />
          <Route path="/ask/c/:conversationId" element={<Ask />} />
          <Route path="/inspector/:traceId" element={<p>inspector</p>} />
        </Routes>
      </MemoryRouter>
    </StaticScopeProvider>,
  );
}

/** Capture every askStream call: its body and its handlers. */
function captureStreams() {
  const calls: { body: AskRequestBody; h: AskHandlers }[] = [];
  // Like a real stream, the call stays open until the test ends it (never resolves here).
  askStreamMock.mockImplementation((body, h) => {
    calls.push({ body: body as AskRequestBody, h });
    return new Promise<void>(() => {});
  });
  return calls;
}

const box = () => screen.getByRole("textbox", { name: "Ask the corpus" });
function ask(text: string) {
  fireEvent.change(box(), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: /^ask$/i }));
}

beforeEach(() => {
  pageScope = "corpus";
  setRequestScope("corpus");
  resetConversationsLever();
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
  ep.listSaved.mockResolvedValue([]);
  ep.getConversation.mockResolvedValue(DETAIL);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  window.sessionStorage.clear();
  window.localStorage.clear();
});

describe("lever OFF — today's single-turn page", () => {
  for (const flag of [false, undefined]) {
    it(`conversations=${String(flag)}: the hero, the bare request body, no conversation UI`, async () => {
      lever(flag);
      const calls = captureStreams();
      renderAsk();
      await waitFor(() => expect(ep.getAnswerLanguages).toHaveBeenCalled());
      // Today's hero (example prompts are the single page's) and its composer label.
      expect(screen.getByLabelText("Example questions")).toBeTruthy();
      expect(screen.getByText("Answer in")).toBeTruthy();
      ask("what is steel?");
      await waitFor(() => expect(calls).toHaveLength(1));
      // Byte for byte today's body: no conversation field at all.
      expect(calls[0].body).toEqual({ query: "what is steel?", answer_language: "auto" });
      await act(async () => {
        calls[0].h.onMeta?.({ trace_id: "t-9" });
        calls[0].h.onFinal?.(FINAL0);
      });
      expect(currentPath).toBe("/ask/t-9");
      expect(screen.getByRole("button", { name: "New question" })).toBeTruthy();
      expect(screen.queryByRole("button", { name: "New conversation" })).toBeNull();
      expect(screen.queryByText(/Reading your follow-up/)).toBeNull();
    });
  }

  it("a conversation link falls back to /ask", async () => {
    lever(false);
    renderAsk("/ask/c/c-1");
    await waitFor(() => expect(currentPath).toBe("/ask"));
    expect(ep.getConversation).not.toHaveBeenCalled();
  });

  it("a failed lever read is OFF", async () => {
    ep.getAnswerLanguages.mockRejectedValue(new Error("down"));
    renderAsk();
    await waitFor(() => expect(ep.getAnswerLanguages).toHaveBeenCalled());
    expect(screen.getByLabelText("Example questions")).toBeTruthy();
  });
});

describe("lever ON — a conversation", () => {
  beforeEach(() => lever(true));

  it("GET /ask/languages is read once: the conversation page reuses the lever's response (U-6)", async () => {
    // The shell's rail reads the lever first in the app; with it known, Ask mounts the conversation page directly.
    await conversationsLever();
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    await screen.findByRole("option", { name: /Русский/ });
    expect(ep.getAnswerLanguages).toHaveBeenCalledTimes(1);
  });

  it("first turn: creates the conversation, moves the URL to /ask/c/<id>#t0, rail lists global sources", async () => {
    const calls = captureStreams();
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    // Not today's page: no example prompts (the single page's hero has them).
    expect(screen.queryByLabelText("Example questions")).toBeNull();
    ask("What is the pump rated at?");
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].body).toEqual({ query: "What is the pump rated at?", answer_language: "auto" });
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-0", conversation_id: "c-new", turn_index: 0, attempt: 1 });
    });
    expect(currentPath).toBe("/ask/c/c-new");
    expect(ep.getConversation).not.toHaveBeenCalled(); // the conversation on screen is never re-fetched
    // The running turn is announced politely and the stepper starts at Searching (no interpreter on turn 0).
    expect(screen.getByRole("region", { name: "Turn in progress" })).toBeTruthy();
    expect(screen.queryByText("Reading your follow-up")).toBeNull();
    await act(async () => calls[0].h.onFinal?.(FINAL0));
    expect(currentPath).toBe("/ask/c/c-new");
    expect(currentHash).toBe("#t0");
    expect(screen.getByRole("status", { name: "" }).textContent).toBe("The answer is ready.");
    const rail = screen.getByRole("complementary", { name: "Sources" });
    expect(within(rail).getByRole("region", { name: /Cited in this turn/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "New conversation" })).toBeTruthy();
  });

  it("a follow-up keeps the thread, sends conversation_id, reads first, then shows the reading chip", async () => {
    const calls = captureStreams();
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    ask("What is the pump rated at?");
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-0", conversation_id: "c-new", turn_index: 0 });
      calls[0].h.onFinal?.(FINAL0);
    });
    ask("And the seals?");
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1].body).toEqual({
      query: "And the seals?",
      answer_language: "auto",
      conversation_id: "c-new",
    });
    // The earlier turn stays on screen; the stepper's first step is the interpreter's.
    expect(screen.getByText("Rated at 16 bar")).toBeTruthy();
    const progress = screen.getByRole("list", { name: "Answer progress" });
    const first = within(progress).getAllByRole("listitem")[0];
    expect(first.textContent).toContain("Reading your follow-up");
    expect(first.getAttribute("data-status")).toBe("active");
    await act(async () => {
      calls[1].h.onMeta?.({ trace_id: "t-1", conversation_id: "c-new", turn_index: 1 });
      calls[1].h.onInterpretation?.({
        kind: "drilldown",
        standalone_query: "pump P-1 seal replacement interval",
        focus_cites: [1],
        focus_turn: 0,
        correction: false,
        degraded: false,
      });
    });
    // The reading shows while the turn runs (no correction button yet).
    const running = screen.getByRole("region", { name: "Turn in progress" });
    expect(within(running).getByRole("note").textContent).toContain(
      "Searching for: pump P-1 seal replacement interval",
    );
    expect(within(running).queryByRole("button", { name: "Not what you meant?" })).toBeNull();
    await act(async () =>
      calls[1].h.onFinal?.({
        ...FINAL0,
        markdown: "Yearly [3], per [1].",
        citations: [cite(1), cite(3)],
        turn_index: 1,
        turn_kind: "drilldown",
        sources_added: [{ cite_n: 3, ...cite(3) }],
      }),
    );
    expect(currentHash).toBe("#t1");
    const turn1 = screen.getByRole("region", { name: "Turn 2" });
    expect(within(turn1).getByRole("note").textContent).toContain("Following up on [1]");
    // Rail: this turn cites 1 and 3; 2 was delivered but never cited.
    const rail = screen.getByRole("complementary", { name: "Sources" });
    const here = within(rail).getByRole("region", { name: /Cited in this turn/ });
    expect(within(here).getByText("Doc 1")).toBeTruthy();
    expect(within(here).getByText("Doc 3")).toBeTruthy();
    expect(within(rail).getByRole("button", { name: /In context, not cited/ })).toBeTruthy();
  });

  it("'Not what you meant?' puts the follow-up's text back in the focused composer", async () => {
    renderAsk("/ask/c/c-1");
    const turn1 = await screen.findByRole("region", { name: "Turn 2" });
    fireEvent.click(within(turn1).getByRole("button", { name: "Not what you meant?" }));
    await waitFor(() => expect(document.activeElement).toBe(box()));
    expect((box() as HTMLTextAreaElement).value).toBe("How often are the seals replaced?");
  });

  it("Retry is on the last turn only and re-asks it as a new attempt", async () => {
    const calls = captureStreams();
    renderAsk("/ask/c/c-1");
    const turn1 = await screen.findByRole("region", { name: "Turn 2" });
    const turn0 = screen.getByRole("region", { name: "Turn 1" });
    expect(within(turn0).queryByRole("button", { name: "Retry" })).toBeNull();
    fireEvent.click(within(turn1).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].body).toEqual({
      query: "How often are the seals replaced?",
      answer_language: "auto",
      conversation_id: "c-1",
      retry_of_trace_id: "t-1",
    });
    // While the retry runs, the old attempt is hidden (it stays stored for audit).
    expect(screen.queryByRole("region", { name: "Turn 2" })).toBeNull();
    await act(async () =>
      calls[0].h.onFinal?.({
        ...FINAL0,
        conversation_id: "c-1",
        markdown: "Every year [3].",
        citations: [cite(3)],
        turn_index: 1,
        attempt: 2,
        turn_kind: "drilldown",
        sources_added: [],
      }),
    );
    const again = screen.getByRole("region", { name: "Turn 2" });
    expect(again.textContent).toContain("Every year");
    expect(screen.getAllByRole("region", { name: /^Turn \d$/ })).toHaveLength(2);
  });

  it("an error keeps the thread; Try again repeats the same request", async () => {
    const calls = captureStreams();
    renderAsk("/ask/c/c-1");
    await screen.findByRole("region", { name: "Turn 2" });
    ask("And the warranty?");
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () =>
      calls[0].h.onError?.({ detail: "a turn of this conversation is still running" }),
    );
    expect(screen.getByRole("alert").textContent).toContain("still running");
    expect(screen.getAllByRole("region", { name: /^Turn \d$/ })).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1].body).toEqual(calls[0].body);
  });

  it("a failure after meta: Try again is a new attempt of that trace, not a new turn (U-2)", async () => {
    const calls = captureStreams();
    renderAsk("/ask/c/c-1");
    await screen.findByRole("region", { name: "Turn 2" });
    ask("And the warranty?");
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-2", conversation_id: "c-1", turn_index: 2, attempt: 1 });
    });
    await act(async () => calls[0].h.onError?.({ detail: "the stream was interrupted" }));
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1].body).toEqual({ ...calls[0].body, retry_of_trace_id: "t-2" });
    // Still the same turn: the follow-up step shows, and the stored thread is untouched.
    expect(screen.getAllByRole("region", { name: /^Turn \d$/ })).toHaveLength(2);
  });

  it("resume: renders stored rows without asking anything, selects #t<n>", async () => {
    renderAsk("/ask/c/c-1#t0");
    await screen.findByRole("region", { name: "Turn 2" });
    expect(askStreamMock).not.toHaveBeenCalled();
    expect(ep.getConversation).toHaveBeenCalledWith("c-1");
    expect(screen.getByRole("heading", { name: "Pump rating" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "Turn 1" }).hasAttribute("data-selected")).toBe(true);
    // Turn 0 selected: its [1] is "this turn"; turn 1's [3] is "earlier"; [2] was never cited.
    const rail = screen.getByRole("complementary", { name: "Sources" });
    expect(
      within(within(rail).getByRole("region", { name: /Cited in this turn/ })).getByText("Doc 1"),
    ).toBeTruthy();
    expect(
      within(within(rail).getByRole("region", { name: /Cited earlier/ })).getByText("Doc 3"),
    ).toBeTruthy();
    // Clicking the other turn makes it "this turn".
    fireEvent.click(screen.getByText("Yearly"));
    expect(screen.getByRole("region", { name: "Turn 2" }).hasAttribute("data-selected")).toBe(true);
    expect(
      within(within(rail).getByRole("region", { name: /Cited in this turn/ })).getByText("Doc 3"),
    ).toBeTruthy();
  });

  it("a stored turn that failed or was interrupted says so", async () => {
    ep.getConversation.mockResolvedValue({
      ...DETAIL,
      turns: [DETAIL.turns[0], { ...DETAIL.turns[1], answer: null, interrupted: true }],
    });
    renderAsk("/ask/c/c-1");
    const t = await screen.findByRole("region", { name: "Turn 2" });
    expect(t.textContent).toContain("interrupted");
    expect(within(t).getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("an unknown conversation is a visible 404", async () => {
    ep.getConversation.mockRejectedValue(new ApiError(404, "not found"));
    renderAsk("/ask/c/nope");
    expect((await screen.findByRole("alert")).textContent).toBe(
      "No conversation with this ID is visible to you.",
    );
  });

  it("/ask/<trace_id> of a conversation turn redirects to /ask/c/<id>#t<n>", async () => {
    ep.getTrace.mockResolvedValue({
      trace_id: "t-1",
      user_id: "u2",
      router: {} as TraceRow["router"],
      stages: {} as TraceRow["stages"],
      selected: [],
      answer_id: "a",
      conversation_id: "c-1",
      turn_index: 1,
    });
    renderAsk("/ask/t-1");
    await waitFor(() => expect(currentPath).toBe("/ask/c/c-1"));
    expect(currentHash).toBe("#t1");
    await screen.findByRole("region", { name: "Turn 2" });
  });

  it("/ask/<trace_id> of a single-shot trace shows it as one turn and says a follow-up starts anew", async () => {
    ep.getTrace.mockResolvedValue({
      trace_id: "t-old",
      user_id: "u2",
      query: "Old question",
      router: {} as TraceRow["router"],
      stages: {} as TraceRow["stages"],
      selected: [],
      answer_id: "a",
      conversation_id: null,
      turn_index: null,
      answer: { ...storedTurn().answer!, markdown: "Old answer [1]." },
    });
    renderAsk("/ask/t-old");
    await screen.findByRole("region", { name: "Turn 1" });
    expect(screen.getByRole("note").textContent).toMatch(/starts a new conversation/);
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("asking on a single-shot trace starts a fresh thread: one turn, its own sources, no follow-up step (U-1)", async () => {
    ep.getTrace.mockResolvedValue({
      trace_id: "t-old",
      user_id: "u2",
      query: "Old question",
      router: {} as TraceRow["router"],
      stages: {} as TraceRow["stages"],
      selected: [],
      answer_id: "a",
      conversation_id: null,
      turn_index: null,
      answer: {
        ...storedTurn().answer!,
        markdown: "Old answer [1] and [2].",
        citations: [cite(1, "OLD doc 1"), cite(2, "OLD doc 2")],
      },
    });
    const calls = captureStreams();
    renderAsk("/ask/t-old");
    await screen.findByRole("region", { name: "Turn 1" });
    ask("A brand new question");
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].body.conversation_id).toBeUndefined();
    expect(calls[0].body.retry_of_trace_id).toBeUndefined();
    expect(screen.queryByText("Reading your follow-up")).toBeNull();
    // The old turn is no longer part of this (new) thread.
    expect(screen.queryByText("Old question")).toBeNull();
    await act(async () => {
      calls[0].h.onMeta?.({
        trace_id: "t-new",
        conversation_id: "c-new",
        turn_index: 0,
        attempt: 1,
      });
    });
    const NEW: Citation = { ...cite(1, "NEW doc"), ref_id: "NEW" };
    await act(async () =>
      calls[0].h.onFinal?.({
        ...FINAL0,
        trace_id: "t-new",
        markdown: "New answer [1].",
        citations: [NEW],
        sources_added: [{ cite_n: 1, ...NEW }],
      } as AskFinal),
    );
    expect(screen.getAllByRole("region", { name: /^Turn \d$/ })).toHaveLength(1);
    const rail = screen.getByRole("complementary", { name: "Sources" });
    expect(within(rail).getByText("NEW doc")).toBeTruthy();
    expect(within(rail).queryByText("OLD doc 1")).toBeNull();
    expect(within(rail).queryByText("OLD doc 2")).toBeNull();
  });

  it("language: the conversation's language is PATCHed; the composer overrides one turn only", async () => {
    const calls = captureStreams();
    ep.patchConversation.mockImplementation(async (_id, patch) => ({
      ...DETAIL.conversation,
      answer_language: patch.answer_language ?? null,
    }));
    renderAsk("/ask/c/c-1");
    await screen.findByRole("region", { name: "Turn 2" });
    fireEvent.change(screen.getByLabelText("Conversation language"), { target: { value: "ru" } });
    await waitFor(() =>
      expect(ep.patchConversation).toHaveBeenCalledWith("c-1", { answer_language: "ru" }),
    );
    const turnSelect = screen.getByLabelText("This answer in") as HTMLSelectElement;
    await waitFor(() => expect(turnSelect.value).toBe("ru"));
    fireEvent.change(turnSelect, { target: { value: "en" } });
    ask("And the warranty?");
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].body.answer_language).toBe("en");
    // After the turn the composer follows the conversation again.
    expect((screen.getByLabelText("This answer in") as HTMLSelectElement).value).toBe("ru");
  });

  it("star toggles the conversation through PATCH", async () => {
    ep.patchConversation.mockResolvedValue({ ...DETAIL.conversation, starred: true });
    renderAsk("/ask/c/c-1");
    await screen.findByRole("region", { name: "Turn 2" });
    const star = screen.getByRole("button", { name: "Star" });
    expect(star.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(star);
    await waitFor(() =>
      expect(ep.patchConversation).toHaveBeenCalledWith("c-1", { starred: true }),
    );
    expect(
      (await screen.findByRole("button", { name: "Starred" })).getAttribute("aria-pressed"),
    ).toBe("true");
  });

  it("opening another conversation while a first turn runs cancels it and loads the other", async () => {
    const calls = captureStreams();
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    ask("What is the pump rated at?");
    await waitFor(() => expect(calls).toHaveLength(1));
    act(() => go("/ask/c/c-1"));
    await screen.findByRole("region", { name: "Turn 2" });
    expect(ep.getConversation).toHaveBeenCalledWith("c-1");
    // The cancelled turn's late events change nothing.
    await act(async () => calls[0].h.onFinal?.(FINAL0));
    expect(currentPath).toBe("/ask/c/c-1");
    expect(screen.getAllByRole("region", { name: /^Turn \d$/ })).toHaveLength(2);
  });

  it("New conversation clears the thread and returns to /ask", async () => {
    renderAsk("/ask/c/c-1");
    await screen.findByRole("region", { name: "Turn 2" });
    fireEvent.click(screen.getByRole("button", { name: "New conversation" }));
    await waitFor(() => expect(currentPath).toBe("/ask"));
    expect(screen.queryByRole("region", { name: /^Turn \d$/ })).toBeNull();
    expect(screen.getByText(/Ask follow-ups to go deeper/)).toBeTruthy();
  });

  it("a rename / star from the rail updates the open conversation's header, never another one (lane E2E)", async () => {
    const patched = (c: Partial<ConversationDetail["conversation"]>) =>
      act(() => {
        window.dispatchEvent(
          new CustomEvent(CONVERSATION_PATCHED_EVENT, { detail: { ...DETAIL.conversation, ...c } }),
        );
      });
    renderAsk("/ask/c/c-1");
    await screen.findByRole("region", { name: "Turn 2" });
    expect(screen.getByRole("heading", { level: 1, name: "Pump rating" })).toBeTruthy();
    // Another conversation's patch leaves this page alone.
    patched({ conversation_id: "c-2", title: "Elsewhere", starred: true });
    expect(screen.getByRole("heading", { level: 1, name: "Pump rating" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Star" }).getAttribute("aria-pressed")).toBe("false");
    // This conversation's patch (the rail's rename + star) shows at once, with no re-fetch.
    patched({ title: "Renamed in the rail", starred: true });
    expect(screen.getByRole("heading", { level: 1, name: "Renamed in the rail" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Starred" }).getAttribute("aria-pressed")).toBe(
      "true",
    );
    expect(ep.getConversation).toHaveBeenCalledTimes(1);
    expect(askStreamMock).not.toHaveBeenCalled();
  });

  it("a rail patch on the empty Ask page does not open a conversation (lane E2E)", async () => {
    renderAsk("/ask");
    await screen.findByText(/Ask follow-ups to go deeper/);
    act(() => {
      window.dispatchEvent(
        new CustomEvent(CONVERSATION_PATCHED_EVENT, { detail: { ...DETAIL.conversation } }),
      );
    });
    expect(screen.getByText(/Ask follow-ups to go deeper/)).toBeTruthy();
    expect(screen.queryByRole("heading", { level: 1, name: "Pump rating" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Star" })).toBeNull();
  });
});

// R-141-21 (API-CONTRACT v1.4 §8): the topic-switch notice.
describe("document titles switched between two turns (R-147-197)", () => {
  beforeEach(() => lever(true));
  const TITLE = "Synthetic inspection procedure";

  /** Two turns that deliver the same source 1, whose passage view has loaded by the second one. */
  async function twoTurns(first: boolean, second: boolean) {
    const view = {
      text: "synthetic passage",
      char_start: 0,
      char_end: 9,
      doc_id: "d-1",
      doc_title: "Doc 1",
      page: 1,
      language: "en",
      visual: false,
      page_image_url: null,
    };
    vi.mocked(chunkView).mockResolvedValue(first ? { ...view, display_title: TITLE } : view);
    // As the stream's own client does it: the frame's `display_titles` are put on its citations.
    const frame = (shown: boolean, over: Partial<AskFinal>) =>
      titledFinal({
        ...FINAL0,
        ...over,
        ...(shown ? { display_titles: { "chunk-1": TITLE } } : {}),
      });
    const calls = captureStreams();
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    ask("What is the pump rated at?");
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-0", conversation_id: "c-new", turn_index: 0 });
      calls[0].h.onFinal?.(frame(first, {}));
    });
    const rail = () => screen.getByRole("complementary", { name: "Sources" });
    await within(rail()).findByText("synthetic");
    expectTitle(first);
    ask("And again?");
    await waitFor(() => expect(calls).toHaveLength(2));
    await act(async () => {
      calls[1].h.onMeta?.({ trace_id: "t-1", conversation_id: "c-new", turn_index: 1 });
      calls[1].h.onFinal?.(
        frame(second, { markdown: "Still 16 bar [1].", turn_index: 1, sources_added: [] }),
      );
    });
  }

  function expectTitle(shown: boolean) {
    const rail = screen.getByRole("complementary", { name: "Sources" });
    expect(within(rail).queryAllByText(TITLE)).toHaveLength(shown ? 1 : 0);
    expect(within(rail).getByText("Doc 1")).toBeTruthy(); // the file name, either way
    const marks = screen.getAllByRole("button", { name: /^Source 1: / });
    for (const m of marks) {
      expect(m.getAttribute("aria-label")?.includes(TITLE)).toBe(shown);
      expect(m.getAttribute("aria-label")).toContain("Doc 1");
    }
    fireEvent.click(within(rail).getAllByRole("button", { name: "Open passage" })[0]);
    const heading = within(screen.getByRole("dialog")).getByRole("heading").textContent;
    expect(heading).toBe(shown ? `[1] ${TITLE} (Doc 1)` : "[1] Doc 1");
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: /close/i }));
  }

  it("on, then off: the next turn shows the file name alone, everywhere", async () => {
    await twoTurns(true, false);
    expectTitle(false);
  });

  it("off, then on: the next turn shows the title, everywhere", async () => {
    await twoTurns(false, true);
    expectTitle(true);
  });
});

describe("lever ON — topic-switch notice (R-141-21)", () => {
  beforeEach(() => lever(true));

  const SWITCH_MSG = "This looks like a new topic. For the best accuracy, start a new chat.";
  const switchedDetail = (interp: Partial<ConversationTurn["interpretation"]> & object) => ({
    ...DETAIL,
    turns: [
      DETAIL.turns[0],
      storedTurn({
        trace_id: "t-1",
        turn_index: 1,
        turn_kind: "new_aspect",
        user_text: "What is the parental leave policy?",
        interpretation: {
          kind: "new_aspect",
          standalone_query: "parental leave policy",
          focus_cites: [],
          focus_turn: null,
          correction: false,
          degraded: false,
          ...interp,
        },
      }),
    ],
  });

  it("live: the notice shows while the turn runs and stays on the answered turn; the answer still renders", async () => {
    const calls = captureStreams();
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    ask("What is the pump rated at?");
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-0", conversation_id: "c-new", turn_index: 0 });
      calls[0].h.onFinal?.(FINAL0);
    });
    expect(screen.queryByRole("note", { name: "New topic" })).toBeNull();
    ask("What is the parental leave policy?");
    await waitFor(() => expect(calls).toHaveLength(2));
    const notice = { kind: "topic_switch" as const, message: SWITCH_MSG, language: "en" };
    await act(async () => {
      calls[1].h.onMeta?.({ trace_id: "t-1", conversation_id: "c-new", turn_index: 1 });
      calls[1].h.onInterpretation?.({
        kind: "new_aspect",
        standalone_query: "parental leave policy",
        focus_cites: [],
        focus_turn: null,
        correction: false,
        degraded: false,
      });
      calls[1].h.onNotice?.(notice);
    });
    const running = screen.getByRole("region", { name: "Turn in progress" });
    // the live instance is announced (review F4): a polite status, not a static note
    const live = within(running).getByRole("status", { name: "New topic" });
    expect(live.textContent).toContain(SWITCH_MSG);
    expect(live.getAttribute("aria-live")).toBe("polite");
    // non-blocking: no action that would cancel the running turn
    expect(within(running).queryByRole("button", { name: "Start new chat" })).toBeNull();
    await act(async () =>
      calls[1].h.onFinal?.({
        ...FINAL0,
        markdown: "Twelve weeks [3].",
        citations: [cite(3)],
        turn_index: 1,
        turn_kind: "new_aspect",
        sources_added: [{ cite_n: 3, ...cite(3) }],
        notice,
      }),
    );
    const turn1 = screen.getByRole("region", { name: "Turn 2" });
    expect(within(turn1).getByText("Twelve weeks")).toBeTruthy();
    const banner = within(turn1).getByRole("note", { name: "New topic" });
    expect(banner.textContent).toContain(SWITCH_MSG);
    expect(banner.getAttribute("aria-live")).toBeNull(); // the stored instance stays a static note
    expect(within(banner).getByRole("button", { name: "Start new chat" })).toBeTruthy();
    // the first turn has no banner
    const turn0 = screen.getByRole("region", { name: "Turn 1" });
    expect(within(turn0).queryByRole("note", { name: "New topic" })).toBeNull();
  });

  it("R-141-25: a paused topic switch offers two choices; Continue re-sends here, Start a new chat sends it fresh", async () => {
    const calls = captureStreams();
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    ask("What is the pump rated at?");
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-0", conversation_id: "c-new", turn_index: 0 });
      calls[0].h.onFinal?.(FINAL0);
    });
    ask("What is the parental leave policy?");
    await waitFor(() => expect(calls).toHaveLength(2));
    const notice = { kind: "topic_switch" as const, message: SWITCH_MSG, language: "en" };
    await act(async () => {
      calls[1].h.onMeta?.({ trace_id: "t-1", conversation_id: "c-new", turn_index: 1 });
      calls[1].h.onNotice?.(notice);
      calls[1].h.onTopicSwitchChoice?.({
        conversation_id: "c-new",
        turn_index: 1,
        query: "What is the parental leave policy?",
        notice,
        choices: ["continue", "new_chat"],
      });
    });
    const paused = screen.getByRole("region", { name: "Question waiting for your choice" });
    const group = within(paused).getByRole("group", { name: "How to continue" });
    expect(within(paused).queryByRole("button", { name: "Cancel" })).toBeNull();
    // Continue in this thread: the same question, this conversation, with the choice
    fireEvent.click(within(group).getByRole("button", { name: "Continue in this thread" }));
    await waitFor(() => expect(calls).toHaveLength(3));
    expect(calls[2].body).toMatchObject({
      query: "What is the parental leave policy?",
      conversation_id: "c-new",
      topic_switch_choice: "continue",
    });
    // pause it again, then Start a new chat: no conversation_id, no choice, the question sent at once
    await act(async () => {
      calls[2].h.onMeta?.({ trace_id: "t-2", conversation_id: "c-new", turn_index: 1 });
      calls[2].h.onTopicSwitchChoice?.({
        conversation_id: "c-new",
        turn_index: 1,
        query: "What is the parental leave policy?",
        notice,
        choices: ["continue", "new_chat"],
      });
    });
    const again = screen.getByRole("region", { name: "Question waiting for your choice" });
    fireEvent.click(within(again).getByRole("button", { name: "Start a new chat" }));
    await waitFor(() => expect(calls).toHaveLength(4));
    expect(calls[3].body.conversation_id).toBeUndefined();
    expect(calls[3].body.topic_switch_choice).toBeUndefined();
    expect(calls[3].body.query).toBe("What is the parental leave policy?");
    expect(screen.queryByRole("region", { name: "Turn 1" })).toBeNull();
  });

  it("Fable r1 m3: Continue after a paused RETRY sends the retried trace, so it keeps the failed turn's slot", async () => {
    const calls = captureStreams();
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    ask("What is the pump rated at?");
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-0", conversation_id: "c-new", turn_index: 0 });
      calls[0].h.onFinal?.(FINAL0);
    });
    ask("What is the parental leave policy?");
    await waitFor(() => expect(calls).toHaveLength(2));
    await act(async () => {
      calls[1].h.onMeta?.({ trace_id: "t-1", conversation_id: "c-new", turn_index: 1 });
      calls[1].h.onError?.({ detail: "boom" });
    });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(calls).toHaveLength(3));
    expect(calls[2].body.retry_of_trace_id).toBe("t-1");
    const notice = { kind: "topic_switch" as const, message: SWITCH_MSG, language: "en" };
    await act(async () => {
      calls[2].h.onMeta?.({ trace_id: "t-2", conversation_id: "c-new", turn_index: 1 });
      calls[2].h.onTopicSwitchChoice?.({
        conversation_id: "c-new",
        turn_index: 1,
        query: "What is the parental leave policy?",
        notice,
        choices: ["continue", "new_chat"],
        retry_of_trace_id: "t-1",
      });
    });
    const paused = screen.getByRole("region", { name: "Question waiting for your choice" });
    fireEvent.click(within(paused).getByRole("button", { name: "Continue in this thread" }));
    await waitFor(() => expect(calls).toHaveLength(4));
    expect(calls[3].body).toMatchObject({
      conversation_id: "c-new",
      retry_of_trace_id: "t-1",
      topic_switch_choice: "continue",
    });
  });

  it("R-141-26: the title frame renames the header", async () => {
    const calls = captureStreams();
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    ask("Tell me about the poisoning of Sergei and Yulia Skripal");
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-0", conversation_id: "c-new", turn_index: 0 });
      calls[0].h.onFinal?.(FINAL0);
      calls[0].h.onTitle?.({
        conversation_id: "c-new",
        title: "The Poisoning of Sergei and Yulia Skripal",
      });
    });
    expect(
      screen.getByRole("heading", { level: 1, name: "The Poisoning of Sergei and Yulia Skripal" }),
    ).toBeTruthy();
  });

  it("R-141-27: the conversation header is pinned (sticky) once there is a thread", async () => {
    renderAsk("/ask/c/c-1");
    await screen.findByRole("region", { name: "Turn 2" });
    const head = document.querySelector('[data-sticky-head="true"]');
    expect(head).not.toBeNull();
    expect(head?.querySelector("h1")).not.toBeNull();
    expect(head?.textContent).toContain("Export ▾");
  });

  it("a turn without a switch shows no banner", async () => {
    renderAsk("/ask/c/c-1");
    await screen.findByRole("region", { name: "Turn 2" });
    expect(screen.queryByRole("note", { name: "New topic" })).toBeNull();
  });

  it("reopened: a stored turn_context notice shows the banner in the server's words", async () => {
    ep.getConversation.mockResolvedValue(
      switchedDetail({
        topic_switch: true,
        notice: { kind: "topic_switch", message: "Похоже, это новая тема.", language: "ru" },
      }),
    );
    renderAsk("/ask/c/c-1");
    const turn1 = await screen.findByRole("region", { name: "Turn 2" });
    const banner = within(turn1).getByRole("note", { name: "New topic" });
    expect(banner.textContent).toContain("Похоже, это новая тема.");
    expect(banner.getAttribute("lang")).toBe("ru");
  });

  it("reopened: topic_switch true without a message falls back to the English text; false shows nothing", async () => {
    ep.getConversation.mockResolvedValue(switchedDetail({ topic_switch: true }));
    renderAsk("/ask/c/c-1");
    const turn1 = await screen.findByRole("region", { name: "Turn 2" });
    expect(within(turn1).getByRole("note", { name: "New topic" }).textContent).toContain(
      "Start a new chat for the best accuracy — continuing here will reduce answer accuracy.",
    );
    cleanup();
    ep.getConversation.mockResolvedValue(switchedDetail({ topic_switch: false }));
    renderAsk("/ask/c/c-1");
    await screen.findByRole("region", { name: "Turn 2" });
    expect(screen.queryByRole("note", { name: "New topic" })).toBeNull();
  });

  it("Start new chat opens a new conversation with the question pre-filled (not sent)", async () => {
    const calls = captureStreams();
    ep.getConversation.mockResolvedValue(switchedDetail({ topic_switch: true }));
    renderAsk("/ask/c/c-1");
    const turn1 = await screen.findByRole("region", { name: "Turn 2" });
    fireEvent.click(within(turn1).getByRole("button", { name: "Start new chat" }));
    await waitFor(() => expect(currentPath).toBe("/ask"));
    expect(screen.queryByRole("region", { name: /^Turn \d$/ })).toBeNull();
    expect((box() as HTMLTextAreaElement).value).toBe("What is the parental leave policy?");
    await waitFor(() => expect(document.activeElement).toBe(box()));
    expect(calls).toHaveLength(0);
    // asking now starts a NEW conversation: no conversation_id is sent
    fireEvent.click(screen.getByRole("button", { name: /^ask$/i }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].body.conversation_id).toBeUndefined();
    expect(calls[0].body.query).toBe("What is the parental leave policy?");
  });

  it("Dismiss hides the banner and it stays dismissed when the conversation is reopened", async () => {
    ep.getConversation.mockResolvedValue(switchedDetail({ topic_switch: true }));
    renderAsk("/ask/c/c-1");
    const turn1 = await screen.findByRole("region", { name: "Turn 2" });
    fireEvent.click(within(turn1).getByRole("button", { name: "Dismiss this notice" }));
    expect(screen.queryByRole("note", { name: "New topic" })).toBeNull();
    // the answer is untouched
    expect(within(turn1).getByText("Rated at 16 bar")).toBeTruthy();
    cleanup();
    renderAsk("/ask/c/c-1");
    await screen.findByRole("region", { name: "Turn 2" });
    expect(screen.queryByRole("note", { name: "New topic" })).toBeNull();
  });
});

describe("a personal conversation (PUS-P5-X1, PUS-P5-X2)", () => {
  const ADMIN: UserCtx = { user_id: "u1", display: "A", role: "admin", can_adjudicate: true };

  beforeEach(() => {
    lever(true);
    apiMock.mockImplementation(async (path: string) => {
      if (path === "/auth/me") return ADMIN;
      throw new Error(`unexpected ${path}`);
    });
  });

  it("control: in the team corpus an admin is offered Verify on a stored turn", async () => {
    renderAsk("/ask/c/c-1");
    expect(
      (await screen.findAllByRole("button", { name: /verify this answer/i })).length,
    ).toBeGreaterThan(0);
  });

  it("in scope mine there is no Verify button and no verifier read", async () => {
    pageScope = "mine";
    renderAsk("/ask/c/c-1");
    await waitFor(() => expect(ep.getConversation).toHaveBeenCalled());
    await screen.findAllByText(/Pump/);
    expect(screen.queryByRole("button", { name: /verify this answer/i })).toBeNull();
    expect(ep.getVerifyConfig).not.toHaveBeenCalled();
    expect(ep.listVerifications).not.toHaveBeenCalled();
  });
});

describe("Cancel stops the turn on the server (OI-807, R-142-147)", () => {
  /** Like captureStreams, and keeps each call's AbortSignal. */
  function captureWithSignal() {
    const calls: { body: AskRequestBody; h: AskHandlers; signal?: AbortSignal }[] = [];
    askStreamMock.mockImplementation((body, h, _f, opts) => {
      calls.push({ body: body as AskRequestBody, h, signal: opts?.signal });
      return new Promise<void>(() => {});
    });
    return calls;
  }

  it("after `meta`: Cancel aborts the read, POSTs the cancel for that trace and puts the question back", async () => {
    const calls = captureWithSignal();
    ep.cancelConversationTurn.mockResolvedValue("cancelled");
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    ask("What is the pump rated at?");
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-0", conversation_id: "c-new", turn_index: 0 });
    });
    expect((box() as HTMLTextAreaElement).value).toBe("");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(calls[0].signal?.aborted).toBe(true);
    await waitFor(() => expect(ep.cancelConversationTurn).toHaveBeenCalledWith("c-new", "t-0"));
    expect(screen.queryByRole("region", { name: "Turn in progress" })).toBeNull();
    expect((box() as HTMLTextAreaElement).value).toBe("What is the pump rated at?");
  });

  it("before `meta`: the read stays open (silently) until `meta` names the trace, then the cancel is sent", async () => {
    const calls = captureWithSignal();
    ep.cancelConversationTurn.mockResolvedValue("cancelled");
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    ask("What is the pump rated at?");
    await waitFor(() => expect(calls).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("region", { name: "Turn in progress" })).toBeNull();
    expect(calls[0].signal?.aborted).toBe(false);
    expect(ep.cancelConversationTurn).not.toHaveBeenCalled();
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-0", conversation_id: "c-new", turn_index: 0 });
    });
    expect(calls[0].signal?.aborted).toBe(true);
    expect(ep.cancelConversationTurn).toHaveBeenCalledWith("c-new", "t-0");
    // a late final of the cancelled run is ignored
    await act(async () => calls[0].h.onFinal?.(FINAL0));
    expect(screen.queryByText(/Rated at 16 bar/)).toBeNull();
  });

  it("a turn that finished before the cancel (409) is shown: the conversation is reloaded", async () => {
    const calls = captureWithSignal();
    ep.cancelConversationTurn.mockResolvedValue("finished");
    ep.getConversation.mockReturnValue(new Promise(() => {}));
    renderAsk();
    await screen.findByText(/Ask follow-ups to go deeper/);
    ask("What is the pump rated at?");
    await waitFor(() => expect(calls).toHaveLength(1));
    await act(async () => {
      calls[0].h.onMeta?.({ trace_id: "t-0", conversation_id: "c-new", turn_index: 0 });
    });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(ep.getConversation).toHaveBeenCalledWith("c-new"));
  });
});
