// Documents admin tab (W11-DEL DEL-7; DESIGN-W11DEL r1 A45.5; PLAN-W11DEL r0 DEL-7; OI-1145): the SHARED store's
// documents, listed and searched on the server, several selected, ONE confirmation that shows what goes (documents,
// passages, facts, relations, pages touched, attachments, queued and running jobs) and asks for the document count
// typed back (DeleteUserDialog's form, views/admin/UserStore.tsx), then ONE request with the two counts the admin saw
// (A45.2) and the per-document result. Patterns reused: the review queue's row selection and batch bar
// (components/ReviewQueue.tsx, views/Review.tsx), the Modal confirm of the personal delete (views/MyDocuments.tsx).
//
// LEVERS OFF = today's product: with [removal].enabled off (or a server that does not say) the list is read-only and
// the remove control is hidden, with the reason in plain words. A removed document is gone for good (R-147-71: no
// tombstone, no restore; the same file may be submitted again as a new document); past answers and old page
// revisions keep their citations, shown as "source removed" (R-147-72, R-147-73). Scope `mine` never lists the shared
// store here (the owner deletes his own documents under My documents). Every route is read through api/removal.ts.
import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import {
  confirmOf,
  fileStepText,
  listDocuments,
  outcomeText,
  previewRemoval,
  removalOffReason,
  removeDocuments,
  wasRemoved,
} from "../../api/removal";
import type {
  AdminDocument,
  AdminDocumentList,
  RemovalBatchResult,
  RemovalPreview,
} from "../../api/types";
import { DocName, docFileLabel, docNameText } from "../../components/DocName";
import { useScope } from "../../components/scope/ScopeContext";
import { Badge, Button, EmptyState, Modal, Spinner, StatusLine, Table } from "../../components/ui";
import type { TableColumn } from "../../components/ui";
import styles from "./Documents.module.css";
import { WaitingVersions } from "./WaitingVersions";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function n(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** The same as one string for the dialogs and results, led by the stored title when it has one (R-147-197). */
export function docLabel(
  d: Pick<AdminDocument, "doc_id" | "title" | "display_title" | "filename">,
): string {
  return docNameText(docFileLabel(d), d.display_title);
}

// The reason the remove control is not offered lives with the routes' words (api/removal.ts).
export { removalOffReason };

type ListState =
  | { kind: "loading" }
  | { kind: "ok"; list: AdminDocumentList }
  | { kind: "absent" }
  | { kind: "forbidden" }
  | { kind: "error"; message: string };

export interface DocumentsProps {
  /** Rows per page (the list route's `limit`). */
  pageSize?: number;
}

export function Documents({ pageSize = 50 }: DocumentsProps) {
  const { scope } = useScope();
  if (scope === "mine") {
    return (
      <section className={styles.page}>
        <h2 className={styles.heading}>Documents</h2>
        <EmptyState
          title="The team corpus's documents"
          description={
            "The shared knowledge base's documents are managed in Team corpus. Switch to Team corpus to list " +
            "or remove them; your own documents are under My documents."
          }
        />
      </section>
    );
  }
  return <SharedDocuments pageSize={pageSize} />;
}

function SharedDocuments({ pageSize }: { pageSize: number }) {
  const [state, setState] = useState<ListState>({ kind: "loading" });
  const [typedQuery, setTypedQuery] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<string[]>([]);
  // Every document this screen has listed, by id: the dialog and the results name documents by their label.
  const [known, setKnown] = useState<Record<string, AdminDocument>>({});
  const [removing, setRemoving] = useState<string[] | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [reloads, setReloads] = useState(0);

  const load = useCallback(async () => {
    try {
      const list = await listDocuments({ limit: pageSize, offset, q: query || undefined });
      const docs = Array.isArray(list?.documents) ? list.documents : [];
      // Defensive: paging numbers the server leaves out read as this page's own.
      setState({
        kind: "ok",
        list: {
          ...list,
          documents: docs,
          total: Number.isFinite(list?.total) ? list.total : offset + docs.length,
          offset: Number.isFinite(list?.offset) ? list.offset : offset,
        },
      });
      setKnown((prev) => {
        const next = { ...prev };
        for (const d of docs) next[d.doc_id] = d;
        return next;
      });
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 405))
        setState({ kind: "absent" });
      else if (e instanceof ApiError && e.status === 403) setState({ kind: "forbidden" });
      else setState({ kind: "error", message: describeError(e) });
    }
  }, [pageSize, offset, query]);

  useEffect(() => {
    void load();
  }, [load, reloads]);

  const labelOf = useCallback(
    (docId: string) => (known[docId] ? docLabel(known[docId]) : docId),
    [known],
  );

  if (state.kind === "forbidden") {
    return (
      <section className={styles.page}>
        <h2 className={styles.heading}>Documents</h2>
        <EmptyState
          tone="error"
          title="Admin role required"
          description="Listing and removing the shared store's documents is an admin-only action."
        />
      </section>
    );
  }
  if (state.kind === "absent") {
    return (
      <section className={styles.page}>
        <h2 className={styles.heading}>Documents</h2>
        <EmptyState
          title="This server has no document list yet"
          description="The shared store's document list and its removal are not available on this server."
        />
      </section>
    );
  }

  const list = state.kind === "ok" ? state.list : null;
  const removal = list?.removal;
  const offReason = list ? removalOffReason(removal) : null;
  const enabled = list !== null && offReason === null;
  const maxBatch = removal?.max_batch;
  const overCap = maxBatch !== undefined && selected.length > maxBatch;
  const rows = list?.documents ?? [];

  const toggle = (docId: string) =>
    setSelected((prev) =>
      prev.includes(docId) ? prev.filter((d) => d !== docId) : [...prev, docId],
    );

  const columns: TableColumn<AdminDocument>[] = [
    ...(enabled
      ? [
          {
            key: "select",
            header: "",
            render: (d: AdminDocument) => (
              <input
                type="checkbox"
                aria-label={`select ${d.doc_id}`}
                checked={selected.includes(d.doc_id)}
                onChange={() => toggle(d.doc_id)}
              />
            ),
          },
        ]
      : []),
    {
      key: "title",
      header: "Document",
      render: (d) => (
        <span className={styles.docTitle}>
          <span dir="auto">
            <DocName name={docFileLabel(d)} title={d.display_title} />
          </span>
          <span className={styles.docId}>{d.doc_id}</span>
        </span>
      ),
    },
    { key: "source_type", header: "Type", render: (d) => d.source_type ?? "" },
    { key: "language", header: "Language", render: (d) => d.language ?? "" },
    {
      key: "passages",
      header: "Passages",
      align: "right",
      render: (d) => (typeof d.passages === "number" ? String(d.passages) : ""),
    },
    { key: "ingested_at", header: "Added", render: (d) => d.ingested_at ?? "" },
    {
      key: "state",
      header: "State",
      render: (d) => (
        <span className={styles.badges}>
          {d.waiting?.held === true && <Badge tone="warn">newer version, held</Badge>}
          {d.waiting && d.waiting.held !== true && (
            <Badge tone="neutral">newer version, waits for a direction</Badge>
          )}
          {d.status && d.status !== "active" && <Badge tone="neutral">{d.status}</Badge>}
        </span>
      ),
    },
  ];

  const onClosed = (result: RemovalBatchResult | null) => {
    setRemoving(null);
    // The list is read again whatever happened: a failed request may still have removed some documents.
    setReloads((r) => r + 1);
    if (result === null) return;
    // What left the store (or was already gone) leaves the selection; what was not removed stays, for a retry.
    const gone = new Set(
      result.documents
        .filter((d) => wasRemoved(d.outcome) || d.outcome === "not_found")
        .map((d) => d.doc_id),
    );
    setSelected((prev) => prev.filter((d) => !gone.has(d)));
    const removed = result.documents.filter((d) => wasRemoved(d.outcome)).length;
    setNotice(`${removed} of ${n(result.documents.length, "document", "documents")} removed.`);
  };

  return (
    <section className={styles.page}>
      <h2 className={styles.heading}>Documents</h2>
      <p className={styles.intro}>
        The shared knowledge base&apos;s documents. Removing a document removes its passages, facts,
        relations and files; pages that cite it are rebuilt or taken off; past answers and old page
        revisions keep their citations, shown as source removed. A removed document can be submitted
        again later as a new document.
      </p>

      {list && (
        <WaitingVersions
          removal={removal}
          refresh={reloads}
          labelOf={labelOf}
          onChanged={() => setReloads((r) => r + 1)}
        />
      )}

      {offReason && <StatusLine tone="info">{offReason}</StatusLine>}
      {notice && <StatusLine tone="ok">{notice}</StatusLine>}
      {state.kind === "error" && (
        <StatusLine tone="error">Could not list the documents: {state.message}</StatusLine>
      )}

      <form
        className={styles.toolbar}
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          setOffset(0);
          setQuery(typedQuery.trim());
        }}
      >
        <input
          type="search"
          className={styles.search}
          aria-label="Search documents"
          placeholder="Title or file name"
          value={typedQuery}
          onChange={(e) => setTypedQuery(e.target.value)}
        />
        <Button type="submit" size="sm">
          Search
        </Button>
      </form>

      {enabled && selected.length > 0 && (
        <div className={styles.batchbar}>
          <strong>{selected.length} selected</strong>
          {overCap && (
            <StatusLine tone="warn">
              At most {maxBatch} documents in one removal: clear some first.
            </StatusLine>
          )}
          <Button
            variant="danger"
            size="sm"
            disabled={overCap}
            onClick={() => setRemoving([...selected])}
          >
            Remove selected…
          </Button>
          <Button variant="ghost" size="sm" onClick={() => setSelected([])}>
            Clear
          </Button>
        </div>
      )}

      {state.kind === "loading" ? (
        <Spinner label="Loading documents" />
      ) : (
        list && (
          <>
            <Table
              caption="Documents"
              columns={columns}
              rows={rows}
              rowKey={(d) => d.doc_id}
              emptyMessage={query ? "No document matches." : "No documents."}
            />
            <div className={styles.paging}>
              <span>
                {rows.length === 0
                  ? `0 of ${list.total}`
                  : `${list.offset + 1}–${list.offset + rows.length} of ${list.total}`}
              </span>
              <Button
                size="sm"
                variant="ghost"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - pageSize))}
              >
                Previous
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={offset + rows.length >= list.total}
                onClick={() => setOffset(offset + pageSize)}
              >
                Next
              </Button>
            </div>
          </>
        )
      )}

      {removing && (
        <RemoveDialog docIds={removing} labelOf={labelOf} maxBatch={maxBatch} onClose={onClosed} />
      )}
    </section>
  );
}

