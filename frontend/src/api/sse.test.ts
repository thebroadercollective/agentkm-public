import { afterEach, describe, expect, it, vi } from "vitest";

import { navigation } from "./client";
import { askStream, createSSEParser } from "./sse";
import type { AskFinal } from "./types";

afterEach(() => {
  vi.restoreAllMocks();
});

function collect() {
  const events: Array<{ event: string; data: string }> = [];
  const parser = createSSEParser((event, data) => events.push({ event, data }));
  return { events, parser };
}

describe("createSSEParser", () => {
  it("parses a single complete frame", () => {
    const { events, parser } = collect();
    parser.feed('event: meta\ndata: {"trace_id":"t1"}\n\n');
    expect(events).toEqual([{ event: "meta", data: '{"trace_id":"t1"}' }]);
  });

  it("handles an event split across arbitrary chunk boundaries", () => {
    const { events, parser } = collect();
    const frame = 'event: token\ndata: {"delta":"Привет"}\n\n';
    for (const ch of frame) parser.feed(ch); // one char at a time
    expect(events).toEqual([{ event: "token", data: '{"delta":"Привет"}' }]);
  });

  it("handles multiple events in one chunk (multi-event frame)", () => {
    const { events, parser } = collect();
    parser.feed(
      'event: token\ndata: {"delta":"a"}\n\n' +
        'event: token\ndata: {"delta":"b"}\n\n' +
        'event: final\ndata: {"answer_id":"x"}\n\n',
    );
    expect(events.map((e) => e.event)).toEqual(["token", "token", "final"]);
    expect(events[1].data).toBe('{"delta":"b"}');
  });

  it("ignores comment lines (heartbeats) and keeps data containing colons", () => {
    const { events, parser } = collect();
    parser.feed(': ping\n\nevent: token\ndata: {"delta":"a: b"}\n\n');
    expect(events).toEqual([{ event: "token", data: '{"delta":"a: b"}' }]);
  });

  it("joins multi-line data fields with newlines", () => {
    const { events, parser } = collect();
    parser.feed("event: token\ndata: line1\ndata: line2\n\n");
    expect(events).toEqual([{ event: "token", data: "line1\nline2" }]);
  });

  it("tolerates CRLF line endings", () => {
    const { events, parser } = collect();
    parser.feed('event: meta\r\ndata: {"trace_id":"t9"}\r\n\r\n');
    expect(events).toEqual([{ event: "meta", data: '{"trace_id":"t9"}' }]);
  });

  it("handles a CRLF pair split across a chunk boundary", () => {
    const { events, parser } = collect();
    parser.feed("event: meta\r");
    parser.feed('\ndata: {"trace_id":"t10"}\r\n\r');
    parser.feed("\n");
    expect(events).toEqual([{ event: "meta", data: '{"trace_id":"t10"}' }]);
  });
});

function sseResponse(chunks: string[], status = 200): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const c of chunks) controller.enqueue(encoder.encode(c));
      controller.close();
    },
  });
  return new Response(body, {
    status,
    headers: { "Content-Type": "text/event-stream" },
  });
}

const FINAL: AskFinal = {
  answer_id: "a1",
  status: "confirmed",
  markdown: "Answer. [1]",
  citations: [],
  query_language: "en",
};

