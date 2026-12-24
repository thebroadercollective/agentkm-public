// Session 138 UI overhaul — thin fetch wrappers for the lane L-B backend routes
// (plan PLAN-UI-r1 §6 B1-B8 + r2 folds). Every call goes through `api()` or `apiText()` (client.ts), so the
// 401 -> /login redirect and ApiError(status, detail) behave exactly like the older wrappers.
// POST /ask itself stays in sse.ts (it streams); its body type is `AskRequestBody`.
import type { DiffView } from "../pages/RevisionDiff";
import type { PageMeta } from "../pages/PageView";
import { titledConversation, titledTrace } from "./displayTitles";
import { ApiError, api, apiBlob, apiText } from "./client";
import type {
  AdminAnswerStats,
  AnswerLanguages,
  DeleteSavedResult,
  AnswerSources,
  Conversation,
  ConversationDetail,
  ConversationListQuery,
  ConversationPatch,
  ConversationSummary,
  PageSources,
  RecentTrace,
  SavedAnswer,
  TraceRow,
  VerificationResult,
  VerifyConfig,
} from "./types";

const enc = encodeURIComponent;

/** GET /traces/{id} — the trace plus its delivered `answer` block (B1). 404 for a trace that does not
 * exist OR belongs to another user (admins see every trace). */
export function getTrace(traceId: string): Promise<TraceRow> {
  return api<TraceRow>(`/traces/${enc(traceId)}`).then(titledTrace);
}

/** GET /traces?mine=1&limit=N — the caller's recent questions, newest first (B2; limit 1..100). */
export function listRecentTraces(limit = 20): Promise<RecentTrace[]> {
  return api<RecentTrace[]>(`/traces?mine=1&limit=${limit}`);
}

/** GET /saved — the caller's saved answers, newest first (B3). */
export function listSaved(): Promise<SavedAnswer[]> {
  return api<SavedAnswer[]>("/saved");
}

/** POST /saved — save a trace's answer under a name (B3). 409 if already saved. */
export function saveAnswer(traceId: string, name: string): Promise<SavedAnswer> {
  return api<SavedAnswer>("/saved", {
    method: "POST",
    body: JSON.stringify({ trace_id: traceId, name }),
  });
}

/** PATCH /saved/{trace_id} — rename (B3). */
export function renameSaved(traceId: string, name: string): Promise<SavedAnswer> {
  return api<SavedAnswer>(`/saved/${enc(traceId)}`, {
    method: "PATCH",
    body: JSON.stringify({ name }),
  });
}

/** DELETE /saved/{trace_id} (B3). */
export function deleteSaved(traceId: string): Promise<DeleteSavedResult> {
  return api<DeleteSavedResult>(`/saved/${enc(traceId)}`, { method: "DELETE" });
}

/** GET /ask/languages — "auto" + the supported answer languages (B4). */
export function getAnswerLanguages(): Promise<AnswerLanguages> {
  return api<AnswerLanguages>("/ask/languages");
}

/** GET /pages/{page_id}/sources?marker= — `marker` is `c:<cluster_id>`, `claim:<claim_id>` or `rel:<relation_id>`, i.e. the
 * inside of a page's `[[...]]` marker (B6). */
export function getPageSources(pageId: string, marker: string): Promise<PageSources> {
  return api<PageSources>(`/pages/${enc(pageId)}/sources?marker=${enc(marker)}`);
}

/** GET /answers/{trace_id}/sources?marker= — the sources behind a `[[claim:<id>]]` marker in a delivered
 * answer (a tension callout pole; session 138 L-FIX, review m9). Same rows as the page route. */
export function getAnswerSources(traceId: string, marker: string): Promise<AnswerSources> {
  return api<AnswerSources>(`/answers/${enc(traceId)}/sources?marker=${enc(marker)}`);
}

/** GET /admin/answer-stats?days=N (B7, admin only; days 1..365). */
export function getAnswerStats(days = 30): Promise<AdminAnswerStats> {
  return api<AdminAnswerStats>(`/admin/answer-stats?days=${days}`);
}

/** GET /answers/verify/config (B8) — any signed-in user may read it; only admins may verify. */
export function getVerifyConfig(): Promise<VerifyConfig> {
  return api<VerifyConfig>("/answers/verify/config");
}

/** POST /answers/{trace_id}/verify (B8, admin only) — one second-opinion call; 409 when disabled. */
export function verifyAnswer(traceId: string): Promise<VerificationResult> {
  return api<VerificationResult>(`/answers/${enc(traceId)}/verify`, { method: "POST" });
}

/** GET /answers/{trace_id}/verifications (B8) — earlier second opinions, newest first. */
export function listVerifications(traceId: string): Promise<VerificationResult[]> {
  return api<VerificationResult[]>(`/answers/${enc(traceId)}/verifications`);
}

// ---------------------------------------------------------------------------
// Conversational Ask (session 141, API-CONTRACT v1 §3). Every route is dark while `[conversation].enabled` is false
// (GET /ask/languages `conversations`); the SPA only calls these when the lever is on.
// ---------------------------------------------------------------------------

/** GET /conversations — the caller's conversations, newest first. Only the flags that are SET are sent (an absent
 * filter is the server's default); `mine=false` is admin-only (403 otherwise). */
export function listConversations(q: ConversationListQuery = {}): Promise<ConversationSummary[]> {
  const params = new URLSearchParams();
  if (q.archived !== undefined) params.set("archived", q.archived ? "1" : "0");
  if (q.starred !== undefined) params.set("starred", q.starred ? "1" : "0");
  if (q.limit !== undefined) params.set("limit", String(q.limit));
  if (q.mine !== undefined) params.set("mine", q.mine ? "true" : "false");
  const qs = params.toString();
  return api<ConversationSummary[]>(`/conversations${qs ? `?${qs}` : ""}`);
}

