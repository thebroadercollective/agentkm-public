// Session 141 lane UIWIRE: GET /conversations/{id}/export.md is FETCHED with Accept: text/markdown (a navigation
// would carry text/html and get the SPA), and a page's text at a revision is rebuilt from the diff route.
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, navigation } from "./client";
import {
  cancelConversationTurn,
  fetchConversationExport,
  fetchConversationExportFile,
  getPageAtRevision,
} from "./endpoints";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function stubFetch(res: Response) {
  const f = vi.fn(async (_url: string, _init?: RequestInit) => res);
  vi.stubGlobal("fetch", f);
  return f;
}

describe("fetchConversationExport", () => {
  it("asks for Markdown (never text/html), with credentials, and keeps the server's file name", async () => {
    const f = stubFetch(
      new Response("# Pump\n\nRated [1].\n", {
        status: 200,
        headers: {
          "Content-Type": "text/markdown; charset=utf-8",
          "Content-Disposition": 'attachment; filename="pump-rating.md"',
        },
      }),
    );
    const ex = await fetchConversationExport("c 1");
    expect(f).toHaveBeenCalledTimes(1);
    const [url, init] = f.mock.calls[0];
    expect(url).toBe("/conversations/c%201/export.md");
    expect(init?.credentials).toBe("include");
    const accept = (init?.headers as Record<string, string>).Accept;
    expect(accept).toBe("text/markdown");
    expect(accept).not.toContain("text/html");
    expect(ex).toEqual({ markdown: "# Pump\n\nRated [1].\n", filename: "pump-rating.md" });
  });

  it("one turn: ?turn=n; an RFC 5987 file name is decoded; no header -> a stable fallback name", async () => {
    let f = stubFetch(
      new Response("x", {
        headers: {
          "Content-Disposition": "attachment; filename*=UTF-8''%D0%9D%D0%B0%D1%81%D0%BE%D1%81.md",
        },
      }),
    );
    expect((await fetchConversationExport("c-1", 2)).filename).toBe("Насос.md");
    expect(f.mock.calls[0][0]).toBe("/conversations/c-1/export.md?turn=2");
    vi.unstubAllGlobals();
    f = stubFetch(new Response("x"));
    expect((await fetchConversationExport("c-1", 2)).filename).toBe("conversation-c-1-turn-3.md");
    expect(f).toHaveBeenCalledTimes(1);
  });

  it("an error carries the server's detail; 401 goes to the login page", async () => {
    stubFetch(
      new Response(JSON.stringify({ detail: "conversation not found" }), {
        status: 404,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await expect(fetchConversationExport("c-1")).rejects.toMatchObject({
      status: 404,
      message: "conversation not found",
    });
    vi.unstubAllGlobals();
    const toLogin = vi.spyOn(navigation, "toLogin").mockImplementation(() => {});
    stubFetch(new Response("", { status: 401 }));
    await expect(fetchConversationExport("c-1")).rejects.toBeInstanceOf(ApiError);
    expect(toLogin).toHaveBeenCalledTimes(1);
  });
});

describe("getPageAtRevision", () => {
  it("joins the diff's a-sides in order: exactly revision `from`, whatever changed since", async () => {
    const f = stubFetch(
      new Response(
        JSON.stringify({
          page_id: "p-1",
          from_rev: 2,
          to_rev: 5,
          hunks: [
            { tag: "equal", a_start: 0, b_start: 0, a: ["# Pump", ""], b: ["# Pump", ""] },
            { tag: "replace", a_start: 2, b_start: 2, a: ["Rated 16 bar."], b: ["Rated 18 bar."] },
            { tag: "delete", a_start: 3, b_start: 3, a: ["Old line."], b: [] },
            { tag: "insert", a_start: 4, b_start: 3, a: [], b: ["New line."] },
            { tag: "equal", a_start: 4, b_start: 4, a: ["Тот же текст."], b: ["Тот же текст."] },
          ],
        }),
        { headers: { "Content-Type": "application/json" } },
      ),
    );
    const text = await getPageAtRevision("p-1", 2, 5);
    expect(f.mock.calls[0][0]).toBe("/pages/p-1/diff?from=2&to=5");
    expect(text).toBe("# Pump\n\nRated 16 bar.\nOld line.\nТот же текст.");
    expect(text).not.toContain("18 bar");
    expect(text).not.toContain("New line.");
  });
});

describe("fetchConversationExportFile (OI-805)", () => {
  it.each([
    ["md", "text/markdown"],
    ["html", "application/octet-stream"],
    ["pdf", "application/pdf"],
  ] as const)(
    "%s: the format's route, an Accept that is never text/html, the body as a Blob",
    async (format, accept) => {
      const f = stubFetch(
        new Response("%PDF-1.7 body", {
          status: 200,
          headers: { "Content-Disposition": `attachment; filename="pump.${format}"` },
        }),
      );
      const ex = await fetchConversationExportFile("c-1", 1, format);
      const [url, init] = f.mock.calls[0];
      expect(url).toBe(`/conversations/c-1/export.${format}?turn=1`);
      const sent = (init?.headers as Record<string, string>).Accept;
      expect(sent).toBe(accept);
      expect(sent).not.toContain("text/html");
      expect(ex.filename).toBe(`pump.${format}`);
      expect(await ex.blob.text()).toBe("%PDF-1.7 body");
    },
  );

  it("no Content-Disposition -> a stable fallback name with the format's extension", async () => {
    stubFetch(new Response("x"));
    expect((await fetchConversationExportFile("c-1", undefined, "pdf")).filename).toBe(
      "conversation-c-1.pdf",
    );
  });
});

describe("cancelConversationTurn (OI-807)", () => {
  it("POSTs the cancel route; 200 -> cancelled", async () => {
    const f = stubFetch(new Response(JSON.stringify({ cancelled: true }), { status: 200 }));
    expect(await cancelConversationTurn("c 1", "t-1")).toBe("cancelled");
    const [url, init] = f.mock.calls[0];
    expect(url).toBe("/conversations/c%201/turns/t-1/cancel");
    expect(init?.method).toBe("POST");
  });

  it("409 -> finished (the turn finished before the cancel); any other error is thrown", async () => {
    stubFetch(
      new Response(JSON.stringify({ cancelled: false, detail: "the turn already finished" }), {
        status: 409,
      }),
    );
    expect(await cancelConversationTurn("c-1", "t-1")).toBe("finished");
    vi.unstubAllGlobals();
    stubFetch(new Response(JSON.stringify({ detail: "turn t-1 not found" }), { status: 404 }));
    await expect(cancelConversationTurn("c-1", "t-1")).rejects.toBeInstanceOf(ApiError);
  });
});