describe("askStream", () => {
  it("POSTs the query and dispatches meta/token/final handlers in order", async () => {
    const chunks = [
      'event: meta\ndata: {"trace_id":"t1"}\n\n',
      'event: token\ndata: {"delta":"Ans"}\n\nevent: token\ndata: {"delta":"wer"}\n\n',
      `event: final\ndata: ${JSON.stringify(FINAL)}\n\n`,
    ];
    const fetchFn = vi.fn().mockResolvedValue(sseResponse(chunks));
    const seen: string[] = [];
    let final: AskFinal | null = null;
    await askStream(
      "what is X?",
      {
        onMeta: (m) => seen.push(`meta:${m.trace_id}`),
        onToken: (t) => seen.push(`token:${t.delta}`),
        onFinal: (f) => {
          seen.push("final");
          final = f;
        },
        onError: (e) => seen.push(`error:${e.detail}`),
      },
      fetchFn,
    );
    expect(fetchFn).toHaveBeenCalledWith(
      "/ask",
      expect.objectContaining({
        method: "POST",
        credentials: "include",
        body: JSON.stringify({ query: "what is X?" }),
      }),
    );
    expect(seen).toEqual(["meta:t1", "token:Ans", "token:wer", "final"]);
    expect(final).toEqual(FINAL);
  });

  it("sends an explicit answer_language and omits auto (byte-identical body, OI-780)", async () => {
    const final = [`event: final\ndata: ${JSON.stringify(FINAL)}\n\n`];
    const fetchFn = vi.fn().mockImplementation(() => Promise.resolve(sseResponse(final)));
    await askStream({ query: "q", answer_language: "ru" }, {}, fetchFn);
    await askStream({ query: "q", answer_language: "auto" }, {}, fetchFn);
    await askStream({ query: "q" }, {}, fetchFn);
    const bodies = fetchFn.mock.calls.map((c) => (c[1] as RequestInit).body);
    expect(bodies).toEqual([
      JSON.stringify({ query: "q", answer_language: "ru" }),
      JSON.stringify({ query: "q" }),
      JSON.stringify({ query: "q" }),
    ]);
  });

  it("dispatches synthesis `progress` frames without ending the stream", async () => {
    const chunks = [
      'event: meta\ndata: {"trace_id":"t1"}\n\n',
      'event: progress\ndata: {"stage":"composing"}\n\n',
      'event: token\ndata: {"delta":"Ans"}\n\n',
      `event: final\ndata: ${JSON.stringify(FINAL)}\n\n`,
    ];
    const fetchFn = vi.fn().mockResolvedValue(sseResponse(chunks));
    const seen: string[] = [];
    await askStream(
      "q",
      {
        onMeta: (m) => seen.push(`meta:${m.trace_id}`),
        onProgress: (p) => seen.push(`progress:${p.stage}`),
        onToken: (t) => seen.push(`token:${t.delta}`),
        onFinal: () => seen.push("final"),
        onError: (e) => seen.push(`error:${e.detail}`),
      },
      fetchFn,
    );
    expect(seen).toEqual(["meta:t1", "progress:composing", "token:Ans", "final"]);
  });

  it("passes reasoning counts and a post-draft revising frame through in order (OI-404)", async () => {
    const chunks = [
      'event: meta\ndata: {"trace_id":"t1"}\n\n',
      'event: progress\ndata: {"stage":"reasoning","reasoning_chars":42}\n\n',
      ": ping\n\n",
      'event: token\ndata: {"delta":"Ans"}\n\n',
      'event: progress\ndata: {"stage":"revising"}\n\n',
      `event: final\ndata: ${JSON.stringify(FINAL)}\n\n`,
    ];
    const fetchFn = vi.fn().mockResolvedValue(sseResponse(chunks));
    const seen: string[] = [];
    await askStream(
      "q",
      {
        onProgress: (p) => seen.push(`progress:${p.stage}:${p.reasoning_chars ?? "-"}`),
        onToken: (t) => seen.push(`token:${t.delta}`),
        onFinal: () => seen.push("final"),
        onError: (e) => seen.push(`error:${e.detail}`),
      },
      fetchFn,
    );
    expect(seen).toEqual(["progress:reasoning:42", "token:Ans", "progress:revising:-", "final"]);
  });

  it("never calls onProgress on a point-path stream that emits no progress frames", async () => {
    const fetchFn = vi
      .fn()
      .mockResolvedValue(sseResponse([`event: final\ndata: ${JSON.stringify(FINAL)}\n\n`]));
    const onProgress = vi.fn();
    await askStream("q", { onProgress, onFinal: () => {} }, fetchFn);
    expect(onProgress).not.toHaveBeenCalled();
  });

  it("reports a malformed progress frame through onError", async () => {
    const fetchFn = vi.fn().mockResolvedValue(sseResponse(["event: progress\ndata: {oops\n\n"]));
    const errors: string[] = [];
    // onProgress must be PRESENT: `handlers.onProgress?.(JSON.parse(data))` short-circuits
    // the parse when the handler is absent, so a missing handler cannot surface the defect.
    await askStream("q", { onProgress: () => {}, onError: (e) => errors.push(e.detail) }, fetchFn);
    expect(errors).toEqual(["malformed progress event"]);
  });

  it("dispatches server error events", async () => {
    const fetchFn = vi
      .fn()
      .mockResolvedValue(sseResponse(['event: error\ndata: {"detail":"boom"}\n\n']));
    const errors: string[] = [];
    await askStream("q", { onError: (e) => errors.push(e.detail) }, fetchFn);
    expect(errors).toEqual(["boom"]);
  });

  it("reports non-OK HTTP responses via onError", async () => {
    const fetchFn = vi.fn().mockResolvedValue(new Response("nope", { status: 500 }));
    const errors: string[] = [];
    await askStream("q", { onError: (e) => errors.push(e.detail) }, fetchFn);
    expect(errors.length).toBe(1);
    expect(errors[0]).toContain("500");
  });

  it("redirects to login on 401 without invoking onError", async () => {
    const toLogin = vi.spyOn(navigation, "toLogin").mockImplementation(() => {});
    const fetchFn = vi.fn().mockResolvedValue(new Response("unauthorized", { status: 401 }));
    const errors: string[] = [];
    await askStream("q", { onError: (e) => errors.push(e.detail) }, fetchFn);
    expect(toLogin).toHaveBeenCalledTimes(1);
    expect(errors).toEqual([]);
  });

  it("routes a mid-stream read error to onError (no unhandled rejection)", async () => {
    const encoder = new TextEncoder();
    let pulls = 0;
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        pulls += 1;
        if (pulls === 1) {
          controller.enqueue(encoder.encode('event: meta\ndata: {"trace_id":"t1"}\n\n'));
        } else {
          controller.error(new Error("connection reset"));
        }
      },
    });
    const fetchFn = vi
      .fn()
      .mockResolvedValue(
        new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
      );
    const seen: string[] = [];
    const errors: string[] = [];
    await askStream(
      "q",
      { onMeta: (m) => seen.push(m.trace_id), onError: (e) => errors.push(e.detail) },
      fetchFn,
    ); // must resolve, not reject
    expect(seen).toEqual(["t1"]);
    expect(errors).toEqual(["connection reset"]);
  });

  it("reports EOF without a final/error event via onError (view must not hang)", async () => {
    const fetchFn = vi
      .fn()
      .mockResolvedValue(
        sseResponse([
          'event: meta\ndata: {"trace_id":"t1"}\n\nevent: token\ndata: {"delta":"a"}\n\n',
        ]),
      );
    const errors: string[] = [];
    let finals = 0;
    await askStream(
      "q",
      { onFinal: () => (finals += 1), onError: (e) => errors.push(e.detail) },
      fetchFn,
    );
    expect(finals).toBe(0);
    expect(errors.length).toBe(1);
    expect(errors[0]).toMatch(/before .*final/i);
  });

  it("does not emit a spurious onError after a clean final event at EOF", async () => {
    const fetchFn = vi
      .fn()
      .mockResolvedValue(sseResponse([`event: final\ndata: ${JSON.stringify(FINAL)}\n\n`]));
    const errors: string[] = [];
    let finals = 0;
    await askStream(
      "q",
      { onFinal: () => (finals += 1), onError: (e) => errors.push(e.detail) },
      fetchFn,
    );
    expect(finals).toBe(1);
    expect(errors).toEqual([]);
  });

  it("reassembles a multibyte UTF-8 token split across read chunks", async () => {
    const bytes = new TextEncoder().encode('event: token\ndata: {"delta":"Привет"}\n\n');
    // Byte 29 starts "П" (2-byte UTF-8); splitting at 30 lands mid-character.
    const mid = 30;
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(bytes.slice(0, mid));
        controller.enqueue(bytes.slice(mid));
        controller.close();
      },
    });
    const fetchFn = vi
      .fn()
      .mockResolvedValue(
        new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }),
      );
    const tokens: string[] = [];
    const errors: string[] = [];
    await askStream(
      "q",
      { onToken: (t) => tokens.push(t.delta), onError: (e) => errors.push(e.detail) },
      fetchFn,
    );
    expect(tokens).toEqual(["Привет"]);
    // EOF-without-final is still reported; the point here is the token decoded intact.
    expect(errors.length).toBe(1);
  });
});

