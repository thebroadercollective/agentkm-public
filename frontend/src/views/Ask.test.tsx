// Ask page (session 138 lane L-A). Rewritten from the Wave 6a Task A7 view tests: the page no longer renders
// draft text (OI-777) or replaced/flagged notices (OI-778). Each test that replaces an older one says so.
// The network is mocked at the api/endpoints/sse boundary; AnswerView and the sources rail render for real
// so the citation <-> source link is tested end to end.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AskHandlers } from "../api/sse";
import type { AskFinal, Citation, TraceRow, UserCtx } from "../api/types";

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
}));

import { ApiError, api, chunkView } from "../api/client";
import { type RequestScope, setRequestScope } from "../api/scope";
import { StaticScopeProvider } from "../components/scope/ScopeContext";
import * as endpoints from "../api/endpoints";
import { askStream } from "../api/sse";
import { Ask } from "./Ask";
import { HIDE_CITES_KEY, LAST_TRACE_KEY } from "./ask/storage";

const askStreamMock = vi.mocked(askStream);
const apiMock = vi.mocked(api);
const ep = vi.mocked(endpoints);

const ADMIN: UserCtx = { user_id: "u1", display: "U", role: "admin", can_adjudicate: true };
const USER: UserCtx = { user_id: "u2", display: "V", role: "user", can_adjudicate: false };

const CITES: Citation[] = [
  {
    cite_id: 1,
    kind: "page",
    ref_id: "page-1",
    title: "Pump P-1",
    page_kind: "entity",
    source_type: null,
    language: null,
    page: null,
    visual: false,
  },
  {
    cite_id: 2,
    kind: "chunk",
    ref_id: "chunk-2",
    title: "Pump manual",
    page_kind: null,
    source_type: "techdoc",
    language: "en",
    page: 4,
    visual: false,
  },
];

const FINAL: AskFinal = {
  answer_id: "a-1",
  status: "confirmed",
  markdown:
    "The pump is rated at 16 bar [1]. Seals are replaced yearly [2].\n\n> ℹ Coverage: 2 documents used; 0 more matched above the relevance floor and were not read. The search examined 9 passages from 3 documents.",
  citations: CITES,
  query_language: "en",
};

function trace(over: Partial<NonNullable<TraceRow["answer"]>> = {}, id = "t-9"): TraceRow {
  return {
    trace_id: id,
    user_id: "u1",
    query: "What is the stored question?",
    router: {} as TraceRow["router"],
    stages: {} as TraceRow["stages"],
    selected: [],
    answer_id: "a-9",
    answer: {
      answer_id: "a-9",
      markdown: "Stored answer text [1]. More [2].",
      status: "flagged",
      answer_language: "ru",
      answer_language_requested: "auto",
      created_at: "2026-11-01T20:13:00Z",
      composer_version: "v",
      coverage: null,
      citations: CITES,
      citations_reason: "reconstructed",
      tensions_rendered: [],
      post_check: { coverage: { used: [] } } as unknown as NonNullable<
        TraceRow["answer"]
      >["post_check"],
      ...over,
    },
  };
}

let user: UserCtx = ADMIN;

beforeEach(() => {
  user = ADMIN;
  pageScope = "corpus";
  setRequestScope("corpus");
  apiMock.mockImplementation(async (path: string) => {
    if (path === "/auth/me") return user;
    if (path.startsWith("/pages/"))
      return { page_id: "page-1", markdown: "Lead [[c:x]].", title: "Pump P-1", kind: "entity" };
    throw new Error(`unexpected ${path}`);
  });
  vi.mocked(chunkView).mockResolvedValue({
    text: "before THE SPAN after",
    char_start: 7,
    char_end: 15,
    doc_id: "d2",
    doc_title: "Pump manual",
    page: 4,
    language: "en",
    visual: false,
    page_image_url: null,
  });
  ep.getAnswerLanguages.mockResolvedValue({
    default: "auto",
    languages: [
      { code: "ru", name: "Russian", native: "Русский" },
      { code: "en", name: "English", native: "English" },
      { code: "zh", name: "Chinese", native: "中文" },
    ],
  });
  ep.getVerifyConfig.mockResolvedValue({
    enabled: false,
    external: false,
    provider: null,
    include_sources: true,
  });
  ep.listVerifications.mockResolvedValue([]);
  ep.listSaved.mockResolvedValue([]);
  ep.getTrace.mockResolvedValue(trace());
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  window.sessionStorage.clear();
  window.localStorage.clear();
});

