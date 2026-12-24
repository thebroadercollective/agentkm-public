// W11-DEL DEL-7: the ONE module that reads the document-removal routes (DEL-6's documents routes, src/km/api/admin.py;
// PLAN-W11DEL r0 DEL-6 and r1 A45.2) and gives every refusal and outcome its plain words. A view never shows a class
// token: what the server refused, and why, reaches the admin as a sentence that says whether anything changed.
//
// THE ROUTES (DEL-6's contract fragment DEL7-api-contract.txt; every one admin-only and corpus only: a request naming
// the personal scope is 409 corpus_only, so /admin/documents stays out of api/scope.ts SCOPED_PREFIXES):
//   GET  /admin/documents?q=&held=&offset=&limit= -> AdminDocumentList (with the removal's own state)
//        held=true lists only the newer versions that wait for a person; each row's `waiting` is the WaitingVersion
//   POST /admin/documents/preview  {doc_ids}     -> RemovalPreview (confirm_documents, confirm_passages, and OI-1260's
//        confirm_digest: the id-set digest of what goes)
//   POST /admin/documents/remove   {doc_ids, confirm_documents, confirm_passages, confirm_digest?} -> 200
//        RemovalBatchResult (a row may be changed_since_confirmed: OI-1260), or a whole-request refusal: 409 / 422
//        {detail: <RemovalRefusal>, refused_detail, earlier_file_steps, and for stale_confirmation the values as they
//        stand now}; nothing was removed. The digest is sent back only when the preview carried one (an older server).
//   POST /admin/documents/{doc_id}/direct {direction, seen_old, confirm_documents?, confirm_passages?, confirm_digest?}
//        -> 200 {outcome: "done", ...}; a direction not done is 409 / 503 {detail: <outcome>, outcome, removal,
//        waiting (stale)}; while [removal].enabled is off every direction is 409 {detail: "removal_disabled"}
// K3 lane L6's review accept answers "the removal of the stored version was refused: <why>", where <why> is a
// RemovalRefusal or a RemovalOutcome token (REVIEW-DEL7 m-5). Ids, counts and class tokens only cross this module; it
// writes nothing itself.
import { ApiError, api } from "./client";
import type {
  AdminDocumentList,
  RemovalBatchResult,
  RemovalFileStep,
  RemovalOutcome,
  RemovalPreview,
  RemovalRefusal,
  RemovalSettings,
  VersionDirection,
  VersionDirectionOutcome,
  VersionDirectionRemoval,
  VersionDirectionResult,
  WaitingVersion,
} from "./types";

const enc = encodeURIComponent;

export const REMOVAL_REFUSALS: readonly RemovalRefusal[] = [
  "removal_disabled",
  "pending_rules",
  "over_batch_cap",
  "empty_request",
  "flip_order",
  "stale_confirmation",
  "file_roots_refused",
  "derived_tree_unclassified",
];

const DIRECTION_OUTCOMES: readonly VersionDirectionOutcome[] = [
  "done",
  "not_waiting",
  "stale",
  "not_possible",
  "removal_refused",
  "lock_timeout",
];

const TOKEN_RE = new RegExp(`(?:^|[^A-Za-z0-9_])(${REMOVAL_REFUSALS.join("|")})(?![A-Za-z0-9_])`);

/** The refusal token a value names: a detail sentence, or an object's `detail`. */
export function refusalIn(x: unknown): RemovalRefusal | null {
  if (typeof x === "string") {
    const m = TOKEN_RE.exec(x);
    return m ? (m[1] as RemovalRefusal) : null;
  }
  if (x === null || typeof x !== "object") return null;
  return refusalIn((x as { detail?: unknown }).detail);
}

/** The refusal an ApiError names (its JSON body first, then its message); null for anything else. */
export function refusalOfError(e: unknown): RemovalRefusal | null {
  if (!(e instanceof ApiError)) return null;
  return refusalIn(e.body) ?? refusalIn(e.message);
}

