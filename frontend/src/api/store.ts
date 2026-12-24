// Personal User Stores (session 142 lane E-UI): typed wrappers for the always-personal family `/me/store/*` and the
// admin's store routes (CONTRACTS C-C 3.3-3.5). Wire shapes mirror the server's own models and handlers on branch
// pus-2: km.api.store (my_store, my_document, delete_my_document, open_upload_session, upload_files, commit,
// discard, resync) and km.api.users (UserStoreSummary, StoreEnvelope, StoreNumbers, DeleteBody, DeleteResult).
// Every call goes through `api()` (client.ts), so the 401 / error / scope-refusal path is the shared one.
import { ApiError, api } from "./client";

// --- the status vocabulary (CONTRACTS C-C 3.2) --------------------------------------------------------------------

export type DocStatus =
  "failed" | "waiting_for_ocr" | "queued" | "figures_pending" | "searchable" | "fully_processed";

export const DOC_STATUSES: readonly DocStatus[] = [
  "failed",
  "waiting_for_ocr",
  "queued",
  "figures_pending",
  "searchable",
  "fully_processed",
];

// --- GET /me/store --------------------------------------------------------------------------------------------------

export interface StoreDocument {
  doc_id: string;
  filename: string;
  /** R-147-197: the document's stored title, when it has one that is shown; absent otherwise. */
  display_title?: string;
  bytes: number;
  status: DocStatus;
  ingested_at: string | null;
  folder_id: string | null;
  relpath: string | null;
}

export interface StoreFolder {
  folder_id: string;
  name: string;
  file_count: number;
  last_synced_at: string | null;
}

export interface MyStore {
  enabled: boolean;
  frozen: boolean;
  quota_bytes: number;
  used_bytes: number;
  reserved_bytes: number;
  remaining_bytes: number;
  upload_limit_bytes: number;
  max_files_per_session: number;
  retention_days: number;
  phase: "ingestion" | "retrieval";
  indexes_ready: boolean;
  pages_pending: number;
  documents_total: number;
  documents: StoreDocument[];
  folders: StoreFolder[];
}

export interface StoreDocumentDetail extends StoreDocument {
  page_count: number | null;
  language: string | null;
  source_type: string | null;
  figure_deferred: boolean;
  stages: { stage: string; status: string; reason_code: string | null }[];
}

export function getMyStore(params: { limit?: number; offset?: number } = {}): Promise<MyStore> {
  const qs = new URLSearchParams();
  if (params.limit !== undefined) qs.set("limit", String(params.limit));
  if (params.offset !== undefined) qs.set("offset", String(params.offset));
  const s = qs.toString();
  return api<MyStore>(`/me/store${s ? `?${s}` : ""}`);
}

export function getMyDocument(docId: string): Promise<StoreDocumentDetail> {
  return api<StoreDocumentDetail>(`/me/store/documents/${encodeURIComponent(docId)}`);
}

export interface DeleteDocumentResult {
  deleted: true;
  doc_id: string;
  freed_bytes: number;
}

export function deleteMyDocument(docId: string): Promise<DeleteDocumentResult> {
  return api<DeleteDocumentResult>(`/me/store/documents/${encodeURIComponent(docId)}`, {
    method: "DELETE",
  });
}

// --- upload sessions ----------------------------------------------------------------------------------------------

export type FolderChoice = { name: string } | { folder_id: string } | null;

export interface UploadSession {
  session_id: string;
  expires_at: string;
  reserved_bytes: number;
  slack_bytes: number;
  files: { relpath: string; file_seq: number }[];
  skipped: { relpath: string; reason: "unsupported" }[];
}

/** The 413 bodies of `POST /me/store/upload-session` (nothing reserved, no byte accepted). */
export type UploadRefusal =
  | {
      detail: "over_quota";
      selection_bytes: number;
      remaining_bytes: number;
      over_by_bytes: number;
    }
  | { detail: "file_too_large"; limit_bytes: number };

