// Wave 6a Task A1c — shared Playwright fixtures/helpers for the e2e suite.
//
// stubAsk(): intercepts `POST /ask` at the client fetch boundary (Playwright
// route interception happens in the BROWSER context, before the request
// leaves the page) and responds with a canned, deterministic
// `text/event-stream` body matching the pinned wire format
// (`event: <name>\ndata: <json>\n\n` — see src/api/sse.ts's
// createSSEParser): meta -> token* -> final. This is what makes the e2e
// suite hermetic — no LiteLLM/km-generate call ever reaches the network,
// which matters this wave because the model endpoints are down during the
// build (Test plan, "Model endpoints down during the build (2026-07-13)").
//
// trackRequests(): a locality (NFR-1) helper — collects every request the
// page issues and asserts none of them targets a non-local host.
import { expect, test as base, type Page } from "@playwright/test";

import type { AnswerStatus, Citation } from "../src/api/types";

const sseFrame = (event: string, data: unknown): string =>
  `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

export interface AskStubOptions {
  traceId?: string;
  answerId?: string;
  tokens?: string[];
  /** Defaults to the joined tokens if omitted. */
  markdown?: string;
  /** Defaults to `[]` (most tests don't exercise the citation rail). Wave 6a
   * Task A7 added this so a tension-callout/citation-rail test can stub a
   * realistic `final` payload without a second bespoke `/ask` route. */
  citations?: Citation[];
  /** Defaults to "confirmed"; set "replaced"/"flagged" to exercise the
   * post-check notice banner (Ask.tsx's askReducer NOTICES map). */
  status?: AnswerStatus;
}

/** Route POST /ask to a canned SSE stream. Must be called BEFORE the page
 * navigates (Playwright route handlers only apply to requests issued after
 * `page.route` resolves). */
export async function stubAsk(page: Page, opts: AskStubOptions = {}): Promise<void> {
  const traceId = opts.traceId ?? "e2e-trace-0001";
  const answerId = opts.answerId ?? "e2e-answer-0001";
  const tokens = opts.tokens ?? ["Stubbed ", "answer ", "text."];
  const markdown = opts.markdown ?? tokens.join("");
  const citations = opts.citations ?? [];
  const status = opts.status ?? "confirmed";

  await page.route("**/ask", async (route) => {
    if (route.request().method() !== "POST") {
      await route.fallback();
      return;
    }
    const body =
      sseFrame("meta", { trace_id: traceId }) +
      tokens.map((delta) => sseFrame("token", { delta })).join("") +
      sseFrame("final", {
        answer_id: answerId,
        status,
        markdown,
        citations,
        query_language: "en",
      });
    await route.fulfill({ status: 200, contentType: "text/event-stream", body });
  });
}

/** Collects request URLs for the page's lifetime; call `assertLocalOnly()`
 * at the end of a test to enforce NFR-1 (no content/telemetry leaves the
 * host — this wave adds zero CDN/external dependencies, so any external-host
 * request is a bug). data:/blob:/about: URLs are not network requests and
 * are ignored. */
export function trackRequests(page: Page): { assertLocalOnly(): void } {
  const urls: string[] = [];
  page.on("request", (req) => urls.push(req.url()));
  return {
    assertLocalOnly(): void {
      const external = urls.filter((u) => {
        try {
          const host = new URL(u).hostname;
          return host !== "127.0.0.1" && host !== "localhost";
        } catch {
          return false;
        }
      });
      expect(
        external,
        `external-host requests found (NFR-1 violation): ${external.join(", ")}`,
      ).toEqual([]);
    },
  };
}

export const test = base;
export { expect };