function isRefusal(x: unknown): x is RemovalRefusal {
  return typeof x === "string" && (REMOVAL_REFUSALS as readonly string[]).includes(x);
}

function isDirectionOutcome(x: unknown): x is VersionDirectionOutcome {
  return typeof x === "string" && (DIRECTION_OUTCOMES as readonly string[]).includes(x);
}

function strings(x: unknown): string[] {
  return Array.isArray(x) ? x.filter((v): v is string => typeof v === "string") : [];
}

/** The plain words of a whole-request refusal. Every one says that nothing was removed. */
export function refusalText(
  r: RemovalRefusal,
  opts: { maxBatch?: number; detail?: readonly string[] } = {},
): string {
  switch (r) {
    case "removal_disabled":
      return "Removal is switched off on this server. Nothing was removed.";
    case "pending_rules":
      return (
        "Removal cannot run on this server yet: part of the store has no removal rule installed" +
        (opts.detail && opts.detail.length > 0 ? ` (${opts.detail.join(", ")})` : "") +
        ". Nothing was removed; ask the operator."
      );
    case "over_batch_cap":
      return (
        "Too many documents for one removal" +
        (opts.maxBatch !== undefined ? `: at most ${opts.maxBatch} at a time` : "") +
        ". Nothing was removed: select fewer and try again."
      );
    case "empty_request":
      return "No document was named. Nothing was removed.";
    case "flip_order":
      return (
        "Removal is switched on while a setting it depends on is still off. Nothing was removed; ask the " +
        "operator to finish switching it on."
      );
    case "stale_confirmation":
      return (
        "The documents changed after the preview, so the counts you confirmed no longer hold. Nothing was " +
        "removed: check the new counts and confirm again."
      );
    case "file_roots_refused":
      return "The server's file folders failed the removal's safety check. Nothing was removed; ask the operator.";
    case "derived_tree_unclassified":
      return (
        "The server holds a folder of derived files that no removal rule covers. Nothing was removed; ask the " +
        "operator."
      );
    default:
      return "The removal was refused. Nothing was removed.";
  }
}

/** The plain words of one document's outcome (km.removal.contract.Outcome). */
export function outcomeText(o: RemovalOutcome, reason?: string | null): string {
  switch (o) {
    case "removed":
      return "Removed";
    case "removed_with_parent":
      return "Removed with the document it is attached to";
    case "not_found":
      return "Already gone (nothing to remove)";
    case "busy":
      return "Not removed: one of its jobs is running. Try again when it has finished.";
    case "lock_timeout":
      return "Not removed: it was in use and could not be locked in time. Try again.";
    case "failed":
      return (
        "Not removed: the removal failed and nothing of this document changed" +
        (reason ? ` (${reason})` : "") +
        "."
      );
    case "changed_since_confirmed":
      return (
        "Not removed: it changed after you confirmed (what would go with it is no longer what you were shown). " +
        "Nothing of it changed: preview it again and confirm what goes now."
      );
    default:
      return String(o);
  }
}

/** True for the two outcomes in which the document left the store. */
export function wasRemoved(o: RemovalOutcome): boolean {
  return o === "removed" || o === "removed_with_parent";
}

/** The words of a removed document's file step when there is something to say (null: done, or its files stay with a
 * document that holds the same bytes again). REVIEW-DEL7 m-8: by the step's state, never by its error alone. */
export function fileStepText(f: RemovalFileStep | null | undefined): string | null {
  if (!f) return null;
  switch (f.state) {
    case "done":
    case "resubmitted":
      return null;
    case "pending":
      return "some of its files are not removed yet; the server finishes that later.";
    case "refused":
      return "its files were not removed: the server may not remove files here; ask the operator.";
    case "abandoned":
      return "its file clean-up was abandoned by an operator; its files stay.";
    default:
      return f.error ? "some of its files are not removed yet; ask the operator." : null;
  }
}

