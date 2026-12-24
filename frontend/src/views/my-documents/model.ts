// PUS-T5.2 (session 142 lane E-UI): the pure rules of the My documents screen.
//   * gateSelection — the size total BEFORE any upload: nothing is sent when the selection is over the remaining
//     quota (R-141b-21) or more files than one session takes. The comparison is the server's
//     (km.pus.uploads.open_session: refused when selection > remaining, so "exactly at" is allowed). The client sums
//     EVERY selected file; the server sums only the supported ones, so the client never lets through a selection the
//     server would refuse for size (it can refuse one the server would have taken whole, when unsupported files are
//     in it — the ruled block of R-141b-21 is kept conservative on purpose).
//     A file over the per-file cap is NOT a client block (review MINOR-1): the server refuses the session only when
//     such a file is of a type it takes and skips it otherwise, and the client does not know the accepted types. So
//     the gate names those files as a warning and the open-session call decides (it reserves nothing and accepts no
//     byte when it refuses).
//   * chipFor — the six wire values of CONTRACTS C-C 3.2 and their screen text.
import type { BadgeTone } from "../../components/ui";
import { type DocStatus, type MyStore, formatMB } from "../../api/store";

export interface SelectedSize {
  relpath: string;
  size: number;
}

export type Gate =
  | { ok: true; totalBytes: number; oversize: string[] }
  | { ok: false; reason: "empty" }
  | { ok: false; reason: "store_off" }
  | { ok: false; reason: "too_many_files"; max: number }
  | { ok: false; reason: "over_quota"; totalBytes: number; overByBytes: number };

export function gateSelection(files: SelectedSize[], store: MyStore): Gate {
  if (!store.enabled) return { ok: false, reason: "store_off" };
  if (files.length === 0) return { ok: false, reason: "empty" };
  if (files.length > store.max_files_per_session) {
    return { ok: false, reason: "too_many_files", max: store.max_files_per_session };
  }
  const totalBytes = files.reduce((n, f) => n + f.size, 0);
  if (totalBytes > store.remaining_bytes) {
    return {
      ok: false,
      reason: "over_quota",
      totalBytes,
      overByBytes: totalBytes - store.remaining_bytes,
    };
  }
  const oversize = files.filter((f) => f.size > store.upload_limit_bytes).map((f) => f.relpath);
  return { ok: true, totalBytes, oversize };
}

/** "over by N MB" (rounded up, so a selection one byte over never reads "over by 0 MB"). */
export function overByText(overByBytes: number): string {
  return `over by ${formatMB(overByBytes)}`;
}

export interface Chip {
  label: string;
  tone: BadgeTone;
}

const CHIPS: Record<DocStatus, Chip> = {
  failed: { label: "Failed", tone: "error" },
  waiting_for_ocr: { label: "Waiting for OCR", tone: "warn" },
  queued: { label: "Queued", tone: "neutral" },
  figures_pending: { label: "Searchable · figures pending", tone: "accent" },
  searchable: { label: "Searchable", tone: "ok" },
  fully_processed: { label: "Fully processed", tone: "ok" },
};

/** The chip of one document. `figureDeferred` is the detail route's flag: a `queued` document whose figures are
 * being re-indexed was searchable before and is searchable again after (C-C 3.2), so it does not read "Queued". */
export function chipFor(status: DocStatus, figureDeferred = false): Chip {
  if (status === "queued" && figureDeferred) {
    return { label: "Searchable · re-indexing figures", tone: "accent" };
  }
  return CHIPS[status] ?? { label: String(status), tone: "neutral" };
}