/** GET /conversations/{id} — the conversation, its global sources and its visible turns (404 = not visible). */
export function getConversation(conversationId: string): Promise<ConversationDetail> {
  return api<ConversationDetail>(`/conversations/${enc(conversationId)}`).then(titledConversation);
}

/** PATCH /conversations/{id} — rename / star / archive / set the conversation's answer language (owner only). */
export function patchConversation(
  conversationId: string,
  patch: ConversationPatch,
): Promise<Conversation> {
  return api<Conversation>(`/conversations/${enc(conversationId)}`, {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

/** GET /conversations/{id}/export.md[?turn=n] — a link target (the server sends it as an attachment). */
/** OI-805: the export formats (R-141-28: Markdown, a self-contained web page, a PDF rendered on the box). */
export type ExportFormat = "md" | "html" | "pdf";

export function conversationExportUrl(
  conversationId: string,
  turnIndex?: number,
  format: ExportFormat = "md",
): string {
  const base = `/conversations/${enc(conversationId)}/export.${format}`;
  return turnIndex === undefined ? base : `${base}?turn=${turnIndex}`;
}

/** POST /conversations/{id}/turns/{trace_id}/cancel (OI-807, R-142-147): the server stops the turn at its next step and
 * keeps it only as a cancelled attempt that history, Consolidate and export skip. `finished` = the turn finished
 * before the cancel arrived (409): it stays as it is and the caller reloads the conversation. */
export async function cancelConversationTurn(
  conversationId: string,
  traceId: string,
): Promise<"cancelled" | "finished"> {
  try {
    await api<{ cancelled: boolean }>(
      `/conversations/${enc(conversationId)}/turns/${enc(traceId)}/cancel`,
      { method: "POST" },
    );
    return "cancelled";
  } catch (e) {
    if (e instanceof ApiError && e.status === 409) return "finished";
    throw e;
  }
}

/** The Markdown export of a conversation (or one turn) as text, with the file name the server gave it.
 * It is fetched, never navigated to: a browser navigation carries `Accept: text/html`, which the SPA rule
 * (km.api.spa / vite `bypass`) answers with index.html instead of the export. 401 -> /login like `api()`. */
export interface ConversationExport {
  markdown: string;
  filename: string;
}

function exportFilename(disposition: string | null, fallback: string): string {
  if (disposition) {
    const star = /filename\*\s*=\s*(?:UTF-8'')?([^;]+)/i.exec(disposition);
    if (star) {
      try {
        return decodeURIComponent(star[1].trim().replace(/^"|"$/g, ""));
      } catch {
        // malformed percent-encoding: fall through to the plain parameter
      }
    }
    const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(disposition);
    if (plain) return plain[1].trim();
  }
  return fallback;
}

/** The Accept header of each export read. NEVER `text/html` for the web-page export: a GET whose Accept carries
 * `text/html` is a browser navigation to the SPA rule (km.api.spa / vite `bypass`), which answers index.html. */
const EXPORT_ACCEPT: Record<ExportFormat, string> = {
  md: "text/markdown",
  html: "application/octet-stream",
  pdf: "application/pdf",
};

export interface ConversationExportFile {
  blob: Blob;
  filename: string;
}

/** OI-805: one export (any format) as a Blob with the server's file name, for a download. */
export async function fetchConversationExportFile(
  conversationId: string,
  turnIndex: number | undefined,
  format: ExportFormat,
): Promise<ConversationExportFile> {
  const res = await apiBlob(
    conversationExportUrl(conversationId, turnIndex, format),
    EXPORT_ACCEPT[format],
  );
  const fallback =
    turnIndex === undefined
      ? `conversation-${conversationId}.${format}`
      : `conversation-${conversationId}-turn-${turnIndex + 1}.${format}`;
  return {
    blob: res.blob,
    filename: exportFilename(res.headers.get("Content-Disposition"), fallback),
  };
}

export async function fetchConversationExport(
  conversationId: string,
  turnIndex?: number,
): Promise<ConversationExport> {
  const res = await apiText(conversationExportUrl(conversationId, turnIndex), "text/markdown");
  const fallback =
    turnIndex === undefined
      ? `conversation-${conversationId}.md`
      : `conversation-${conversationId}-turn-${turnIndex + 1}.md`;
  return {
    markdown: res.text,
    filename: exportFilename(res.headers.get("Content-Disposition"), fallback),
  };
}

/** GET /pages/{id} — the page's CURRENT published revision (current_rev + markdown). */
export function getPage(pageId: string): Promise<PageMeta> {
  return api<PageMeta>(`/pages/${enc(pageId)}`);
}

/** A page's markdown AT revision `rev` (DESIGN §4.2: a page citation opens the revision the turn saw). There is no
 * per-revision read route; GET /pages/{id}/diff?from=rev&to=current returns difflib opcodes whose `a` sides cover
 * revision `rev` line by line in order, so joining them rebuilds that revision exactly (line-wise). */
export async function getPageAtRevision(
  pageId: string,
  rev: number,
  currentRev: number,
): Promise<string> {
  const d = await api<DiffView>(`/pages/${enc(pageId)}/diff?from=${rev}&to=${currentRev}`);
  const lines: string[] = [];
  for (const h of d.hunks ?? []) lines.push(...(h.a ?? []));
  return lines.join("\n");
}