/** The plain words of a version direction's outcome (km.removal.versions.DirectionOutcome). */
export function directionOutcomeText(o: VersionDirectionOutcome): string {
  switch (o) {
    case "done":
      return "Done.";
    case "not_waiting":
      return "This version no longer waits: it was directed or removed meanwhile. Nothing changed.";
    case "stale":
      return "The stored version changed after the list was read. Nothing changed: read the list again.";
    case "not_possible":
      return (
        "This version cannot be directed that way (keeping it beside needs a stored version; discarding needs " +
        "a held one). Nothing changed."
      );
    case "removal_refused":
      return "The removal was refused. Nothing changed.";
    case "lock_timeout":
      return "The documents were in use and could not be locked in time. Nothing changed: try again.";
    default:
      return String(o);
  }
}

// REVIEW-DEL7 m-5: L6's accept 409 "the removal of the stored version was refused: <why>" names an Outcome token
// when the removal ran and did not remove the stored version.
const STORED_OUTCOME_RE =
  /refused: (busy|lock_timeout|failed|not_found|changed_since_confirmed)(?![A-Za-z0-9_])/;

/** The Outcome token of a refused accept (L6's review route); null for anything else. */
export function storedVersionOutcomeOfError(e: unknown): RemovalOutcome | null {
  if (!(e instanceof ApiError)) return null;
  const m = STORED_OUTCOME_RE.exec(e.message);
  return m ? (m[1] as RemovalOutcome) : null;
}

/** The plain words of an accept whose removal of the stored version did not happen: nothing changed. */
export function storedVersionOutcomeText(o: RemovalOutcome): string {
  switch (o) {
    case "busy":
      return (
        "Nothing changed: a job of the stored version is running, so it was not removed. Try again when it " +
        "has finished."
      );
    case "lock_timeout":
      return "Nothing changed: the stored version was in use and could not be locked in time. Try again.";
    case "not_found":
      return "Nothing changed: the stored version is already gone. Read the queue again.";
    case "changed_since_confirmed":
      return (
        "Nothing changed: the stored version changed after you confirmed (what would go with it is no longer what " +
        "you were shown). Read the preview again and confirm what goes now."
      );
    default:
      return "Nothing changed: the removal of the stored version failed.";
  }
}

/** Why the remove control is not offered, in plain words; null when it is. Off: the lever is off, the server does
 * not say, or a table's removal rule is not installed yet (DEL-6: every act refuses then, pending_rules). */
export function removalOffReason(removal: RemovalSettings | undefined): string | null {
  if (!removal || typeof removal.enabled !== "boolean") {
    return "This server does not say whether removal is switched on, so removing documents is not offered here.";
  }
  if (!removal.enabled) {
    return "Removal is switched off on this server. The list is read-only; removing documents is not offered.";
  }
  const pending = Array.isArray(removal.pending_rules) ? removal.pending_rules : [];
  if (pending.length > 0) {
    return (
      `Removal cannot run on this server yet: part of the store has no removal rule installed ` +
      `(${pending.join(", ")}). The list is read-only; removing documents is not offered.`
    );
  }
  return null;
}

// --------------------------------------------------------------------------------------------- the route wrappers

/** GET /admin/documents: one page of the shared store's documents, with the removal's own state. */
export function listDocuments(q: {
  limit: number;
  offset: number;
  q?: string;
  /** only the newer versions that wait for a person */
  held?: boolean;
}): Promise<AdminDocumentList> {
  const qs = new URLSearchParams({ limit: String(q.limit), offset: String(q.offset) });
  if (q.q) qs.set("q", q.q);
  if (q.held) qs.set("held", "true");
  return api<AdminDocumentList>(`/admin/documents?${qs.toString()}`);
}

/** The list route's own cap: the waiting versions are read in one page of this size. */
export const WAITING_PAGE = 500;

/** The versions that wait for a person (D-1): GET /admin/documents?held=true, each row's `waiting` with the row's id
 * and names. `total` counts every waiting version (more than one page of them: the screen says so). */
