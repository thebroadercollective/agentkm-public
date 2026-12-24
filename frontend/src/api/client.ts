// Thin fetch wrapper for the pinned Wave 3b API contract.
// All views go through this module (or sse.ts) so tests can mock the network.
import type {
  AdjudicateGrantResult,
  AdminUserRow,
  BurninPromoteResult,
  BurninStatus,
  ChunkView,
  ConfigRow,
  DegradationClassDetail,
  DegradationsReport,
  DisagreementsResponse,
  DocumentHit,
  EntityDetail,
  EntityGraph,
  EntitySearchHit,
  EntityTension,
  EntityView,
  EvalReport,
  EvalRunSummary,
  HealthSnapshotResponse,
  IngestTrends,
  PageDiffActionResult,
  ResolveTensionBody,
  SuppressAttributeResult,
  Tension,
  TensionAdjudicationResult,
  TensionsFilter,
  UserCtx,
  WeeklyReportPayload,
  WeeklyReportSummary,
} from "./types";
import { isScopeRefusal, reportScopeRefusal, scopeHeaders } from "./scope";

/** Indirection so tests can spy on the redirect without touching window.location. */
export const navigation = {
  toLogin(): void {
    window.location.assign("/login");
  },
};

export class ApiError extends Error {
  readonly status: number;
  /** The parsed JSON error body when there was one (PUS: the 413 / 409 bodies carry numbers the screen shows). */
  readonly body?: unknown;
  constructor(status: number, message: string, body?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

export interface ApiOptions extends RequestInit {
  /** Set false on routes where 401 is a normal outcome (login form). */
  redirectOn401?: boolean;
}

/** The shared request path: 401 → login redirect, a non-2xx → ApiError (the body's `detail` when JSON, else the
 * status text, else `HTTP <status>`). Returns the OK response for the caller to read. */
async function request(path: string, options: ApiOptions, accept: string): Promise<Response> {
  const { redirectOn401 = true, headers, ...init } = options;
  // A FormData body (the personal upload's multipart parts) sets its own type and boundary.
  const jsonBody =
    init.body !== undefined && init.body !== null && !(init.body instanceof FormData);
  const res = await fetch(path, {
    credentials: "include",
    headers: {
      Accept: accept,
      ...(jsonBody ? { "Content-Type": "application/json" } : {}),
      // PUS-T5.1: the request scope (CONTRACTS C-C 3.1); nothing in scope corpus, `X-KM-Scope: mine` else.
      ...scopeHeaders(),
      ...headers,
    },
    ...init,
  });
  if (res.status === 401 && redirectOn401) {
    navigation.toLogin();
    throw new ApiError(401, "unauthenticated");
  }
  if (!res.ok) {
    let detail = res.statusText || `HTTP ${res.status}`;
    let parsed: unknown;
    try {
      parsed = await res.json();
      const body = parsed as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // non-JSON error body; keep statusText
    }
    // PUS-P5-X4: the two fixed 403 bodies of a personal-scope route are reported to the scope provider, which
    // shows the switched-off / not-enabled message instead of a generic error.
    if (isScopeRefusal(res.status, detail)) reportScopeRefusal(detail);
    throw new ApiError(res.status, detail, parsed);
  }
  return res;
}

export async function api<T>(path: string, options: ApiOptions = {}): Promise<T> {
  const res = await request(path, options, "application/json");
  return (await res.json()) as T;
}

/** A non-JSON read (e.g. GET /conversations/{id}/export.md, `text/markdown`) through the same 401 / error path as
 * `api()`; returns the body text and the response headers (Content-Disposition carries the export's file name). */
export async function apiText(
  path: string,
  accept: string,
  options: ApiOptions = {},
): Promise<{ text: string; headers: Headers }> {
  const res = await request(path, options, accept);
  return { text: await res.text(), headers: res.headers };
}

/** A binary read (OI-805: the PDF / HTML exports) through the same 401 / error path as `api()`; returns the body as a
 * Blob and the response headers. */
export async function apiBlob(
  path: string,
  accept: string,
  options: ApiOptions = {},
): Promise<{ blob: Blob; headers: Headers }> {
  const res = await request(path, options, accept);
  return { blob: await res.blob(), headers: res.headers };
}

export function login(username: string, password: string): Promise<UserCtx> {
  return api<UserCtx>("/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
    redirectOn401: false,
  });
}

export function logout(): Promise<unknown> {
  return api("/auth/logout", { method: "POST", redirectOn401: false });
}

export function me(): Promise<UserCtx> {
  return api<UserCtx>("/auth/me");
}

/** `span` (OI-509): an optional CANONICAL-frame sub-span of the chunk — a claim row's
 * primary-claim span — that the server highlights instead of the whole chunk (it 422s a
 * span the chunk does not contain). Omitted, the request is the chunk citation's own.
 * `opts.docId` (W11-DEL D-04; DEL-6's D-6): the document the citation names, so that a passage no longer in the
 * SHARED store answers 404 with `source_state` (removed / updated). The team corpus only: a caller in scope `mine`
 * never passes it (its request stays the one it was, CONTRACTS C-C 3.1). Absent, the request is byte-identical. */
export function chunkView(
  chunkId: string,
  span?: { start: number; end: number },
  opts?: { docId?: string },
): Promise<ChunkView> {
  const path = `/chunks/${encodeURIComponent(chunkId)}/view`;
  const base = span === undefined ? path : `${path}?span_start=${span.start}&span_end=${span.end}`;
  if (!opts?.docId) return api<ChunkView>(base);
  const sep = span === undefined ? "?" : "&";
  return api<ChunkView>(`${base}${sep}doc_id=${encodeURIComponent(opts.docId)}`);
}

export function searchDocuments(q: string): Promise<DocumentHit[]> {
  return api<DocumentHit[]>(`/documents?q=${encodeURIComponent(q)}`);
}

// ---------------------------------------------------------------------------
// Wave 6a — App shell + API contract (Task A1b). Typed wrappers for EVERY
// endpoint in the plan's "Fixed interfaces" (both phases), so the frontend
// fan-out (A3-A7, B7-B9) consumes a single contract instead of ad-hoc
// api<T>(path) calls. Paths/methods/bodies match the plan verbatim.
// ---------------------------------------------------------------------------

// --- Browse / entity graph / search (entities.py, [user]) ------------------

export function searchEntities(params: {
  q?: string;
  entity_class?: string;
  limit?: number;
}): Promise<EntitySearchHit[]> {
  const qs = new URLSearchParams();
  if (params.q) qs.set("q", params.q);
  if (params.entity_class) qs.set("entity_class", params.entity_class);
  if (params.limit !== undefined) qs.set("limit", String(params.limit));
  const s = qs.toString();
  return api<EntitySearchHit[]>(`/entities${s ? `?${s}` : ""}`);
}

export function getEntity(entityId: string): Promise<EntityDetail> {
  return api<EntityDetail>(`/entities/${encodeURIComponent(entityId)}`);
}

/** The plain view of an entity without a page. */
export function getEntityView(entityId: string): Promise<EntityView> {
  return api<EntityView>(`/entities/${encodeURIComponent(entityId)}/view`);
}

export function getEntityGraph(entityId: string, hops: 1 | 2 = 1): Promise<EntityGraph> {
  return api<EntityGraph>(`/entities/${encodeURIComponent(entityId)}/graph?hops=${hops}`);
}

export function getEntityTensions(entityId: string): Promise<EntityTension[]> {
  return api<EntityTension[]>(`/entities/${encodeURIComponent(entityId)}/tensions`);
}

// --- Tensions adjudication completeness (tensions.py, [reviewer]) ----------

export function listTensions(filter: TensionsFilter = {}): Promise<Tension[]> {
  const qs = new URLSearchParams();
  if (filter.ttype) qs.set("ttype", filter.ttype);
  if (filter.status) qs.set("status", filter.status);
  if (filter.visibility) qs.set("visibility", filter.visibility);
  if (filter.min_impact !== undefined) qs.set("min_impact", String(filter.min_impact));
  const s = qs.toString();
  return api<Tension[]>(`/admin/tensions${s ? `?${s}` : ""}`);
}

export function markTensionIrreconcilable(
  tensionId: string,
  note?: string,
): Promise<TensionAdjudicationResult> {
  return api<TensionAdjudicationResult>(
    `/tensions/${encodeURIComponent(tensionId)}/mark-irreconcilable`,
    { method: "POST", body: JSON.stringify({ note }) },
  );
}

export function resolveTension(
  tensionId: string,
  body: ResolveTensionBody,
): Promise<TensionAdjudicationResult> {
  return api<TensionAdjudicationResult>(`/tensions/${encodeURIComponent(tensionId)}/resolve`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function suppressTensionAttribute(
  tensionId: string,
  note?: string,
): Promise<SuppressAttributeResult> {
  return api<SuppressAttributeResult>(
    `/tensions/${encodeURIComponent(tensionId)}/suppress-attribute`,
    { method: "POST", body: JSON.stringify({ note }) },
  );
}

/** POST /tensions/{id}/{verb} — the remaining adjudication verbs (Tensions view
 * currently calls these raw). Each accepts an optional audit `note` and returns
 * the shared TensionState (mirrored as TensionAdjudicationResult). Routes match
 * km.api.tensions verbatim. */
function tensionVerb(
  tensionId: string,
  verb: string,
  note?: string,
): Promise<TensionAdjudicationResult> {
  return api<TensionAdjudicationResult>(`/tensions/${encodeURIComponent(tensionId)}/${verb}`, {
    method: "POST",
    body: JSON.stringify({ note }),
  });
}

export function acknowledgeTension(
  tensionId: string,
  note?: string,
): Promise<TensionAdjudicationResult> {
  return tensionVerb(tensionId, "acknowledge", note);
}

export function dismissTensionSpurious(
  tensionId: string,
  note?: string,
): Promise<TensionAdjudicationResult> {
  return tensionVerb(tensionId, "dismiss-spurious", note);
}

export function promoteTensionVisibility(
  tensionId: string,
  note?: string,
): Promise<TensionAdjudicationResult> {
  return tensionVerb(tensionId, "promote-visibility", note);
}

export function demoteTensionVisibility(
  tensionId: string,
  note?: string,
): Promise<TensionAdjudicationResult> {
  return tensionVerb(tensionId, "demote-visibility", note);
}

// --- page_diff queue actions (review.py, [admin] — C2 Option C flips these to
// require_admin; the client wrapper is identical either way) -----------------

export function publishPageDiff(itemId: string): Promise<PageDiffActionResult> {
  return api<PageDiffActionResult>(`/review/${encodeURIComponent(itemId)}/publish`, {
    method: "POST",
  });
}

export function keepPageDiff(itemId: string): Promise<PageDiffActionResult> {
  return api<PageDiffActionResult>(`/review/${encodeURIComponent(itemId)}/keep`, {
    method: "POST",
  });
}

// --- Config / thresholds editor (config.py, [admin]) ------------------------

export function listAdminConfig(): Promise<ConfigRow[]> {
  return api<ConfigRow[]>("/admin/config");
}

export function updateAdminConfig(key: string, value: unknown, note?: string): Promise<ConfigRow> {
  return api<ConfigRow>(`/admin/config/${encodeURIComponent(key)}`, {
    method: "PUT",
    body: JSON.stringify({ value, note }),
  });
}

// --- Users / can_adjudicate grant (users.py, [admin] — FR-A2/M9) -----------

export function listAdminUsers(): Promise<AdminUserRow[]> {
  return api<AdminUserRow[]>("/admin/users");
}

export function setUserAdjudicate(
  userId: string,
  grant: boolean,
  note?: string,
): Promise<AdjudicateGrantResult> {
  return api<AdjudicateGrantResult>(`/admin/users/${encodeURIComponent(userId)}/adjudicate`, {
    method: "POST",
    body: JSON.stringify({ grant, note }),
  });
}

// --- Ingest trends + eval dashboard (reports.py, [admin], read-only) -------

export function getIngestTrends(weeks?: number): Promise<IngestTrends> {
  return api<IngestTrends>(`/admin/ingest/trends${weeks !== undefined ? `?weeks=${weeks}` : ""}`);
}

export function listEvalRuns(): Promise<EvalRunSummary[]> {
  return api<EvalRunSummary[]>("/admin/eval/runs");
}

export function getEvalRun(runId: string): Promise<EvalReport> {
  return api<EvalReport>(`/admin/eval/runs/${encodeURIComponent(runId)}`);
}

// --- Weekly report + burn-in (weekly.py/burnin.py, [admin]) ----------------

export async function listWeeklyReports(): Promise<WeeklyReportSummary[]> {
  // Backend wraps the index as `{reports: [...]}` (weekly.py `list_weekly`); unwrap
  // so callers get the bare array.
  const { reports } = await api<{ reports: WeeklyReportSummary[] }>("/admin/reports/weekly");
  return reports;
}

export function getWeeklyReport(reportId: string): Promise<WeeklyReportPayload> {
  return api<WeeklyReportPayload>(`/admin/reports/weekly/${encodeURIComponent(reportId)}`);
}

export function generateWeeklyReport(): Promise<WeeklyReportPayload> {
  return api<WeeklyReportPayload>("/admin/reports/weekly/generate", { method: "POST" });
}

export function getBurninStatus(): Promise<BurninStatus> {
  return api<BurninStatus>("/admin/burnin");
}

export function promoteBurnin(note?: string): Promise<BurninPromoteResult> {
  return api<BurninPromoteResult>("/admin/burnin/promote", {
    method: "POST",
    body: JSON.stringify({ note }),
  });
}

// --- Degradations surface (degradations.py, [admin], read-only) ------------
//
// One catalog, three surfaces (`km status`, this, the CLI). Nothing here filters or
// re-postures the payload: a class the server reports as `unsurfaced` or `probe_ok:false`
// must reach the UI intact, because dropping it is exactly how a discoverability surface
// starts lying.

export function getDegradations(hours?: number): Promise<DegradationsReport> {
  return api<DegradationsReport>(
    `/admin/degradations${hours !== undefined ? `?hours=${hours}` : ""}`,
  );
}

export function getDegradationClass(
  classId: string,
  hours?: number,
): Promise<DegradationClassDetail> {
  return api<DegradationClassDetail>(
    `/admin/degradations/${encodeURIComponent(classId)}${hours !== undefined ? `?hours=${hours}` : ""}`,
  );
}

// --- E7: self-health snapshot (OI-238) + disagreements (OI-241), [admin] ----
//
// Paths are the design doc's verbatim `/api/...` names (§1.1, §2). Note they do
// NOT sit under the `/admin` prefix the other admin endpoints use — `/api` is
// added to vite.config.ts's proxy prefix list for that reason.

export function getHealth(): Promise<HealthSnapshotResponse> {
  // Read-only by contract (design §5 delta 3): this GET returns the newest
  // PERSISTED snapshot and never executes a check. Snapshots are written only
  // by `km health` and its (installed-disabled) timer.
  return api<HealthSnapshotResponse>("/api/health");
}

export function listDisagreements(includeSettled = false): Promise<DisagreementsResponse> {
  return api<DisagreementsResponse>(
    `/api/adjudication/disagreements?include_settled=${includeSettled ? "true" : "false"}`,
  );
}

/** POST .../settle — writes the `qa.disagreement_settled` AUDIT MARKER ONLY
 * (design §5 delta 6). It moves no entities: the acting direction is the
 * documented `km entities unmerge --audit-id <id>` command the UI renders. The
 * response body is not depended on — callers refetch the list. */
export function settleDisagreement(verdictId: string, note: string): Promise<unknown> {
  return api<unknown>(`/api/adjudication/disagreements/${encodeURIComponent(verdictId)}/settle`, {
    method: "POST",
    body: JSON.stringify({ note }),
  });
}