export class UploadRefused extends Error {
  readonly body: UploadRefusal;
  constructor(body: UploadRefusal) {
    super(body.detail);
    this.name = "UploadRefused";
    this.body = body;
  }
}

/** POST /me/store/upload-session. The two 413 bodies carry numbers the screen shows, so this call reads them itself
 * (api() keeps only `detail`). */
export async function openUploadSession(
  files: { relpath: string; size: number }[],
  folder: FolderChoice,
): Promise<UploadSession> {
  try {
    return await api<UploadSession>("/me/store/upload-session", {
      method: "POST",
      body: JSON.stringify({ files, folder }),
    });
  } catch (e) {
    if (e instanceof ApiError && e.status === 413 && e.body !== undefined) {
      const b = e.body as Partial<UploadRefusal>;
      if (b.detail === "over_quota" || b.detail === "file_too_large") {
        throw new UploadRefused(b as UploadRefusal);
      }
    }
    throw e;
  }
}

export interface ReceivedParts {
  received: { file_seq: number; bytes: number }[];
  received_bytes: number;
}

/** POST /me/store/upload-session/{id}/files — multipart; each part's field name is its `file_seq` (the filename is
 * ignored: the relpath was declared). */
export function uploadSessionFiles(
  sessionId: string,
  parts: { file_seq: number; file: Blob }[],
): Promise<ReceivedParts> {
  const fd = new FormData();
  for (const p of parts) fd.append(String(p.file_seq), p.file, `part-${p.file_seq}`);
  return api<ReceivedParts>(`/me/store/upload-session/${encodeURIComponent(sessionId)}/files`, {
    method: "POST",
    body: fd,
  });
}

export interface CommitResult {
  session_id: string;
  files: {
    file_seq: number;
    relpath: string;
    outcome: "accepted" | "duplicate" | "unsupported";
    doc_id: string | null;
  }[];
  used_bytes: number;
  remaining_bytes: number;
}

export function commitUploadSession(sessionId: string): Promise<CommitResult> {
  return api<CommitResult>(`/me/store/upload-session/${encodeURIComponent(sessionId)}/commit`, {
    method: "POST",
  });
}