export async function listWaitingVersions(): Promise<{
  versions: WaitingVersion[];
  total: number;
}> {
  const out = await listDocuments({ limit: WAITING_PAGE, offset: 0, held: true });
  const rows = Array.isArray(out?.documents) ? out.documents : [];
  const versions: WaitingVersion[] = [];
  for (const d of rows) {
    const w = d.waiting;
    if (!w) continue;
    versions.push({
      doc_id: d.doc_id,
      title: d.title ?? null,
      ...(d.display_title ? { display_title: d.display_title } : {}),
      filename: d.filename ?? null,
      old: w.old ?? null,
      held: w.held === true,
      item_id: w.item_id ?? null,
      overtaken: w.overtaken === true,
      arrived: w.arrived,
    });
  }
  return { versions, total: Number.isFinite(out?.total) ? out.total : versions.length };
}

/** POST /admin/documents/preview: what removing these documents would remove (read-only on the server). */
export function previewRemoval(docIds: readonly string[]): Promise<RemovalPreview> {
  return api<RemovalPreview>("/admin/documents/preview", {
    method: "POST",
    body: JSON.stringify({ doc_ids: docIds }),
  });
}

/** The values the admin confirmed (A45.2): the preview's confirm_documents and confirm_passages, and (OI-1260) its
 * confirm_digest when it carried one. */
export interface RemovalConfirm {
  documents: number;
  passages: number;
  /** the id-set digest of what goes: sent back beside the counts; absent = the counts alone are checked */
  digest?: string;
}

/** The confirmation values a preview shows (D-3; OI-1260: the digest when the server gave one). */
export function confirmOf(
  p: Pick<RemovalPreview, "confirm_documents" | "confirm_passages" | "confirm_digest">,
): RemovalConfirm {
  const c: RemovalConfirm = { documents: p.confirm_documents, passages: p.confirm_passages };
  if (typeof p.confirm_digest === "string" && p.confirm_digest !== "") c.digest = p.confirm_digest;
  return c;
}

/** The body keys of a confirmation: the two counts, and confirm_digest only when there is one. */
export function confirmBody(c: RemovalConfirm): {
  confirm_documents: number;
  confirm_passages: number;
  confirm_digest?: string;
} {
  return {
    confirm_documents: c.documents,
    confirm_passages: c.passages,
    ...(c.digest !== undefined ? { confirm_digest: c.digest } : {}),
  };
}

/** True when both confirmation values are counts (a whole number, not below 0). A removing request is never sent
 * without them, whatever a server would do with a request that lacks them (REVIEW-DEL7 m-4). */
export function confirmReadable(c: RemovalConfirm | undefined): c is RemovalConfirm {
  return (
    c !== undefined &&
    Number.isInteger(c.documents) &&
    Number.isInteger(c.passages) &&
    c.documents >= 0 &&
    c.passages >= 0
  );
}

/** The words of a removing request that was not sent because its counts could not be read. */
export const UNREADABLE_COUNTS_TEXT =
  "The counts of what would be removed could not be read, so nothing was sent and nothing was removed.";

export type RemoveAnswer =
  | { kind: "result"; result: RemovalBatchResult }
  | {
      kind: "refused";
      refusal: RemovalRefusal;
      text: string;
      /** the refusal's detail (pending_rules: the tables) */
      detail: string[];
      /** stale_confirmation: the two values as they stand now */
      now?: RemovalConfirm;
    };

/** POST /admin/documents/remove with the counts the admin saw. A whole-request refusal (D-4: always a 409 / 422 whose
 * detail is the token) comes back as `refused`; any other failure is thrown. */
