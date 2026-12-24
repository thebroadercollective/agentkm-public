// SSE client for POST /ask (pinned wire format: `event: <name>\ndata: <json>\n\n`).
// fetch + ReadableStream because EventSource cannot POST.
import { navigation } from "./client";
import { titledFinal } from "./displayTitles";
import { isScopeRefusal, reportScopeRefusal, scopeHeaders, scopeRefusalText } from "./scope";
import type {
  AskError,
  AskFinal,
  AskInterpretation,
  AskMeta,
  AskProgress,
  AskRequestBody,
  AskToken,
  ConversationTitleEvent,
  TopicSwitchChoiceEvent,
  TurnNotice,
} from "./types";

export interface SSEParser {
  feed(chunk: string): void;
}

/**
 * Incremental SSE frame parser. Feed arbitrary chunks; `onEvent` fires once
 * per complete frame with the event name and the joined data payload.
 * Comment lines (`: ping` heartbeats) are ignored.
 */
export function createSSEParser(onEvent: (event: string, data: string) => void): SSEParser {
  let buf = "";
  return {
    feed(chunk: string) {
      buf += chunk;
      // Normalize CRLF so frame detection is uniform.
      buf = buf.replace(/\r\n/g, "\n");
      let idx: number;
      while ((idx = buf.indexOf("\n\n")) !== -1) {
        const frame = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        let event = "message";
        const dataLines: string[] = [];
        for (const line of frame.split("\n")) {
          if (line.startsWith(":")) continue; // comment / heartbeat
          const colon = line.indexOf(":");
          if (colon === -1) continue;
          const field = line.slice(0, colon);
          let value = line.slice(colon + 1);
          if (value.startsWith(" ")) value = value.slice(1);
          if (field === "event") event = value;
          else if (field === "data") dataLines.push(value);
        }
        if (dataLines.length > 0 || event !== "message") {
          onEvent(event, dataLines.join("\n"));
        }
      }
    },
  };
}

/** The 409 body's `detail` (falls back to a fixed sentence when the body is not the contract's JSON). */
async function conflictDetail(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string" && body.detail) return body.detail;
  } catch {
    /* not JSON */
  }
  return "a turn of this conversation is still running";
}

export interface AskHandlers {
  onMeta?: (meta: AskMeta) => void;
  /**
   * `progress` frames — never terminal, may repeat or never fire. `composing` is synthesis-only;
   * `reasoning` (with `reasoning_chars`) and `revising` can occur on any path (OI-404).
   */
  onProgress?: (progress: AskProgress) => void;
  onToken?: (token: AskToken) => void;
  /** Session 141 (API-CONTRACT v1 §2): how the server read a FOLLOW-UP (kind, standalone query, focus sources).
   * Conversation turns only, before `retrieving`; a single-shot ask never emits it. */
  onInterpretation?: (interpretation: AskInterpretation) => void;
  /** R-141-21 (API-CONTRACT v1.4 §8): a topic switch was read — the turn still answers. After `interpretation`. */
  onNotice?: (notice: TurnNotice) => void;
  /** R-141-25 (API-CONTRACT 1.5 §9): TERMINAL instead of `final` — a topic switch paused the turn for the user. */
  onTopicSwitchChoice?: (choice: TopicSwitchChoiceEvent) => void;
  /** R-141-26: the generated conversation title (turn 0 of a new conversation; may arrive after `final`). */
  onTitle?: (title: ConversationTitleEvent) => void;
  onFinal?: (final: AskFinal) => void;
  onError?: (error: AskError) => void;
}

/**
 * POST /ask and stream the pinned SSE event sequence
 * (`meta` -> `progress`* -> `token`* -> `progress`? -> `final`; `error` on failure) into the
 * handlers. `progress` frames are optional (a point-path answer on a non-reasoning serve that
 * passes its checks emits none), so their absence is normal.
 *
 * `request` is the question string, or an AskRequestBody carrying an explicit `answer_language`
 * (OI-780). "auto" and an absent language are sent as the bare `{query}` body, byte for byte today's.
 */
