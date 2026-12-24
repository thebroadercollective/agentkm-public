// Synthetic fixtures for the Personal User Stores screens (session 142 lane E-UI). No real personal data: every
// name is invented, the Persian and Cyrillic file names included.
import type { MyStore, StoreDocument, StoreNumbers } from "./store";

export const MiB = 1024 * 1024;

export function storeView(over: Partial<MyStore> = {}): MyStore {
  return {
    enabled: true,
    frozen: false,
    quota_bytes: 100 * MiB,
    used_bytes: 0,
    reserved_bytes: 0,
    remaining_bytes: 100 * MiB,
    upload_limit_bytes: 50 * MiB,
    max_files_per_session: 500,
    retention_days: 14,
    phase: "retrieval",
    indexes_ready: true,
    pages_pending: 0,
    documents_total: 0,
    documents: [],
    folders: [],
    ...over,
  };
}

export function storeDoc(over: Partial<StoreDocument> = {}): StoreDocument {
  return {
    doc_id: "11111111-1111-4111-8111-111111111111",
    filename: "synthetic-notes.pdf",
    bytes: 2 * MiB,
    status: "searchable",
    ingested_at: "2026-11-12T10:00:00Z",
    folder_id: null,
    relpath: null,
    ...over,
  };
}

/** A synthetic Persian file name with Persian digits (PUS-P5-X5). */
export const PERSIAN_NAME =
  "گزارش-آزمایشی-۱۴۰۳-۰۸-۲۲-نسخهٔ-نهایی-بسیار-طولانی-برای-آزمون-چیدمان.pdf";

export function storeNumbers(over: Partial<StoreNumbers> = {}): StoreNumbers {
  return {
    user_id: "u-bob",
    store_id: "u:0123456789abcdef0123456789abcdef",
    enabled: true,
    frozen: false,
    quota_mb: 500,
    purge_requested_at: null,
    purged_at: null,
    indexes_ready: true,
    stats: {
      doc_count: 12,
      chunk_count: 340,
      bytes_used: 37 * MiB + 5,
      docs_queued: 1,
      docs_waiting_for_ocr: 1,
      docs_searchable: 4,
      docs_figures_pending: 1,
      docs_fully_processed: 4,
      docs_failed: 1,
      jobs_open: 3,
      jobs_failed: 1,
      pages_pending: 0,
      last_activity_at: "2026-11-12T10:00:00Z",
      derived_bytes: 9 * MiB,
    },
    failures: [{ stage: "parse", reason_code: "PARSE_ERROR", n: 1 }],
    ...over,
  };
}