let currentPath = "";
function LocationProbe() {
  currentPath = useLocation().pathname;
  return null;
}

/** PUS-P5-X1: the scope the page is rendered in (corpus unless a test sets it). */
let pageScope: RequestScope = "corpus";

function renderAsk(path = "/ask") {
  return render(
    <StaticScopeProvider scope={pageScope}>
      <MemoryRouter initialEntries={[path]}>
        <LocationProbe />
        <Routes>
          <Route path="/ask" element={<Ask />} />
          <Route path="/ask/:traceId" element={<Ask />} />
          <Route path="/inspector/:traceId" element={<p>inspector</p>} />
        </Routes>
      </MemoryRouter>
    </StaticScopeProvider>,
  );
}

async function submit(query = "what is steel?"): Promise<AskHandlers> {
  let handlers: AskHandlers | undefined;
  askStreamMock.mockImplementation(async (_q, h) => {
    handlers = h;
  });
  renderAsk();
  fireEvent.change(screen.getByRole("textbox", { name: "Ask the corpus" }), {
    target: { value: query },
  });
  fireEvent.click(screen.getByRole("button", { name: /^ask$/i }));
  await waitFor(() => expect(handlers).toBeDefined());
  return handlers!;
}

const stepStatus = (label: string) =>
  within(screen.getByRole("list", { name: "Answer progress" }))
    .getByText(label)
    .closest("li")
    ?.getAttribute("data-status");

describe("Ask — empty state and composer", () => {
  // replaces "shows an empty-state placeholder before any question is asked"
  it("centres the composer with an orientation line and example prompts", async () => {
    renderAsk();
    expect(screen.getByRole("heading", { name: "Ask the corpus" })).toBeTruthy();
    const box = screen.getByRole("textbox", { name: "Ask the corpus" });
    expect(screen.getByTestId("ask-placeholder").textContent).toMatch(/^Ask the corpus… \/ /);
    const examples = screen.getByLabelText("Example questions");
    fireEvent.click(within(examples).getAllByRole("button")[1]);
    expect((box as HTMLTextAreaElement).value).toMatch(/документ/);
    expect(screen.queryByTestId("ask-placeholder")).toBeNull();
  });

  it("offers Auto plus the supported answer languages and sends the chosen one (OI-780)", async () => {
    askStreamMock.mockResolvedValue(undefined);
    renderAsk();
    const select = screen.getByRole("combobox", { name: /answer in/i }) as HTMLSelectElement;
    await waitFor(() => expect(select.options.length).toBe(4));
    expect(select.value).toBe("auto");
    expect(Array.from(select.options).map((o) => o.value)).toEqual(["auto", "ru", "en", "zh"]);
    fireEvent.change(select, { target: { value: "zh" } });
    fireEvent.change(screen.getByRole("textbox", { name: "Ask the corpus" }), {
      target: { value: "q?" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^ask$/i }));
    await waitFor(() => expect(askStreamMock).toHaveBeenCalled());
    expect(askStreamMock.mock.calls[0][0]).toEqual({ query: "q?", answer_language: "zh" });
  });
});

