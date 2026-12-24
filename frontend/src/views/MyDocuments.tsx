// My documents (session 142 lane E-UI, PUS-T5.2, PUS-P5-X2, PUS-P5-X3, PUS-P5-X5): the user's own store.
//
// Usage against the quota; the status lines (switched off, the retrieval-set line, indexes being set up, pages
// being regenerated); drag-and-drop and file / folder pick with the size total BEFORE any upload and the block with
// "over by N MB" (R-141b-21); status chips (C-C 3.2); folders with Re-sync (R-141b-6: nothing is ever deleted by a
// re-sync); Delete with the backup-retention line (R-141b-12; N from the API); the privacy-limit help (R-141b-3).
// Every number comes from GET /me/store. File names are user content: they render with `dir="auto"` inside an
// isolating element, so a Persian or Arabic name keeps its own direction without moving the row's columns.
import { type ChangeEvent, type DragEvent, useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "../api/client";
import { DETAIL_SWITCHED_OFF, scopeRefusalText } from "../api/scope";
import {
  type FolderChoice,
  type MyStore,
  type StoreDocument,
  type StoreDocumentDetail,
  type StoreFolder,
  UploadRefused,
  deleteMyDocument,
  formatMB,
  getMyDocument,
  getMyStore,
  resyncFolder,
} from "../api/store";
import { DocName } from "../components/DocName";
import { useScope } from "../components/scope/ScopeContext";
import {
  Badge,
  Button,
  EmptyState,
  Modal,
  PageHeader,
  Spinner,
  StatusLine,
  Table,
} from "../components/ui";
import type { TableColumn } from "../components/ui";
import styles from "./MyDocuments.module.css";
import { type Gate, chipFor, gateSelection, overByText } from "./my-documents/model";
import { STRINGS, retentionLine } from "./my-documents/strings";
import {
  type Picked,
  dropEntries,
  fromDropEntries,
  fromInputFiles,
  HASH_CONCURRENCY,
  mapLimit,
  sha256Hex,
  uploadPicked,
} from "./my-documents/upload";

const PAGE = 200;

function describe(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function when(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

/** A user-content name: its own direction, isolated from the row (PUS-P5-X5). */
function Name({ text, title }: { text: string; title?: string | null }) {
  if (title) return <DocName name={text} title={title} />; // R-147-197: its stored title, the file name under it
  return (
    <bdi dir="auto" className={styles.name} title={text}>
      {text}
    </bdi>
  );
}

/** The gate's refusal, in words. */
function gateText(g: Gate): string | null {
  if (g.ok) return null;
  switch (g.reason) {
    case "empty":
      return null;
    case "store_off":
      return "Your store is not taking uploads.";
    case "too_many_files":
      return `Too many files for one upload: at most ${g.max}. Upload them in smaller groups.`;
    case "over_quota":
      return `This selection is ${formatMB(g.totalBytes)}: ${overByText(g.overByBytes)} the space left in your store. Nothing was uploaded.`;
  }
}

interface Pending {
  picked: Picked;
  folder: FolderChoice;
  /** What the confirm button says. */
  label: string;
}

export function MyDocuments() {
  const { refreshStore } = useScope();
  const [store, setStore] = useState<MyStore | null>(null);
  const [docs, setDocs] = useState<StoreDocument[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [refused, setRefused] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error" | "info"; text: string } | null>(
    null,
  );
  const [toDelete, setToDelete] = useState<StoreDocument | null>(null);
  const [detail, setDetail] = useState<StoreDocumentDetail | "loading" | null>(null);
  const [resyncTarget, setResyncTarget] = useState<StoreFolder | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const filesInput = useRef<HTMLInputElement | null>(null);
  const folderInput = useRef<HTMLInputElement | null>(null);
  const resyncInput = useRef<HTMLInputElement | null>(null);

  const load = useCallback(async () => {
    try {
      const s = await getMyStore({ limit: PAGE });
      setStore(s);
      setDocs(s.documents);
      setLoadError(null);
      setRefused(null);
    } catch (e) {
      // A store whose purge is requested is the fixed 403 (km.api.deps.require_store_view).
      if (e instanceof ApiError && e.status === 403) setRefused(scopeRefusalText(e.message));
      else setLoadError(describe(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const afterChange = useCallback(async () => {
    await load();
    void refreshStore();
  }, [load, refreshStore]);

  const loadMore = async () => {
    try {
      const s = await getMyStore({ limit: PAGE, offset: docs.length });
      setDocs((d) => [...d, ...s.documents]);
    } catch (e) {
      setNotice({ tone: "error", text: `Could not load more documents: ${describe(e)}` });
    }
  };

  const choose = (picked: Picked, folder?: FolderChoice, label?: string) => {
    if (picked.files.length === 0) return;
    setPending({
      picked,
      folder: folder ?? (picked.folderName ? { name: picked.folderName } : null),
      label: label ?? `Upload ${picked.files.length} file${picked.files.length === 1 ? "" : "s"}`,
    });
  };

  const onFiles = (e: ChangeEvent<HTMLInputElement>, folderPick: boolean) => {
    const list = e.target.files;
    setNotice(null);
    if (list) choose(fromInputFiles(list, folderPick));
    e.target.value = "";
  };

  const onDrop = async (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragOver(false);
    setNotice(null);
    const entries = dropEntries(e.dataTransfer);
    choose(entries ? await fromDropEntries(entries) : fromInputFiles(e.dataTransfer.files, false));
  };

  const gate: Gate | null =
    pending && store
      ? gateSelection(
          pending.picked.files.map((f) => ({ relpath: f.relpath, size: f.file.size })),
          store,
        )
      : null;

  const upload = async () => {
    if (!pending || !gate?.ok) return; // the size total gates every byte (R-141b-21)
    const oversize = gate.oversize;
    setBusy("Uploading…");
    try {
      const out = await uploadPicked(pending.picked, pending.folder, (sent, total) =>
        setBusy(`Uploading… ${sent} of ${total} files sent`),
      );
      const n = (o: string) => out.commit.files.filter((f) => f.outcome === o).length;
      const unsupported = out.session.skipped.length + n("unsupported");
      const parts = [`${n("accepted")} added`];
      if (n("duplicate")) parts.push(`${n("duplicate")} already in your store`);
      if (unsupported) parts.push(`${unsupported} skipped (file type not supported)`);
      setNotice({ tone: "ok", text: `Upload finished: ${parts.join(", ")}.` });
      setPending(null);
    } catch (e) {
      if (e instanceof UploadRefused) {
        const b = e.body;
        setNotice({
          tone: "error",
          text:
            b.detail === "over_quota"
              ? `Not uploaded: the selection is ${overByText(b.over_by_bytes)} the space left in your store.`
              : `Not uploaded: larger than the ${formatMB(b.limit_bytes)} limit per file: ${
                  oversize.length > 0 ? oversize.join(", ") : "a file of this selection"
                }. Remove it and upload again.`,
        });
      } else {
        setNotice({ tone: "error", text: `The upload failed and was cancelled: ${describe(e)}` });
      }
    } finally {
      setBusy(null);
      void afterChange();
    }
  };

  const onResyncPick = async (e: ChangeEvent<HTMLInputElement>) => {
    const target = resyncTarget;
    const list = e.target.files;
    e.target.value = "";
    if (!target || !list) return;
    const picked = fromInputFiles(list, true);
    setNotice(null);
    // Re-sync compares the picked folder with ONE folder record: another folder would read as all "new" and be
    // uploaded into the wrong record (review NIT-4).
    if (picked.folderName !== null && picked.folderName !== target.name) {
      setNotice({
        tone: "error",
        text: `This is the folder “${picked.folderName}”, not “${target.name}”. Pick “${target.name}” to re-sync it.`,
      });
      setResyncTarget(null);
      return;
    }
    setBusy(`Comparing ${picked.files.length} files with your store…`);
    try {
      const listed = await mapLimit(picked.files, HASH_CONCURRENCY, async (f) => ({
        relpath: f.relpath,
        sha256: await sha256Hex(f.file),
        size: f.file.size,
      }));
      const r = await resyncFolder(target.folder_id, listed);
      const send = new Set([...r.new, ...r.changed]);
      const files = picked.files.filter((f) => send.has(f.relpath));
      if (files.length === 0) {
        setNotice({
          tone: "info",
          text: `${target.name}: nothing new or changed (${r.unchanged} unchanged).`,
        });
      } else {
        choose(
          { folderName: target.name, files },
          { folder_id: target.folder_id },
          `Upload ${r.new.length} new and ${r.changed.length} changed`,
        );
        setNotice({
          tone: "info",
          text: `${target.name}: ${r.new.length} new, ${r.changed.length} changed, ${r.unchanged} unchanged. Files no longer in the folder stay in your store.`,
        });
      }
    } catch (err) {
      setNotice({ tone: "error", text: `Re-sync failed: ${describe(err)}` });
    } finally {
      setBusy(null);
      setResyncTarget(null);
    }
  };

  const confirmDelete = async () => {
    if (!toDelete) return;
    setBusy("Deleting…");
    try {
      const r = await deleteMyDocument(toDelete.doc_id);
      setNotice({ tone: "ok", text: `Deleted. ${formatMB(r.freed_bytes)} freed.` });
      setToDelete(null);
    } catch (e) {
      setNotice({ tone: "error", text: `Could not delete: ${describe(e)}` });
    } finally {
      setBusy(null);
      void afterChange();
    }
  };

  const openDetail = async (d: StoreDocument) => {
    setDetail("loading");
    try {
      setDetail(await getMyDocument(d.doc_id));
    } catch (e) {
      setDetail(null);
      setNotice({ tone: "error", text: `Could not load the document: ${describe(e)}` });
    }
  };

  if (refused) {
    return (
      <section className={styles.page}>
        <PageHeader title="My documents" />
        <EmptyState title="Your personal store is not available" description={refused} />
      </section>
    );
  }
  if (loadError) {
    return (
      <section className={styles.page}>
        <PageHeader title="My documents" />
        <EmptyState
          tone="error"
          title="Couldn't load your documents"
          description={loadError}
          action={{ label: "Retry", onClick: () => void load() }}
        />
      </section>
    );
  }
  if (!store) {
    return (
      <section className={styles.page}>
        <PageHeader title="My documents" />
        <Spinner label="Loading your documents" />
      </section>
    );
  }
  if (!store.enabled && !store.frozen) {
    return (
      <section className={styles.page}>
        <PageHeader title="My documents" />
        <EmptyState title="No personal store" description={STRINGS.notEnabled} />
      </section>
    );
  }

  const takesUploads = store.enabled && !busy;
  const usedPct =
    store.quota_bytes > 0 ? Math.min(100, (store.used_bytes / store.quota_bytes) * 100) : 0;
  const reservedPct =
    store.quota_bytes > 0
      ? Math.min(100 - usedPct, (store.reserved_bytes / store.quota_bytes) * 100)
      : 0;
  const deleteLine = retentionLine(store.retention_days);
  const selectedBytes = pending ? pending.picked.files.reduce((n, f) => n + f.file.size, 0) : 0;
  const refusal = gate ? gateText(gate) : null;

  const columns: TableColumn<StoreDocument>[] = [
    {
      key: "name",
      header: "Name",
      render: (d) => (
        <span className={styles.nameCell}>
          <Name text={d.filename} title={d.display_title} />
          {d.relpath && d.relpath !== d.filename && (
            <span className={styles.relpath}>
              <Name text={d.relpath} />
            </span>
          )}
        </span>
      ),
    },
    { key: "size", header: "Size", align: "right", render: (d) => formatMB(d.bytes) },
    {
      key: "status",
      header: "Status",
      render: (d) => {
        const c = chipFor(d.status);
        return <Badge tone={c.tone}>{c.label}</Badge>;
      },
    },
    { key: "added", header: "Added", render: (d) => when(d.ingested_at) },
    {
      key: "actions",
      header: "",
      align: "right",
      render: (d) => (
        <span className={styles.rowActions}>
          <Button size="sm" variant="ghost" onClick={() => void openDetail(d)}>
            Details
          </Button>
          <Button size="sm" variant="secondary" onClick={() => setToDelete(d)} disabled={!!busy}>
            Delete
          </Button>
        </span>
      ),
    },
  ];

  return (
    <section className={styles.page}>
      <PageHeader
        title="My documents"
        description="Your own store. To ask it, choose My documents in the sidebar."
      />

      <div className={styles.usage} data-testid="usage">
        <div className={styles.usageText}>
          <strong>{formatMB(store.used_bytes)}</strong> of {formatMB(store.quota_bytes)} used
          {store.reserved_bytes > 0 && (
            <> · {formatMB(store.reserved_bytes)} reserved by uploads in progress</>
          )}
          {" · "}
          {formatMB(store.remaining_bytes)} left · {store.documents_total} document
          {store.documents_total === 1 ? "" : "s"}
        </div>
        <div
          className={styles.meter}
          role="meter"
          aria-label="Space used"
          aria-valuemin={0}
          aria-valuemax={store.quota_bytes}
          aria-valuenow={store.used_bytes}
        >
          <span className={styles.meterUsed} style={{ width: `${usedPct}%` }} />
          <span className={styles.meterReserved} style={{ width: `${reservedPct}%` }} />
        </div>
      </div>

      <div className={styles.lines} data-testid="status-lines">
        {store.frozen && (
          <StatusLine tone="warn">{scopeRefusalText(DETAIL_SWITCHED_OFF)}</StatusLine>
        )}
        {store.phase === "retrieval" && (
          <StatusLine tone="info">{STRINGS.retrievalSetLine}</StatusLine>
        )}
        {store.enabled && !store.indexes_ready && (
          <StatusLine tone="info">{STRINGS.indexesPending}</StatusLine>
        )}
        {store.pages_pending > 0 && (
          <StatusLine tone="info">
            {store.pages_pending} page{store.pages_pending === 1 ? " is" : "s are"} being
            regenerated after a change.
          </StatusLine>
        )}
        {notice && <StatusLine tone={notice.tone}>{notice.text}</StatusLine>}
        {busy && <Spinner label={busy} />}
      </div>

      {store.enabled && (
        <div
          className={[styles.drop, dragOver ? styles.dropOver : ""].filter(Boolean).join(" ")}
          data-testid="drop-zone"
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(e) => void onDrop(e)}
        >
          <p className={styles.dropText}>Drop files or a folder here, or</p>
          <div className={styles.dropActions}>
            <Button onClick={() => filesInput.current?.click()} disabled={!takesUploads}>
              Choose files
            </Button>
            <Button
              variant="secondary"
              onClick={() => folderInput.current?.click()}
              disabled={!takesUploads}
            >
              Choose a folder
            </Button>
          </div>
          <p className={styles.fine}>
            Up to {formatMB(store.upload_limit_bytes)} per file and {store.max_files_per_session}{" "}
            files at a time. Files of a type AgentKM cannot read are skipped (and listed after the
            upload), but the size total here counts every selected file. {STRINGS.figuresLine}
          </p>
          <input
            ref={filesInput}
            type="file"
            multiple
            hidden
            data-testid="pick-files"
            onChange={(e) => onFiles(e, false)}
          />
          <input
            ref={(el) => {
              folderInput.current = el;
              el?.setAttribute("webkitdirectory", "");
            }}
            type="file"
            multiple
            hidden
            data-testid="pick-folder"
            onChange={(e) => onFiles(e, true)}
          />
        </div>
      )}

      {pending && gate && (
        <div className={styles.selection} data-testid="selection">
          <p className={styles.selectionText}>
            {pending.picked.folderName && (
              <>
                Folder <Name text={pending.picked.folderName} />:{" "}
              </>
            )}
            {pending.picked.files.length} file{pending.picked.files.length === 1 ? "" : "s"},{" "}
            {formatMB(selectedBytes)} in total · {formatMB(store.remaining_bytes)} left in your
            store
          </p>
          {refusal && <StatusLine tone="error">{refusal}</StatusLine>}
          {gate.ok && gate.oversize.length > 0 && (
            <StatusLine tone="warn">
              Larger than the {formatMB(store.upload_limit_bytes)} limit per file:{" "}
              {gate.oversize.join(", ")}. If AgentKM reads that type, the upload is refused; if it
              does not, the file is skipped.
            </StatusLine>
          )}
          <div className={styles.selectionActions}>
            <Button variant="ghost" onClick={() => setPending(null)} disabled={!!busy}>
              Cancel
            </Button>
            <Button onClick={() => void upload()} disabled={!gate.ok || !!busy}>
              {pending.label}
            </Button>
          </div>
        </div>
      )}

      {store.folders.length > 0 && (
        <div className={styles.section}>
          <h2 className={styles.h2}>Folders</h2>
          <p className={styles.fine}>{STRINGS.resyncLine}</p>
          <ul className={styles.folders}>
            {store.folders.map((f) => (
              <li key={f.folder_id} className={styles.folder}>
                <Name text={f.name} />
                <span className={styles.folderMeta}>
                  {f.file_count} file{f.file_count === 1 ? "" : "s"} · last synced{" "}
                  {when(f.last_synced_at)}
                </span>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={!takesUploads}
                  onClick={() => {
                    setResyncTarget(f);
                    resyncInput.current?.click();
                  }}
                >
                  Re-sync
                </Button>
              </li>
            ))}
          </ul>
          <input
            ref={(el) => {
              resyncInput.current = el;
              el?.setAttribute("webkitdirectory", "");
            }}
            type="file"
            multiple
            hidden
            data-testid="pick-resync"
            onChange={(e) => void onResyncPick(e)}
          />
        </div>
      )}

      <div className={styles.section}>
        <h2 className={styles.h2}>Documents</h2>
        <div className={styles.tableWrap}>
          <Table
            columns={columns}
            rows={docs}
            rowKey={(d) => d.doc_id}
            caption="Your documents"
            emptyMessage="No documents yet. Upload files or a folder above."
          />
        </div>
        {docs.length < store.documents_total && (
          <p className={styles.more}>
            Showing {docs.length} of {store.documents_total}.{" "}
            <Button size="sm" variant="ghost" onClick={() => void loadMore()}>
              Show more
            </Button>
          </p>
        )}
      </div>

      <aside
        className={styles.help}
        aria-labelledby="privacy-heading"
        data-string-key="privacyLimit"
      >
        <h2 id="privacy-heading" className={styles.h2}>
          {STRINGS.privacyHeading}
        </h2>
        <p>{STRINGS.privacyLimit}</p>
      </aside>

      <Modal
        open={toDelete !== null}
        onClose={() => !busy && setToDelete(null)}
        title="Delete this document?"
        footer={
          <>
            <Button variant="ghost" onClick={() => setToDelete(null)} disabled={!!busy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void confirmDelete()} disabled={!!busy}>
              Delete
            </Button>
          </>
        }
      >
        {toDelete && (
          <div className={styles.form}>
            <p>
              <Name text={toDelete.filename} title={toDelete.display_title} /> (
              {formatMB(toDelete.bytes)}) is deleted from your store, with everything AgentKM
              derived from it. Past answers that cited it will say “source deleted”.
            </p>
            {deleteLine && <p data-testid="retention-line">{deleteLine}</p>}
          </div>
        )}
      </Modal>

      <Modal
        open={detail !== null}
        onClose={() => setDetail(null)}
        title={
          detail && detail !== "loading" ? (
            <DocName name={detail.filename} title={detail.display_title} />
          ) : (
            "Document"
          )
        }
      >
        {detail === "loading" && <Spinner label="Loading the document" />}
        {detail && detail !== "loading" && (
          <div className={styles.form} data-testid="document-detail">
            <p>
              <Badge tone={chipFor(detail.status, detail.figure_deferred).tone}>
                {chipFor(detail.status, detail.figure_deferred).label}
              </Badge>
            </p>
            <p className={styles.fine}>
              {formatMB(detail.bytes)}
              {detail.page_count !== null && <> · {detail.page_count} pages</>}
              {detail.language && <> · language {detail.language}</>}
              {detail.source_type && <> · {detail.source_type}</>}
            </p>
            {detail.stages.length > 0 && (
              <ul className={styles.stages}>
                {detail.stages.map((s) => (
                  <li key={s.stage}>
                    <code>{s.stage}</code> {s.status}
                    {s.reason_code ? ` (${s.reason_code})` : ""}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Modal>
    </section>
  );
}