export async function removeDocuments(
  docIds: readonly string[],
  confirm: RemovalConfirm,
  opts: { maxBatch?: number } = {},
): Promise<RemoveAnswer> {
  if (!confirmReadable(confirm)) throw new Error(UNREADABLE_COUNTS_TEXT);
  try {
    const result = await api<RemovalBatchResult>("/admin/documents/remove", {
      method: "POST",
      body: JSON.stringify({ doc_ids: docIds, ...confirmBody(confirm) }),
    });
    return { kind: "result", result };
  } catch (e) {
    const r = refusalOfError(e);
    if (r === null) throw e;
    const body = ((e as ApiError).body ?? {}) as {
      refused_detail?: unknown;
      confirm_documents?: unknown;
      confirm_passages?: unknown;
    };
    const detail = strings(body.refused_detail);
    const now = {
      documents: body.confirm_documents as number,
      passages: body.confirm_passages as number,
    };
    return {
      kind: "refused",
      refusal: r,
      text: refusalText(r, { ...opts, detail }),
      detail,
      ...(confirmReadable(now) ? { now } : {}),
    };
  }
}

export type DirectAnswer =
  | { kind: "result"; result: VersionDirectionResult }
  | {
      kind: "refused";
      outcome: VersionDirectionOutcome | null;
      text: string;
      /** the removal's whole-request refusal, when the direction's removal was refused (e.g. stale counts) */
      refusal?: RemovalRefusal | null;
    };

/** A direction that was not done, in plain words: its outcome, and for removal_refused why the removal refused. */
function notDone(
  outcome: VersionDirectionOutcome,
  removal: VersionDirectionRemoval | null | undefined,
): DirectAnswer {
  let text = directionOutcomeText(outcome);
  let refusal: RemovalRefusal | null = null;
  if (outcome === "removal_refused" && removal) {
    refusal = isRefusal(removal.refused) ? removal.refused : null;
    const docs = Array.isArray(removal.documents) ? removal.documents : [];
    const doc = docs.find((d) => !wasRemoved(d.outcome));
    if (refusal !== null) text = refusalText(refusal, { detail: strings(removal.refused_detail) });
    else if (doc) text = `${text} ${outcomeText(doc.outcome, doc.reason)}`;
  }
  return { kind: "refused", outcome, text, refusal };
}

/** POST /admin/documents/{doc_id}/direct. `seen_old` is the stored version the admin was shown; `confirm` the counts
 * of the document that goes (REPLACE: the stored version; DISCARD: the newer one), sent only when one goes. A
 * direction that did not happen (D-5: a 409 / 503 whose body names the outcome; removal_disabled by its detail alone;
 * a 422) comes back as `refused` with its plain words; any other failure is thrown. */
export async function directVersion(
  docId: string,
  body: { direction: VersionDirection; seen_old: string | null; confirm?: RemovalConfirm },
): Promise<DirectAnswer> {
  // REPLACE of a stored version and DISCARD remove a document: never sent without the counts of what goes.
  const removes =
    body.direction === "discard" || (body.direction === "replace" && body.seen_old !== null);
  if (removes && !confirmReadable(body.confirm)) {
    return { kind: "refused", outcome: null, text: UNREADABLE_COUNTS_TEXT };
  }
  let result: VersionDirectionResult;
  try {
    result = await api<VersionDirectionResult>(`/admin/documents/${enc(docId)}/direct`, {
      method: "POST",
      body: JSON.stringify({
        direction: body.direction,
        seen_old: body.seen_old,
        ...(body.confirm ? confirmBody(body.confirm) : {}),
      }),
    });
  } catch (e) {
    if (!(e instanceof ApiError) || ![409, 422, 503].includes(e.status)) throw e;
    const b = (e.body ?? {}) as Partial<VersionDirectionResult>;
    if (isDirectionOutcome(b.outcome) && b.outcome !== "done") return notDone(b.outcome, b.removal);
    const r = refusalOfError(e);
    return { kind: "refused", outcome: null, text: r ? refusalText(r) : e.message, refusal: r };
  }
  if (result.outcome === "done") return { kind: "result", result };
  // DEL-6 answers 200 for a done direction only: anything else in a 200 is never shown as done.
  return isDirectionOutcome(result.outcome)
    ? notDone(result.outcome, result.removal)
    : { kind: "refused", outcome: null, text: "The server did not say the direction was done." };
}