// Session 138 lane L-FIX (frontend review m1): an aborted ask delivers nothing more.
describe("askStream — abort", () => {
  it("passes the signal to fetch and calls no handler after an abort", async () => {
    const ctrl = new AbortController();
    const seen: string[] = [];
    const fetchFn = vi.fn().mockImplementation((_u: string, init: RequestInit) => {
      expect(init.signal).toBe(ctrl.signal);
      ctrl.abort();
      return Promise.reject(new DOMException("aborted", "AbortError"));
    });
    await askStream(
      "q",
      { onError: (e) => seen.push(`error:${e.detail}`), onFinal: () => seen.push("final") },
      fetchFn,
      { signal: ctrl.signal },
    );
    expect(seen).toEqual([]);
  });

  it("stops dispatching frames once aborted mid-stream", async () => {
    const ctrl = new AbortController();
    const seen: string[] = [];
    const chunks = [
      'event: meta\ndata: {"trace_id":"t1"}\n\n',
      `event: final\ndata: ${JSON.stringify(FINAL)}\n\n`,
    ];
    const fetchFn = vi.fn().mockResolvedValue(sseResponse(chunks));
    await askStream(
      "q",
      {
        onMeta: () => {
          seen.push("meta");
          ctrl.abort();
        },
        onFinal: () => seen.push("final"),
        onError: () => seen.push("error"),
      },
      fetchFn,
      { signal: ctrl.signal },
    );
    expect(seen).toEqual(["meta"]);
  });
});
