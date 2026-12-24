// Session 141 lane UISHELL: the conversation wrappers (API-CONTRACT v1 §3) and the SSE additions (§2) — the
// `interpretation` event and the 409 "still running" detail. Single-shot behaviour stays pinned by sse.test.ts.
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  conversationExportUrl,
  getConversation,
  listConversations,
  patchConversation,
} from "./endpoints";
import { askStream } from "./sse";
import type { AskFinal, AskInterpretation } from "./types";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function stubFetch(body: unknown = {}): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(jsonResponse(body)));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function sseResponse(chunks: string[], status = 200): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const c of chunks) controller.enqueue(encoder.encode(c));
      controller.close();
    },
  });
  return new Response(body, { status, headers: { "Content-Type": "text/event-stream" } });
}

describe("conversation wrappers (API-CONTRACT v1 §3)", () => {
  it("listConversations sends only the flags that are set, in the contract's spelling", async () => {
    const f = stubFetch([]);
    await listConversations();
    await listConversations({ archived: true, starred: false, limit: 50, mine: false });
    await listConversations({ starred: true });
    expect(f.mock.calls.map((c) => c[0])).toEqual([
      "/conversations",
      "/conversations?archived=1&starred=0&limit=50&mine=false",
      "/conversations?starred=1",
    ]);
  });

  it("getConversation GETs /conversations/{id} with the id encoded", async () => {
    const f = stubFetch({});
    await getConversation("a/b");
    expect(f).toHaveBeenCalledWith("/conversations/a%2Fb", expect.anything());
  });

  it("patchConversation PATCHes the given fields only", async () => {
    const f = stubFetch({});
    await patchConversation("c-1", { starred: true });
    expect(f).toHaveBeenCalledWith(
      "/conversations/c-1",
      expect.objectContaining({ method: "PATCH", body: JSON.stringify({ starred: true }) }),
    );
  });

  it("conversationExportUrl names the whole conversation or one turn", () => {
    expect(conversationExportUrl("c-1")).toBe("/conversations/c-1/export.md");
    expect(conversationExportUrl("c-1", 0)).toBe("/conversations/c-1/export.md?turn=0");
  });
});

const READING: AskInterpretation = {
  kind: "drilldown",
  standalone_query: "pump P-1 seal replacement interval",
  focus_cites: [3, 5],
  focus_turn: 0,
  correction: false,
  degraded: false,
};

const FINAL: AskFinal = {
  answer_id: "a1",
  status: "confirmed",
  markdown: "Seals yearly [3].",
  citations: [],
  query_language: "en",
  conversation_id: "c-1",
  turn_index: 1,
  attempt: 1,
  turn_kind: "drilldown",
  sources_added: [],
};

describe("askStream conversation additions (API-CONTRACT v1 §2)", () => {
  it("dispatches `interpretation` between meta and the answer, in stream order", async () => {
    const fetchFn = vi
      .fn()
      .mockResolvedValue(
        sseResponse([
          'event: meta\ndata: {"trace_id":"t2","conversation_id":"c-1","turn_index":1,"attempt":1}\n\n',
          'event: progress\ndata: {"stage":"interpreting"}\n\n',
          `event: interpretation\ndata: ${JSON.stringify(READING)}\n\n`,
          'event: progress\ndata: {"stage":"retrieving"}\n\n',
          `event: final\ndata: ${JSON.stringify(FINAL)}\n\n`,
        ]),
      );
    const seen: string[] = [];
    let reading: AskInterpretation | null = null;
    await askStream(
      { query: "more on [3]", conversation_id: "c-1" },
      {
        onMeta: (m) => seen.push(`meta:${m.conversation_id}:${m.turn_index}`),
        onProgress: (p) => seen.push(`progress:${p.stage}`),
        onInterpretation: (i) => {
          seen.push("interpretation");
          reading = i;
        },
        onFinal: () => seen.push("final"),
        onError: (e) => seen.push(`error:${e.detail}`),
      },
      fetchFn,
    );
    expect(seen).toEqual([
      "meta:c-1:1",
      "progress:interpreting",
      "interpretation",
      "progress:retrieving",
      "final",
    ]);
    expect(reading).toEqual(READING);
  });

  it("sends the conversation fields it is given and nothing it is not", async () => {
    const fetchFn = vi
      .fn()
      .mockImplementation(() =>
        Promise.resolve(sseResponse([`event: final\ndata: ${JSON.stringify(FINAL)}\n\n`])),
      );
    await askStream({ query: "q", conversation_id: "c-1" }, {}, fetchFn);
    await askStream(
      { query: "q", conversation_id: "c-1", retry_of_trace_id: "t-1", answer_language: "ru" },
      {},
      fetchFn,
    );
    await askStream({ query: "", conversation_id: "c-1", action: "consolidate" }, {}, fetchFn);
    await askStream({ query: "q", conversation_id: "c-1", answer_language: "auto" }, {}, fetchFn);
    await askStream({ query: "q", conversation_id: null, answer_language: "auto" }, {}, fetchFn);
    const bodies = fetchFn.mock.calls.map((c) => JSON.parse((c[1] as RequestInit).body as string));
    expect(bodies).toEqual([
      { query: "q", conversation_id: "c-1" },
      { query: "q", conversation_id: "c-1", retry_of_trace_id: "t-1", answer_language: "ru" },
      { query: "", conversation_id: "c-1", action: "consolidate" },
      // An existing conversation's turn keeps an explicit "auto" (a one-turn override of the stored language);
      { query: "q", conversation_id: "c-1", answer_language: "auto" },
      // a NEW conversation (no id yet) drops it as today (absent = auto).
      { query: "q", conversation_id: null },
    ]);
  });

  it("a 409 surfaces the server's detail; other statuses keep today's HTTP <n> text", async () => {
    const conflict = new Response(
      JSON.stringify({ detail: "a turn of this conversation is still running", trace_id: "t-9" }),
      { status: 409, headers: { "Content-Type": "application/json" } },
    );
    const errors: string[] = [];
    await askStream(
      { query: "q", conversation_id: "c-1" },
      { onError: (e) => errors.push(e.detail) },
      vi.fn().mockResolvedValue(conflict),
    );
    await askStream(
      "q",
      { onError: (e) => errors.push(e.detail) },
      vi.fn().mockResolvedValue(new Response("nope", { status: 409 })),
    );
    await askStream(
      "q",
      { onError: (e) => errors.push(e.detail) },
      vi.fn().mockResolvedValue(jsonResponse({ detail: "bad" }, 422)),
    );
    expect(errors).toEqual([
      "a turn of this conversation is still running",
      "a turn of this conversation is still running",
      "HTTP 422",
    ]);
  });

  it("a malformed interpretation frame is reported as an error, never delivered", async () => {
    const errors: string[] = [];
    await askStream(
      "q",
      {
        onInterpretation: () => errors.push("interpretation?"),
        onError: (e) => errors.push(e.detail),
      },
      vi
        .fn()
        .mockResolvedValue(
          sseResponse([
            "event: interpretation\ndata: {not json\n\n",
            `event: final\ndata: ${JSON.stringify(FINAL)}\n\n`,
          ]),
        ),
    );
    expect(errors[0]).toBe("malformed interpretation event");
  });
});