describe("Ask — while the answer is made (OI-777)", () => {
  // replaces "shows a composing indicator and a dimmed draft answer while streaming"
  it("shows the question and a stage stepper, and never renders draft text", async () => {
    const h = await submit("what is steel?");
    act(() => {
      h.onProgress?.({ stage: "retrieving" });
      h.onMeta?.({ trace_id: "t-1" });
      h.onToken?.({ delta: "Steel melts at a secret draft temperature" });
    });
    expect(screen.getByRole("heading", { name: "what is steel?" })).toBeTruthy();
    expect(screen.queryByText(/secret draft/)).toBeNull();
    expect(stepStatus("Writing")).toBe("active");
    expect(screen.getByText(/characters drafted/)).toBeTruthy();
    expect(screen.queryByText("Verified answer")).toBeNull();
  });

  // replaces "renders the streamed progress stage in place of the static indicator",
  // "says the model is reasoning, with a running count, until the answer streams (OI-404)" and
  // "announces the non-streamed regeneration as revising (OI-404)"
  it("walks Searching -> Reasoning (count) -> Writing -> Revising -> Checking citations", async () => {
    const h = await submit();
    expect(stepStatus("Searching")).toBe("active");
    act(() => h.onProgress?.({ stage: "composing" }));
    expect(stepStatus("Searching")).toBe("done");
    expect(stepStatus("Reasoning")).toBe("active");
    act(() => h.onProgress?.({ stage: "reasoning", reasoning_chars: 1905 }));
    expect(screen.getByText("1,905 characters of reasoning")).toBeTruthy();
    act(() => h.onToken?.({ delta: "x" }));
    expect(stepStatus("Reasoning")).toBe("done");
    act(() => h.onProgress?.({ stage: "revising" }));
    expect(stepStatus("Revising")).toBe("active");
    act(() => h.onProgress?.({ stage: "checking" }));
    expect(stepStatus("Checking citations")).toBe("active");
    expect(screen.getByRole("status", { name: "" }).textContent).toBe("Checking citations");
  });

  // replaces "keeps the static composing indicator when no progress frame arrives"
  it("tolerates a stream with no progress frames (Searching stays active, then Writing)", async () => {
    const h = await submit();
    expect(stepStatus("Searching")).toBe("active");
    act(() => h.onToken?.({ delta: "draft" }));
    expect(stepStatus("Reasoning")).toBe("skipped");
    expect(stepStatus("Writing")).toBe("active");
  });
});

describe("Ask — the verified answer", () => {
  // replaces "swaps to the verified final answer and clears the draft state"
  it("renders only the final answer under 'Verified answer', with the coverage note split off", async () => {
    const h = await submit();
    act(() => {
      h.onMeta?.({ trace_id: "t-42" });
      h.onToken?.({ delta: "draft text" });
      h.onFinal?.(FINAL);
    });
    expect(await screen.findByText("Verified answer")).toBeTruthy();
    expect(screen.queryByText(/draft text/)).toBeNull();
    expect(screen.getByText(/The pump is rated at 16 bar/)).toBeTruthy();
    expect(screen.getByText(/^Coverage: 2 documents used/)).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Answer progress" })).toBeNull();
  });

  // replaces "shows a warning notice when the post-check replaced the draft" (OI-778 removes the notice)
  for (const status of ["replaced", "flagged"] as const) {
    it(`a ${status} answer still says 'Verified answer' and shows no draft-failure notice (OI-778)`, async () => {
      const h = await submit();
      act(() => h.onFinal?.({ ...FINAL, status }));
      expect(await screen.findByText("Verified answer")).toBeTruthy();
      expect(screen.queryByText(/regenerated|were removed/i)).toBeNull();
    });
  }

  // replaces "Ask inspect link > links to /inspector/:traceId after the meta event"
  it("offers Inspect for the trace, moves to /ask/:traceId and remembers it for /ask (OI-783)", async () => {
    const h = await submit();
    act(() => {
      h.onMeta?.({ trace_id: "t-42" });
      h.onFinal?.(FINAL);
    });
    const link = await screen.findByRole("link", { name: /inspect/i });
    expect(link.getAttribute("href")).toBe("/inspector/t-42");
    await waitFor(() => expect(currentPath).toBe("/ask/t-42"));
    expect(window.sessionStorage.getItem(LAST_TRACE_KEY)).toBe("t-42");
    // the live answer is kept (no refetch of the trace we just delivered)
    expect(ep.getTrace).not.toHaveBeenCalled();
    expect(screen.getByText(/The pump is rated at 16 bar/)).toBeTruthy();
  });

  // replaces "shows an accessible error alert when the stream errors" and
  // "keeps a partial draft dimmed (not verified-looking) when the stream errors mid-token"
  it("an error shows an alert and Try again, and never shows the partial draft", async () => {
    const h = await submit("q1");
    act(() => {
      h.onToken?.({ delta: "partial unverified" });
      h.onError?.({ detail: "upstream timeout" });
    });
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/upstream timeout/);
    expect(screen.queryByText(/partial unverified/)).toBeNull();
    expect(stepStatus("Writing")).toBe("failed");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(askStreamMock).toHaveBeenCalledTimes(2));
    expect(askStreamMock.mock.calls[1][0]).toEqual({ query: "q1", answer_language: "auto" });
  });
});