export async function askStream(
  request: string | AskRequestBody,
  handlers: AskHandlers,
  fetchFn: typeof fetch = fetch,
  opts: { signal?: AbortSignal } = {},
): Promise<void> {
  // Session 138 lane L-FIX (review m1): an aborted ask (Cancel / a new ask / leaving the page) stops the stream
  // and delivers NOTHING more to the handlers — no late `final`, no error for the cancellation itself.
  const { signal } = opts;
  const aborted = () => signal?.aborted === true;
  const body: AskRequestBody = typeof request === "string" ? { query: request } : { ...request };
  // Session 141: a turn of an EXISTING conversation states its language explicitly, "auto" included — the server's
  // default for an absent language is the conversation's stored one (DESIGN §5.1), so dropping "auto" would lose a
  // one-turn "Auto" override (DESIGN §4.5). Every other request keeps today's bare body byte for byte.
  const conversationTurn = typeof body.conversation_id === "string" && body.conversation_id !== "";
  if (
    body.answer_language === undefined ||
    (body.answer_language === "auto" && !conversationTurn)
  ) {
    delete body.answer_language;
  }
  let res: Response;
  try {
    res = await fetchFn("/ask", {
      method: "POST",
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
        // PUS-T5.1: the /ask stream carries the request scope like every api() call (CONTRACTS C-C 3.1).
        ...scopeHeaders(),
      },
      body: JSON.stringify(body),
      ...(signal ? { signal } : {}),
    });
  } catch (e) {
    if (aborted()) return;
    handlers.onError?.({ detail: e instanceof Error ? e.message : "network error" });
    return;
  }
  if (aborted()) return;
  if (res.status === 401) {
    navigation.toLogin();
    return;
  }
  if (res.status === 409) {
    // Session 141 (API-CONTRACT v1 §2): "a turn of this conversation is still running" — the server's own words
    // reach the user; every other non-OK status keeps today's `HTTP <status>` text byte for byte.
    handlers.onError?.({ detail: await conflictDetail(res) });
    return;
  }
  if (res.status === 403) {
    // PUS-P5-X4: a personal store that is switched off or not enabled answers with a fixed 403 body; the user reads
    // what happened, not "HTTP 403". Any other 403 keeps today's text.
    let detail = "";
    try {
      const b = (await res.json()) as { detail?: unknown };
      if (typeof b.detail === "string") detail = b.detail;
    } catch {
      /* not JSON */
    }
    if (isScopeRefusal(403, detail)) {
      reportScopeRefusal(detail);
      handlers.onError?.({ detail: scopeRefusalText(detail) });
    } else {
      handlers.onError?.({ detail: `HTTP ${res.status}` });
    }
    return;
  }
  if (!res.ok || !res.body) {
    handlers.onError?.({ detail: `HTTP ${res.status}` });
    return;
  }
  // The stream MUST end with a `final` or `error` event; otherwise the Ask view
  // would stay in the streaming state forever (uvicorn restart / LAN drop /
  // worker death after `meta`). Track terminal dispatch so both the read-error
  // path and the clean-EOF-without-final path surface through onError exactly once.
  let terminal = false;
  const parser = createSSEParser((event, data) => {
    if (aborted()) return;
    try {
      switch (event) {
        case "meta":
          handlers.onMeta?.(JSON.parse(data) as AskMeta);
          break;
        case "progress":
          handlers.onProgress?.(JSON.parse(data) as AskProgress);
          break;
        case "token":
          handlers.onToken?.(JSON.parse(data) as AskToken);
          break;
        case "interpretation":
          handlers.onInterpretation?.(JSON.parse(data) as AskInterpretation);
          break;
        case "notice":
          handlers.onNotice?.(JSON.parse(data) as TurnNotice);
          break;
        case "topic_switch_choice":
          handlers.onTopicSwitchChoice?.(JSON.parse(data) as TopicSwitchChoiceEvent);
          terminal = true;
          break;
        case "title":
          handlers.onTitle?.(JSON.parse(data) as ConversationTitleEvent);
          break;
        case "final":
          handlers.onFinal?.(titledFinal(JSON.parse(data) as AskFinal));
          terminal = true;
          break;
        case "error":
          handlers.onError?.(JSON.parse(data) as AskError);
          terminal = true;
          break;
        default:
          break; // unknown event names are ignored (forward compatibility)
      }
    } catch {
      handlers.onError?.({ detail: `malformed ${event} event` });
      terminal = true;
    }
  });
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  try {
    for (;;) {
      if (aborted()) {
        void reader.cancel().catch(() => undefined);
        return;
      }
      const { done, value } = await reader.read();
      if (done) break;
      parser.feed(decoder.decode(value, { stream: true }));
    }
    parser.feed(decoder.decode()); // flush any trailing multi-byte sequence
  } catch (e) {
    if (aborted()) return;
    if (!terminal) {
      handlers.onError?.({ detail: e instanceof Error ? e.message : "stream read error" });
    }
    return;
  }
  if (!terminal && !aborted()) {
    handlers.onError?.({ detail: "stream ended before a final event" });
  }
}
