// Admin Users — Personal User Stores (session 142 lane E-UI, PUS-T5.3; CONTRACTS C-C 3.4, 3.5; DESIGN section 5).
//
//   * StoreDialog: the Personal store toggle and the Quota (MB) field, saved with the required audit note through
//     POST /admin/users/{id}/store (OFF = freeze: uploads and asks are refused, nothing is deleted; ON restores).
//   * NumbersDialog: the store's metadata view. Admins see numbers only (R-141b-3): the dialog renders a FIXED list
//     of numeric keys from km.api.users.StoreNumbers, so a field the server might add later is never shown by
//     accident, and no file name or other text of the store can reach this screen.
//   * DeleteUserDialog: the user-delete confirm naming "N documents, X MB" (the live values), sent back as the
//     three confirm values. A stale confirm (the numbers moved) shows the new numbers and asks again.
import { useEffect, useState } from "react";

import {
  MB,
  type StoreNumbers,
  type UserStoreSummary,
  deleteUser,
  formatMB,
  getUserStore,
  setUserStore,
} from "../../api/store";
import { Badge, Button, Modal, Spinner, StatusLine } from "../../components/ui";
import styles from "./Users.module.css";

function describe(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export interface StoreTarget {
  user_id: string;
  label: string;
  store: UserStoreSummary | null;
}

/** The store column of a user row. */
export function StoreSummary({ store }: { store: UserStoreSummary | null | undefined }) {
  if (!store) return <span className={styles.none}>No store</span>;
  return (
    <span className={styles.who}>
      {store.frozen ? (
        <Badge tone="warn">Switched off</Badge>
      ) : store.enabled ? (
        <Badge tone="ok">On</Badge>
      ) : (
        <Badge tone="neutral">Off</Badge>
      )}
      <span className={styles.whoId}>
        {formatMB(store.bytes_used)} of {store.quota_mb} MB
      </span>
    </span>
  );
}

export function StoreDialog({
  target,
  onClose,
  onSaved,
}: {
  target: StoreTarget | null;
  onClose: () => void;
  onSaved: (message: string) => void;
}) {
  const [enabled, setEnabled] = useState(false);
  const [quota, setQuota] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!target) return;
    setEnabled(target.store ? target.store.enabled && !target.store.frozen : true);
    setQuota(target.store ? String(target.store.quota_mb) : "");
    setNote("");
    setError(null);
  }, [target]);

  const submit = async () => {
    if (!target) return;
    const trimmed = note.trim();
    if (!trimmed) {
      setError("An audit note is required.");
      return;
    }
    const q = quota.trim() === "" ? null : Number(quota);
    if (q !== null && !(Number.isInteger(q) && q > 0)) {
      setError("The quota is a whole number of MB, more than 0.");
      return;
    }
    if (enabled && !target.store && q === null) {
      setError("A new store needs a quota.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const r = await setUserStore(target.user_id, { enabled, quota_mb: q, note: trimmed });
      onSaved(
        `${target.label}: personal store ${r.store.enabled ? "on" : "switched off"}, quota ${r.store.quota_mb} MB. Recorded in the audit log.`,
      );
    } catch (e) {
      const msg = describe(e);
      setError(
        msg === "purge_pending"
          ? "This store is being purged; it cannot be changed."
          : `Could not save: ${msg}`,
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={target !== null}
      onClose={() => !busy && onClose()}
      title="Personal store"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button variant="primary" onClick={() => void submit()} disabled={busy}>
            {busy ? "Saving…" : "Save"}
          </Button>
        </>
      }
    >
      {target && (
        <div className={styles.form}>
          <p className={styles.prompt}>
            Personal store for <strong>{target.label}</strong>
          </p>
          <label className={styles.check}>
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />
            Personal store on
          </label>
          <p className={styles.fine}>
            Off switches the store off: the user cannot upload to it or ask it, and nothing in it is
            deleted. On switches it back on. A lower quota blocks new uploads only.
          </p>
          <label className={styles.field}>
            Quota (MB)
            <input
              type="number"
              min={1}
              step={1}
              inputMode="numeric"
              value={quota}
              onChange={(e) => setQuota(e.target.value)}
            />
          </label>
          <label className={styles.field}>
            Audit note
            <textarea
              value={note}
              onChange={(e) => setNote(e.target.value)}
              rows={3}
              placeholder="Why is this changing?"
            />
          </label>
          {error && <p className={styles.formError}>{error}</p>}
        </div>
      )}
    </Modal>
  );
}

/** The numbers the metadata view shows, by key: nothing outside this list is ever rendered. */
const COUNTS: { key: keyof StoreNumbers["stats"]; label: string }[] = [
  { key: "doc_count", label: "Documents" },
  { key: "chunk_count", label: "Passages" },
  { key: "docs_queued", label: "Queued" },
  { key: "docs_waiting_for_ocr", label: "Waiting for OCR" },
  { key: "docs_searchable", label: "Searchable" },
  { key: "docs_figures_pending", label: "Searchable · figures pending" },
  { key: "docs_fully_processed", label: "Fully processed" },
  { key: "docs_failed", label: "Failed" },
  { key: "jobs_open", label: "Jobs open" },
  { key: "jobs_failed", label: "Jobs failed" },
  { key: "pages_pending", label: "Pages pending" },
];

function asNumber(v: unknown): string {
  return typeof v === "number" && Number.isFinite(v) ? String(v) : "—";
}

const CODE = /^[A-Za-z0-9_]{1,64}$/;

export function NumbersDialog({
  target,
  onClose,
}: {
  target: StoreTarget | null;
  onClose: () => void;
}) {
  const [numbers, setNumbers] = useState<StoreNumbers | null | "loading">("loading");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!target) return;
    let cancelled = false;
    setNumbers("loading");
    setError(null);
    getUserStore(target.user_id)
      .then((n) => !cancelled && setNumbers(n))
      .catch((e: unknown) => !cancelled && setError(describe(e)));
    return () => {
      cancelled = true;
    };
  }, [target]);

  const n = numbers !== "loading" ? numbers : null;
  return (
    <Modal open={target !== null} onClose={onClose} title="Store numbers">
      {target && (
        <div className={styles.form} data-testid="store-numbers">
          <p className={styles.fine}>
            Numbers only: administrators never see the documents, their names or their text.
          </p>
          {error && <StatusLine tone="error">Could not load the numbers: {error}</StatusLine>}
          {!error && numbers === "loading" && <Spinner label="Loading the numbers" />}
          {!error && numbers === null && <p>{target.label} has no personal store.</p>}
          {n && (
            <>
              <p>
                <strong>{formatMB(n.stats.bytes_used)}</strong> used of {asNumber(n.quota_mb)} MB ·
                derived files {formatMB(n.stats.derived_bytes)} ·{" "}
                {n.frozen ? "switched off" : n.enabled ? "on" : "off"}
                {n.purge_requested_at ? " · purge requested" : ""} · indexes{" "}
                {n.indexes_ready ? "ready" : "not ready"}
              </p>
              <dl className={styles.numbers}>
                {COUNTS.map((c) => (
                  <div key={c.key}>
                    <dt>{c.label}</dt>
                    <dd>{asNumber(n.stats[c.key])}</dd>
                  </div>
                ))}
                <div>
                  <dt>Last activity</dt>
                  <dd>
                    {n.stats.last_activity_at
                      ? new Date(n.stats.last_activity_at)
                          .toISOString()
                          .slice(0, 16)
                          .replace("T", " ")
                      : "—"}
                  </dd>
                </div>
              </dl>
              {n.failures.length > 0 && (
                <table className={styles.failures}>
                  <caption>Failures by stage and error class</caption>
                  <thead>
                    <tr>
                      <th>Stage</th>
                      <th>Error class</th>
                      <th>Documents</th>
                    </tr>
                  </thead>
                  <tbody>
                    {n.failures.map((f) => (
                      <tr key={`${f.stage}/${f.reason_code}`}>
                        <td>{CODE.test(f.stage) ? f.stage : "—"}</td>
                        <td>{CODE.test(f.reason_code) ? f.reason_code : "—"}</td>
                        <td>{asNumber(f.n)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </>
          )}
        </div>
      )}
    </Modal>
  );
}

/** "N documents, X MB": the words of the server's own confirm echo (km.api.users.confirm_echo; MB rounded down). */
export function confirmEcho(docCount: number, bytes: number): string {
  // The server's own words, verbatim (km.api.users.confirm_echo: always "documents"; review NIT-1).
  return `${docCount} documents, ${Math.floor(bytes / MB)} MB`;
}

interface Live {
  docCount: number;
  bytes: number;
}

export function DeleteUserDialog({
  target,
  onClose,
  onDone,
}: {
  target: StoreTarget | null;
  onClose: () => void;
  onDone: (message: string) => void;
}) {
  const [live, setLive] = useState<Live | null>(null);
  const [typed, setTyped] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [moved, setMoved] = useState(false);

  useEffect(() => {
    if (!target) return;
    let cancelled = false;
    setLive(null);
    setTyped("");
    setNote("");
    setError(null);
    setMoved(false);
    // The live values the server will compare (km.api.users.live_values): zeros without a store or once purged.
    getUserStore(target.user_id)
      .then((n) => {
        if (cancelled) return;
        setLive(
          n === null || n.purged_at !== null
            ? { docCount: 0, bytes: 0 }
            : { docCount: n.stats.doc_count, bytes: n.stats.bytes_used },
        );
      })
      .catch((e: unknown) => !cancelled && setError(`Could not read the store: ${describe(e)}`));
    return () => {
      cancelled = true;
    };
  }, [target]);

  const submit = async () => {
    if (!target || !live) return;
    const trimmed = note.trim();
    if (typed.trim() !== target.user_id) {
      setError(`Type the user id (${target.user_id}) to confirm.`);
      return;
    }
    if (!trimmed) {
      setError("An audit note is required.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const out = await deleteUser(target.user_id, {
        confirm_user_id: typed.trim(),
        confirm_doc_count: live.docCount,
        confirm_bytes: live.bytes,
        note: trimmed,
      });
      if (out.kind === "deleted") onDone(`${target.label} was deleted. Recorded in the audit log.`);
      else if (out.kind === "purge_pending") {
        onDone(
          `${target.label}: the personal store is switched off and its purge is queued; the user can no longer sign in and is deleted when the purge finishes.`,
        );
      } else if (out.kind === "stale_confirm") {
        setLive({ docCount: out.doc_count, bytes: out.bytes_used });
        setMoved(true);
      } else {
        setError("You cannot delete your own account.");
      }
    } catch (e) {
      setError(`Could not delete: ${describe(e)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={target !== null}
      onClose={() => !busy && onClose()}
      title="Delete user"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button variant="primary" onClick={() => void submit()} disabled={busy || live === null}>
            {busy ? "Deleting…" : "Delete user"}
          </Button>
        </>
      }
    >
      {target && (
        <div className={styles.form}>
          {live === null && !error && <Spinner label="Reading the store" />}
          {live && (
            <p className={styles.prompt} data-testid="delete-confirm-values">
              Delete <strong>{target.label}</strong> and their personal store:{" "}
              <strong>{confirmEcho(live.docCount, live.bytes)}</strong>.
            </p>
          )}
          {moved && live && (
            <StatusLine tone="warn">
              The store changed while this dialog was open: it now holds{" "}
              {confirmEcho(live.docCount, live.bytes)}. Check, then confirm again.
            </StatusLine>
          )}
          <p className={styles.fine}>
            The store is switched off at once and purged by a background job; the user cannot sign
            in from then on. Backup copies expire on the backup's own schedule.
          </p>
          <label className={styles.field}>
            Type the user id to confirm
            <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
          </label>
          <label className={styles.field}>
            Audit note
            <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} />
          </label>
          {error && <p className={styles.formError}>{error}</p>}
        </div>
      )}
    </Modal>
  );
}