describe("Ask — citations and sources", () => {
  async function answered() {
    const h = await submit();
    act(() => {
      h.onMeta?.({ trace_id: "t-42" });
      h.onFinal?.(FINAL);
    });
    await screen.findByText("Verified answer");
  }

  it("lists one source per delivered citation", async () => {
    await answered();
    const list = screen.getByRole("list", { name: "Sources" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    expect(await within(list).findByText("THE SPAN")).toBeTruthy();
  });

  it("clicking a mark lights its source; hovering a source emphasises its marks", async () => {
    await answered();
    const mark = screen.getByRole("button", { name: "Source 2: Pump manual" });
    fireEvent.click(mark);
    const entry = document.getElementById("source-2")!;
    expect(
      within(entry)
        .getByRole("button", { name: /Pump manual/ })
        .getAttribute("aria-pressed"),
    ).toBe("true");
    expect(mark.getAttribute("aria-pressed")).toBe("true");
    fireEvent.mouseEnter(document.getElementById("source-1")!);
    const one = screen.getByRole("button", { name: "Source 1: Pump P-1" });
    expect(one.className).toMatch(/markHover/);
    fireEvent.mouseLeave(document.getElementById("source-1")!);
    expect(one.className).not.toMatch(/markHover/);
  });

  it("Hide citations hides the marks (display only) and is remembered (OI-786)", async () => {
    await answered();
    const toggle = screen.getByRole("button", { name: "Hide citations" });
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    expect(document.querySelector('[data-hide-citations="true"]')).toBeTruthy();
    expect(window.localStorage.getItem(HIDE_CITES_KEY)).toBe("1");
    expect(screen.getByRole("list", { name: "Sources" })).toBeTruthy();
  });

  it("Copy text / Copy Markdown copy the answer without sourcing (OI-786)", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await answered();
    fireEvent.click(screen.getByRole("button", { name: "Copy text" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(writeText.mock.calls[0][0]).toBe(
      "The pump is rated at 16 bar. Seals are replaced yearly.",
    );
    fireEvent.click(screen.getByRole("button", { name: "Copy Markdown" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(2));
    expect(writeText.mock.calls[1][0]).not.toMatch(/\[\d\]|Coverage|Verified/);
  });

  it("Save asks for a name, POSTs /saved and shows Saved (OI-784)", async () => {
    ep.saveAnswer.mockResolvedValue({
      trace_id: "t-42",
      name: "Pump rating",
      created_at: "",
      query: "",
      ts: "",
      has_answer: true,
    });
    const changed = vi.fn();
    window.addEventListener("km:threads-changed", changed);
    await answered();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const dialog = await screen.findByRole("dialog");
    const input = within(dialog).getByRole("textbox", { name: "Name" }) as HTMLInputElement;
    expect(input.value).toBe("what is steel?");
    fireEvent.change(input, { target: { value: "Pump rating" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(ep.saveAnswer).toHaveBeenCalledWith("t-42", "Pump rating"));
    expect(await screen.findByRole("button", { name: "Saved" })).toBeTruthy();
    expect(changed).toHaveBeenCalled();
    window.removeEventListener("km:threads-changed", changed);
  });
});

describe("Ask — Verify this answer (OI-785)", () => {
  async function answered() {
    const h = await submit();
    act(() => {
      h.onMeta?.({ trace_id: "t-42" });
      h.onFinal?.(FINAL);
    });
    await screen.findByText("Verified answer");
  }

  it("is disabled with a short reason when no verifier is configured", async () => {
    await answered();
    const btn = await screen.findByRole("button", { name: /verify this answer/i });
    await waitFor(() =>
      expect(screen.getByText(/No second-opinion model is configured/)).toBeTruthy(),
    );
    expect((btn as HTMLButtonElement).disabled).toBe(true);
  });

  it("is disabled with a reason when the server has no verify endpoint", async () => {
    ep.getVerifyConfig.mockRejectedValue(new ApiError(404, "Not Found"));
    await answered();
    expect(await screen.findByText(/not available on this server yet/)).toBeTruthy();
  });

  it("is not offered to a non-admin", async () => {
    user = USER;
    await answered();
    expect(screen.queryByRole("button", { name: /verify this answer/i })).toBeNull();
  });

  it("is hidden on a personal answer, even for an admin, and nothing about it is read (PUS-P5-X1)", async () => {
    pageScope = "mine";
    await answered();
    expect(screen.queryByRole("button", { name: /verify this answer/i })).toBeNull();
    expect(ep.getVerifyConfig).not.toHaveBeenCalled();
    expect(ep.listVerifications).not.toHaveBeenCalled();
  });

  it("confirms before sending to an external provider, then shows a second opinion (never 'verified')", async () => {
    ep.getVerifyConfig.mockResolvedValue({
      enabled: true,
      external: true,
      provider: "Acme Cloud",
      include_sources: true,
    });
    ep.verifyAnswer.mockResolvedValue({
      verification_id: "v1",
      trace_id: "t-42",
      created_at: "2026-11-02T00:00:00Z",
      actor: "u1",
      alias: "km-verify",
      engine_identity: "acme-model-1",
      external: true,
      provider: "Acme Cloud",
      include_sources: true,
      verdicts: [
        {
          claim: "Rated at 16 bar",
          cite_ids: [1],
          accuracy: "yes",
          correction: null,
          indeterminate_reason: null,
          accuracy_note: "",
          relevance: "yes",
          relevance_note: "",
        },
      ],
      schema: "verifier-v2",
      summary: null,
      parse_error: false,
    });
    await answered();
    const btn = await screen.findByRole("button", { name: /verify this answer/i });
    await waitFor(() => expect((btn as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(btn);
    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toMatch(
      /sends the question, the answer and the cited passages to Acme Cloud, outside your network/,
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "Send to Acme Cloud" }));
    const panel = await screen.findByRole("region", { name: "Second opinion" });
    expect(panel.textContent).toContain("Second opinion from Acme Cloud · acme-model-1");
    expect(panel.textContent).toContain("Accurate");
    expect(panel.textContent).toContain("Relevant");
    expect(panel.textContent).not.toMatch(/\bverified\b/i);
  });
});

describe("Ask — stored answers (OI-783)", () => {
  it("/ask/:traceId renders the stored answer exactly as delivered", async () => {
    renderAsk("/ask/t-9");
    expect(
      await screen.findByRole("heading", { name: "What is the stored question?" }),
    ).toBeTruthy();
    expect(screen.getByText("Verified answer")).toBeTruthy();
    expect(screen.getByText(/Answered in Russian/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Source 1: Pump P-1" })).toBeTruthy();
    expect(ep.getTrace).toHaveBeenCalledWith("t-9");
    expect(window.sessionStorage.getItem(LAST_TRACE_KEY)).toBe("t-9");
  });

  it("an older answer with citations=null shows plain marks and the visible note", async () => {
    ep.getTrace.mockResolvedValue(
      trace({ citations: null, citations_reason: "not_reconstructible" }),
    );
    renderAsk("/ask/t-9");
    expect(
      await screen.findByText(/Sources for this older answer can't be reconstructed/),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Source \d/ })).toBeNull();
    expect(document.querySelectorAll("[data-cite]")).toHaveLength(2);
    expect(screen.queryByRole("list", { name: "Sources" })).toBeNull();
  });

  it("a trace the user cannot see says so", async () => {
    ep.getTrace.mockRejectedValue(new ApiError(404, "not found"));
    renderAsk("/ask/t-x");
    expect(await screen.findByText(/No answer with this trace ID is visible to you/)).toBeTruthy();
  });

  it("returning to /ask restores the last answer from the session pointer", async () => {
    window.sessionStorage.setItem(LAST_TRACE_KEY, "t-9");
    renderAsk("/ask");
    await waitFor(() => expect(currentPath).toBe("/ask/t-9"));
    expect(
      await screen.findByRole("heading", { name: "What is the stored question?" }),
    ).toBeTruthy();
  });

  it("New question clears the pointer and returns to the empty composer", async () => {
    renderAsk("/ask/t-9");
    await screen.findByText("Verified answer");
    fireEvent.click(screen.getByRole("button", { name: "New question" }));
    await waitFor(() => expect(currentPath).toBe("/ask"));
    expect(window.sessionStorage.getItem(LAST_TRACE_KEY)).toBeNull();
    expect(screen.getByRole("heading", { name: "Ask the corpus" })).toBeTruthy();
  });

  it("Open by trace ID accepts an id or a link and opens /ask/:id", async () => {
    renderAsk();
    fireEvent.click(screen.getByRole("button", { name: "Open by trace ID" }));
    const dialog = await screen.findByRole("dialog");
    const input = within(dialog).getByRole("textbox");
    fireEvent.change(input, { target: { value: "not an id" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Open" }));
    expect(within(dialog).getByRole("alert").textContent).toMatch(/not a trace ID/);
    fireEvent.change(input, {
      target: { value: "http://x/inspector/0B9D2C7E-5A41-4C3E-9F1A-2D6E8B7C4A10" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Open" }));
    await waitFor(() => expect(currentPath).toBe("/ask/0b9d2c7e-5a41-4c3e-9f1a-2d6e8b7c4a10"));
  });
});

// --- Session 138 lane L-FIX: folds of the frontend Fable review r1 ------------------------------------------------
describe("Ask — L-FIX review folds", () => {
  it("M1: the composer precedes the sources rail in DOM order, with a Skip to question link", async () => {
    renderAsk("/ask/t-9");
    await screen.findByText("Verified answer");
    const form = screen.getByRole("form", { name: "Ask a question" });
    const aside = await screen.findByRole("complementary", { name: "Sources" });
    expect(form.compareDocumentPosition(aside) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "Skip to question" }));
    expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Ask the corpus" }));
  });

  it("M2: an empty-selection answer is labelled 'No answer found in the corpus', never 'Verified answer'", async () => {
    const h = await submit();
    act(() => {
      h.onMeta?.({ trace_id: "t-0" });
      h.onFinal?.({
        ...FINAL,
        markdown: "The corpus does not contain information that answers this question.",
        citations: [],
      });
    });
    expect(await screen.findByText("No answer found in the corpus")).toBeTruthy();
    expect(screen.queryByText("Verified answer")).toBeNull();
    // the actions stay
    expect(screen.getByRole("button", { name: "Copy text" })).toBeTruthy();
  });

  it("M2: a stored post_check.empty_selection answer gets the neutral label too", async () => {
    ep.getTrace.mockResolvedValue(
      trace({
        markdown: "Корпус не содержит информации, позволяющей ответить на этот вопрос.",
        citations: [],
        status: "confirmed",
        post_check: { empty_selection: true } as unknown as NonNullable<
          TraceRow["answer"]
        >["post_check"],
      }),
    );
    renderAsk("/ask/t-9");
    expect(await screen.findByText("No answer found in the corpus")).toBeTruthy();
    expect(screen.queryByText("Verified answer")).toBeNull();
  });

  it("M3: a flagged answer keeps 'Verified answer', renders no empty table and no withheld notice", async () => {
    ep.getTrace.mockResolvedValue(
      trace({
        status: "flagged",
        markdown: "Shifts below [1].\n\n| Row | Shift |\n| --- | --- |\n\nMore [2].",
      }),
    );
    renderAsk("/ask/t-9");
    expect(await screen.findByText("Verified answer")).toBeTruthy();
    expect(document.querySelector("table")).toBeNull();
    expect(screen.queryByText(/withheld|were removed/i)).toBeNull();
  });

  it("M4: the rail shows the cited sources first and the rest collapsed", async () => {
    ep.getTrace.mockResolvedValue(trace({ markdown: "Only the manual is cited [2]." }));
    renderAsk("/ask/t-9");
    await screen.findByText("Verified answer");
    const cited = screen.getByRole("list", { name: /Cited/ });
    expect(
      within(cited)
        .getAllByRole("listitem")
        .map((li) => li.id),
    ).toEqual(["source-2"]);
    expect(
      screen.getByRole("button", { name: /Also in context/ }).getAttribute("aria-expanded"),
    ).toBe("false");
    expect(document.getElementById("source-1")).toBeNull();
  });

  it("m8: a reconstructed answer carries a quiet 'Sources rebuilt from the trace' line", async () => {
    renderAsk("/ask/t-9");
    expect(await screen.findByText("Sources rebuilt from the trace")).toBeTruthy();
  });

  it("m1: Cancel aborts the running ask; its late final is ignored", async () => {
    // the stream stays open (a real ask resolves only at its final / error)
    let h: AskHandlers | undefined;
    askStreamMock.mockImplementation((_q, hh) => {
      h = hh;
      return new Promise<void>(() => {});
    });
    renderAsk();
    fireEvent.change(screen.getByRole("textbox", { name: "Ask the corpus" }), {
      target: { value: "q-cancel" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^ask$/i }));
    await waitFor(() => expect(h).toBeDefined());
    act(() => h!.onMeta?.({ trace_id: "t-77" }));
    const opts = askStreamMock.mock.calls[0][3] as { signal?: AbortSignal } | undefined;
    expect(opts?.signal?.aborted).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(opts?.signal?.aborted).toBe(true);
    act(() => h!.onFinal?.(FINAL));
    expect(screen.queryByText("Verified answer")).toBeNull();
    expect(screen.getByRole("heading", { name: "Ask the corpus" })).toBeTruthy();
    expect(currentPath).toBe("/ask");
  });

  it("m12: a new ask from /ask/<old> moves the URL to /ask and clears the restore pointer", async () => {
    let handlers: AskHandlers | undefined;
    askStreamMock.mockImplementation(async (_q, hh) => {
      handlers = hh;
    });
    renderAsk("/ask/t-9");
    await screen.findByText("Verified answer");
    expect(window.sessionStorage.getItem(LAST_TRACE_KEY)).toBe("t-9");
    fireEvent.change(screen.getByRole("textbox", { name: "Ask the corpus" }), {
      target: { value: "fails?" },
    });
    fireEvent.click(screen.getByRole("button", { name: /^ask$/i }));
    await waitFor(() => expect(handlers).toBeDefined());
    await waitFor(() => expect(currentPath).toBe("/ask"));
    expect(window.sessionStorage.getItem(LAST_TRACE_KEY)).toBeNull();
    act(() => handlers!.onError?.({ detail: "boom" }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(currentPath).toBe("/ask");
  });

  it("m7: Copy text keeps a bracketed number that is not a delivered cite", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    ep.getTrace.mockResolvedValue(trace({ markdown: "Built in [2024] and rated [1]." }));
    renderAsk("/ask/t-9");
    await screen.findByText("Verified answer");
    fireEvent.click(screen.getByRole("button", { name: "Copy text" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(writeText.mock.calls[0][0]).toBe("Built in [2024] and rated.");
  });

  it("m9: a tension pole's source mark opens the answer's sources drawer", async () => {
    ep.getAnswerSources.mockResolvedValue({
      trace_id: "t-9",
      marker: "claim:c-7",
      sources: [],
      truncated: false,
    });
    ep.getTrace.mockResolvedValue(
      trace({
        markdown:
          "Rated [1].\n\n> ⚖ **Conflicting sources:** pressure\n> - **5 MPa** — Doc A, authority tier 1 [[claim:c-7]]\n> - **7 MPa** — Doc B, authority tier 2 [[claim:c-8]]",
      }),
    );
    renderAsk("/ask/t-9");
    await screen.findByText("Verified answer");
    fireEvent.click(screen.getByRole("button", { name: /Sources for this value: Doc A/ }));
    expect(await screen.findByRole("dialog", { name: "Sources" })).toBeTruthy();
    await waitFor(() => expect(ep.getAnswerSources).toHaveBeenCalledWith("t-9", "claim:c-7"));
  });
});