function RemoveDialog({
  docIds,
  labelOf,
  maxBatch,
  onClose,
}: {
  docIds: string[];
  labelOf: (docId: string) => string;
  maxBatch?: number;
  onClose: (result: RemovalBatchResult | null) => void;
}) {
  const [preview, setPreview] = useState<RemovalPreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<RemovalBatchResult | null>(null);
  const [reads, setReads] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setPreviewError(null);
    previewRemoval(docIds)
      .then((p) => !cancelled && setPreview(p))
      .catch(
        (e: unknown) =>
          !cancelled &&
          setPreviewError(`Could not read what would be removed: ${describeError(e)}`),
      );
    return () => {
      cancelled = true;
    };
  }, [docIds, reads]);

  const confirm = preview !== null ? confirmOf(preview) : null;
  const total = confirm?.documents ?? 0;
  const ready = confirm !== null && total > 0 && typed.trim() === String(total);

  const submit = async () => {
    if (confirm === null || !ready) return;
    setBusy(true);
    setError(null);
    try {
      const out = await removeDocuments(docIds, confirm, { maxBatch });
      if (out.kind === "result") setResult(out.result);
      else {
        setError(out.text);
        if (out.refusal === "stale_confirmation") {
          // The counts moved: read the preview again; the admin confirms the NEW counts. The old preview leaves the
          // screen meanwhile, so the counts the server just refused cannot be confirmed again (REVIEW-DEL7 m-3).
          setTyped("");
          setPreview(null);
          setReads((r) => r + 1);
        }
      }
    } catch (e) {
      setError(`Could not remove: ${describeError(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const close = () => {
    if (busy) return;
    onClose(result);
  };

  let footer;
  if (result !== null) {
    footer = (
      <Button variant="primary" onClick={close}>
        Done
      </Button>
    );
  } else {
    footer = (
      <>
        <Button variant="ghost" onClick={close} disabled={busy}>
          Cancel
        </Button>
        {preview !== null && total > 0 && (
          <Button variant="danger" onClick={() => void submit()} disabled={busy || !ready}>
            {busy ? "Removing…" : `Remove ${n(total, "document", "documents")}`}
          </Button>
        )}
      </>
    );
  }

  return (
    <Modal open onClose={close} title="Remove documents" size="lg" footer={footer}>
      <div className={styles.form}>
        {result !== null ? (
          <RemovalResults result={result} labelOf={labelOf} />
        ) : (
          <>
            {preview === null && !previewError && <Spinner label="Reading what would be removed" />}
            {previewError && <StatusLine tone="error">{previewError}</StatusLine>}
            {preview !== null && (
              <>
                <ul className={styles.unitList} aria-label="What would be removed">
                  {preview.documents.map((d) => (
                    <li key={d.doc_id}>
                      <span dir="auto">{labelOf(d.doc_id)}</span>
                      {d.exists ? (
                        <span className={styles.unitMeta}>
                          {" "}
                          · {n(d.passages, "passage", "passages")} · {n(d.facts, "fact", "facts")} ·{" "}
                          {n(d.relations, "relation", "relations")} ·{" "}
                          {n(d.pages_touched, "page cites", "pages cite")} it ·{" "}
                          {n(d.entities_touched, "entity", "entities")} touched
                          {d.unit.length > 1 &&
                            ` · with ${n(d.unit.length - 1, "attachment", "attachments")}`}
                          {d.queued_jobs > 0 &&
                            ` · ${n(d.queued_jobs, "queued job goes", "queued jobs go")} with it`}
                        </span>
                      ) : (
                        <span className={styles.unitMeta}> · already gone</span>
                      )}
                      {d.running_jobs > 0 && (
                        <StatusLine tone="warn">
                          A job of this document is running: it will not be removed now. Try again
                          when the job has finished.
                        </StatusLine>
                      )}
                    </li>
                  ))}
                </ul>
                {total === 0 ? (
                  <StatusLine tone="info">
                    Nothing to remove: every selected document is already gone.
                  </StatusLine>
                ) : (
                  <>
                    <p className={styles.prompt} data-testid="removal-confirm-values">
                      This removes <strong>{n(total, "document", "documents")}</strong> (attachments
                      included) with{" "}
                      <strong>{n(preview.confirm_passages, "passage", "passages")}</strong>.
                    </p>
                    <p className={styles.fine}>
                      Their facts, relations and files go with them, and pages that cite them are
                      rebuilt or taken off. Past answers and old page revisions keep their
                      citations, shown as source removed. This cannot be undone; the same file can
                      be submitted again later as a new document.
                    </p>
                    <label className={styles.field}>
                      Type the number of documents ({total}) to confirm
                      <input
                        value={typed}
                        inputMode="numeric"
                        autoComplete="off"
                        onChange={(e) => setTyped(e.target.value)}
                      />
                    </label>
                  </>
                )}
              </>
            )}
            {error && <StatusLine tone="error">{error}</StatusLine>}
          </>
        )}
      </div>
    </Modal>
  );
}

function RemovalResults({
  result,
  labelOf,
}: {
  result: RemovalBatchResult;
  labelOf: (docId: string) => string;
}) {
  const removed = result.documents.filter((d) => wasRemoved(d.outcome)).length;
  const earlierSteps = Array.isArray(result.earlier_file_steps) ? result.earlier_file_steps : [];
  const earlier = earlierSteps.length;
  // REVIEW-DEL7-wire n-1: an earlier step run again may fail again (pending) or be refused: not "finished"
  const earlierLeft = earlierSteps.filter((f) => fileStepText(f.files) !== null).length;
  return (
    <>
      <p className={styles.prompt}>
        {removed} of {n(result.documents.length, "document", "documents")} removed.
      </p>
      {earlier > 0 && (
        <p className={styles.fine}>
          The server first ran the file clean-up of{" "}
          {n(earlier, "earlier removal", "earlier removals")} again
          {earlierLeft > 0
            ? `; ${earlierLeft} of them still wait for the operator or a later run.`
            : "."}
        </p>
      )}
      <table className={styles.results} aria-label="Removal results">
        <thead>
          <tr>
            <th>Document</th>
            <th>Result</th>
          </tr>
        </thead>
        <tbody>
          {result.documents.map((d) => (
            <tr key={d.doc_id}>
              <td>
                <span dir="auto">{labelOf(d.doc_id)}</span>
                {d.parent && <span className={styles.unitMeta}> (attachment)</span>}
              </td>
              <td>
                {outcomeText(d.outcome, d.reason)}
                {wasRemoved(d.outcome) && fileStepText(d.files) && (
                  <span className={styles.unitMeta}> · {fileStepText(d.files)}</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