export function discardUploadSession(sessionId: string): Promise<{ discarded: true }> {
  return api<{ discarded: true }>(`/me/store/upload-session/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
  });
}

export interface ResyncResult {
  new: string[];
  changed: string[];
  unchanged: number;
}

/** POST /me/store/resync/{folder_id}: never deletes and never writes a document (R-141b-6). */
export function resyncFolder(
  folderId: string,
  files: { relpath: string; sha256: string; size: number }[],
): Promise<ResyncResult> {
  return api<ResyncResult>(`/me/store/resync/${encodeURIComponent(folderId)}`, {
    method: "POST",
    body: JSON.stringify({ files }),
  });
}

// --- the admin's store routes (CONTRACTS C-C 3.4, 3.5) -----------------------------------------------------------

/** `GET /admin/users` rows gain `store` (km.api.users.UserStoreSummary). */
export interface UserStoreSummary {
  enabled: boolean;
  frozen: boolean;
  quota_mb: number;
  bytes_used: number;
}

export interface StoreState {
  store_id: string;
  enabled: boolean;
  frozen: boolean;
  quota_mb: number;
  created_at: string | null;
  indexes_ready: boolean;
  purge_requested: boolean;
}

export function setUserStore(
  userId: string,
  body: { enabled: boolean; quota_mb: number | null; note: string },
): Promise<{ user_id: string; store: StoreState }> {
  return api<{ user_id: string; store: StoreState }>(
    `/admin/users/${encodeURIComponent(userId)}/store`,
    { method: "POST", body: JSON.stringify(body) },
  );
}

/** km.api.users.StoreStats — numbers and one timestamp only. */
export interface StoreStats {
  doc_count: number;
  chunk_count: number;
  bytes_used: number;
  docs_queued: number;
  docs_waiting_for_ocr: number;
  docs_searchable: number;
  docs_figures_pending: number;
  docs_fully_processed: number;
  docs_failed: number;
  jobs_open: number;
  jobs_failed: number;
  pages_pending: number;
  last_activity_at: string | null;
  derived_bytes: number;
}

/** km.api.users.StoreNumbers — the admin's metadata view: ids, numbers, booleans, timestamps and two code columns. */
export interface StoreNumbers {
  user_id: string;
  store_id: string;
  enabled: boolean;
  frozen: boolean;
  quota_mb: number;
  purge_requested_at: string | null;
  purged_at: string | null;
  indexes_ready: boolean;
  stats: StoreStats;
  failures: { stage: string; reason_code: string; n: number }[];
}

/** GET /admin/users/{id}/store; null when the user has no store (404). */
export async function getUserStore(userId: string): Promise<StoreNumbers | null> {
  try {
    return await api<StoreNumbers>(`/admin/users/${encodeURIComponent(userId)}/store`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

export type DeleteUserOutcome =
  | { kind: "deleted" }
  | { kind: "purge_pending" }
  | { kind: "stale_confirm"; doc_count: number; bytes_used: number }
  | { kind: "cannot_delete_self" };

/** POST /admin/users/{id}/delete with the three confirm values (CONTRACTS C-C 3.5). 200 deleted, 202 purge pending;
 * 409 `stale_confirm` (with the live values) and 409 `cannot_delete_self` are outcomes, not errors. */
export async function deleteUser(
  userId: string,
  body: { confirm_user_id: string; confirm_doc_count: number; confirm_bytes: number; note: string },
): Promise<DeleteUserOutcome> {
  try {
    const r = await api<{ status: "deleted" | "purge_pending" }>(
      `/admin/users/${encodeURIComponent(userId)}/delete`,
      { method: "POST", body: JSON.stringify(body) },
    );
    return { kind: r.status };
  } catch (e) {
    if (e instanceof ApiError && e.status === 409) {
      if (e.message === "cannot_delete_self") return { kind: "cannot_delete_self" };
      const b = (e.body ?? {}) as { detail?: string; doc_count?: number; bytes_used?: number };
      if (
        b.detail === "stale_confirm" &&
        typeof b.doc_count === "number" &&
        typeof b.bytes_used === "number"
      ) {
        return { kind: "stale_confirm", doc_count: b.doc_count, bytes_used: b.bytes_used };
      }
    }
    throw e;
  }
}

// --- the entity split in scope `mine` (km.api.entities, R-141b-18) ------------------------------------------------

export interface EntityMerge {
  audit_id: number;
  winner_id: string;
  loser_id: string;
  merged_at: string;
}

export function listEntityMerges(entityId: string): Promise<EntityMerge[]> {
  return api<EntityMerge[]>(`/entities/${encodeURIComponent(entityId)}/merges`);
}

export function splitEntity(
  entityId: string,
  auditId: number,
  note: string,
): Promise<{ split: true; winner_id: string; loser_id: string }> {
  return api<{ split: true; winner_id: string; loser_id: string }>(
    `/entities/${encodeURIComponent(entityId)}/split`,
    { method: "POST", body: JSON.stringify({ audit_id: auditId, note }) },
  );
}

// --- numbers on screen ----------------------------------------------------------------------------------------------

export const MB = 1024 * 1024;

/** Bytes as MB for the screen (sizes travel as bytes; the screen renders MB). One decimal under 10 MB. */
export function formatMB(bytes: number): string {
  const mb = bytes / MB;
  if (mb === 0) return "0 MB";
  if (mb < 10) return `${(Math.ceil(mb * 10) / 10).toFixed(1)} MB`;
  return `${Math.ceil(mb)} MB`;
}
