// The versions that wait for an admin's direction (W11-DEL DEL-7; rulings R-147-70 and R-147-74: nothing is replaced by
// machine, a newer version is HELD and the admin is told; one choice per version on the admin's screen: REPLACE, the
// default, KEEP BESIDE or DISCARD; km.removal.versions.direct_version). One confirmation per direction, showing what
// goes (REPLACE: the stored version; DISCARD: the newer one; KEEP BESIDE: nothing), sent with the stored version the
// admin SAW (`seen_old`) and the two counts of what goes. The waiting versions are DEL-6's list read with held=true,
// each row's `waiting` (D-1); the stored version is named by its label when the document list has shown it, else by
// its id (the list carries no second title).
//
// A direction the server would refuse is disabled with its reason: while [removal].enabled is off, or a table's
// removal rule is not installed yet, NO direction is offered (DEL-6's route refuses every direction then, keep beside
// included: REVIEW-DEL5 m-2; the list stays readable); KEEP BESIDE needs a stored version; DISCARD needs a HELD
// version (an already-processed one is an ordinary removal, from the document list). The section shows only when
// something waits and the server has the route.
import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import {
  confirmOf,
  confirmReadable,
  directVersion,
  fileStepText,
  listWaitingVersions,
  previewRemoval,
  removalOffReason,
  wasRemoved,
} from "../../api/removal";
import type {
  RemovalPreview,
  RemovalSettings,
  VersionDirection,
  WaitingVersion,
} from "../../api/types";
import { docFileLabel, docNameText } from "../../components/DocName";
import { Badge, Button, Modal, Spinner, StatusLine } from "../../components/ui";
import styles from "./Documents.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function n(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

const LABEL: Record<VersionDirection, string> = {
  replace: "Replace the stored version",
  keep_beside: "Keep beside (keep both)",
  discard: "Discard the newer version",
};

/** Why a direction is not offered for this version, in plain words; null when it is. */
export function directionBlocked(
  v: WaitingVersion,
  d: VersionDirection,
  removal: RemovalSettings | undefined,
): string | null {
  // The direction route is off while [removal].enabled is off, keep beside included (REVIEW-DEL5 m-2; DEL-6), and
  // every direction that removes refuses while a table's rule is not installed (pending_rules).
  if (removal?.enabled !== true)
    return "Removal is switched off on this server: a waiting version is directed once it is on.";
  if (removalOffReason(removal) !== null)
    return "Removal cannot run on this server yet: a waiting version is directed once it can.";
  if (d === "replace") return null;
  if (d === "keep_beside") {
    if (v.old === null) return "The stored version is gone: there is nothing to keep it beside.";
    return null;
  }
  if (!v.held)
    return "This version is already processed: remove it from the document list instead.";
  return null;
}

function versionLabel(v: WaitingVersion): string {
  return docNameText(docFileLabel(v), v.display_title);
}

export interface WaitingVersionsProps {
  /** The removal's state as the document list reported it (undefined: the server did not say: off). */
  removal: RemovalSettings | undefined;
  /** The label of a document the list has shown (the stored version's name); its id otherwise. */
  labelOf?: (docId: string) => string;
  /** Called after a direction is carried out (the document list is read again). */
  onChanged: () => void;
  /** Changes whenever the document list is read again (a removal may have moved a stored version): read again too. */
  refresh?: number;
}

export function WaitingVersions({
  removal,
  labelOf = (docId) => docId,
  onChanged,
  refresh = 0,
}: WaitingVersionsProps) {
  const [versions, setVersions] = useState<WaitingVersion[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [choice, setChoice] = useState<Record<string, VersionDirection>>({});
  const [directing, setDirecting] = useState<{ v: WaitingVersion; d: VersionDirection } | null>(
    null,
  );
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const got = await listWaitingVersions();
      setVersions(got.versions);
      setTotal(got.total);
      setError(null);
    } catch (e) {
      // No route on this server (or not an admin): no section. The document list says why for a 403.
      if (e instanceof ApiError && [403, 404, 405].includes(e.status)) setVersions([]);
      else setError(`Could not read the waiting versions: ${describeError(e)}`);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, refresh]);

  if (error) return <StatusLine tone="error">{error}</StatusLine>;
  if (versions === null || versions.length === 0) {
    return notice ? <StatusLine tone="ok">{notice}</StatusLine> : null;
  }

  const chosen = (v: WaitingVersion): VersionDirection | null => {
    const c = choice[v.doc_id];
    if (c && directionBlocked(v, c, removal) === null) return c;
    const order: VersionDirection[] = ["replace", "keep_beside", "discard"];
    return order.find((d) => directionBlocked(v, d, removal) === null) ?? null;
  };

  return (
    <section className={styles.page} aria-labelledby="waiting-versions-heading">
      <h3 id="waiting-versions-heading" className={styles.subheading}>
        Waiting versions ({Math.max(total, versions.length)})
      </h3>
      <p className={styles.intro}>
        A newer version of a stored document waits for your direction. Replace (the usual choice)
        removes the stored version and lets the newer one in; keep beside keeps both; discard
        removes the newer one.
      </p>
      {notice && <StatusLine tone="ok">{notice}</StatusLine>}
      {total > versions.length && (
        <StatusLine tone="info">
          The first {versions.length} of {total} are listed: direct these, and the rest follow.
        </StatusLine>
      )}
      <ul className={styles.unitList} aria-label="Waiting versions">
        {versions.map((v) => {
          const current = chosen(v);
          return (
            <li key={v.doc_id}>
              <span className={styles.docTitle}>
                <span>
                  <strong dir="auto">{versionLabel(v)}</strong>{" "}
                  {v.old !== null ? (
                    <>
                      — newer version of <span dir="auto">{labelOf(v.old)}</span>
                    </>
                  ) : (
                    <>— its stored version is gone</>
                  )}
                </span>
                <span className={styles.badges}>
                  <span className={styles.unitMeta}>arrived {v.arrived}</span>
                  {v.held ? (
                    <Badge tone="warn">held</Badge>
                  ) : (
                    <Badge tone="neutral">already processed</Badge>
                  )}
                  {v.overtaken && <Badge tone="warn">stored version is later</Badge>}
                </span>
              </span>
              <fieldset className={styles.choices} aria-label={`Direction for ${versionLabel(v)}`}>
                {(["replace", "keep_beside", "discard"] as const).map((d) => {
                  const why = directionBlocked(v, d, removal);
                  return (
                    <label key={d} className={styles.choice}>
                      <input
                        type="radio"
                        name={`direction-${v.doc_id}`}
                        value={d}
                        checked={current === d}
                        disabled={why !== null}
                        onChange={() => setChoice((prev) => ({ ...prev, [v.doc_id]: d }))}
                      />
                      <span>{LABEL[d]}</span>
                      {why && <span className={styles.choiceWhy}>{why}</span>}
                    </label>
                  );
                })}
              </fieldset>
              <Button
                size="sm"
                variant="secondary"
                disabled={current === null}
                onClick={() => current && setDirecting({ v, d: current })}
              >
                Direct…
              </Button>
            </li>
          );
        })}
      </ul>
      {directing && (
        <DirectDialog
          version={directing.v}
          direction={directing.d}
          oldLabel={directing.v.old !== null ? labelOf(directing.v.old) : null}
          onStale={() => void load()}
          onClose={(done) => {
            setDirecting(null);
            if (done) {
              setNotice(done);
              onChanged();
            }
            void load();
          }}
        />
      )}
    </section>
  );
}

const DONE: Record<VersionDirection, (hadOld: boolean) => string> = {
  replace: (hadOld) =>
    hadOld
      ? "Replaced: the stored version was removed and the newer version enters processing."
      : "Let in: the newer version enters processing.",
  keep_beside: () => "Kept both: the newer version enters processing beside the stored one.",
  discard: () => "Discarded: the newer version was removed; the stored version stays.",
};

function DirectDialog({
  version: v,
  direction: d,
  oldLabel,
  onStale,
  onClose,
}: {
  version: WaitingVersion;
  direction: VersionDirection;
  /** the stored version's label (its id when the list has not shown it) */
  oldLabel: string | null;
  /** the server said the version moved on: the list is read again behind the dialog */
  onStale: () => void;
  onClose: (done: string | null) => void;
}) {
  // What goes: REPLACE the stored version (when there is one), DISCARD the newer one, KEEP BESIDE nothing.
  const goes = d === "replace" ? v.old : d === "discard" ? v.doc_id : null;
  const [preview, setPreview] = useState<RemovalPreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // A direction the server answered NOT_WAITING or STALE: it must be read again before it is tried again.
  const [settled, setSettled] = useState(false);
  // Counts the removal refused as stale: the preview is read again and the admin confirms the NEW counts.
  const [reads, setReads] = useState(0);

  useEffect(() => {
    if (goes === null) return;
    let cancelled = false;
    setPreviewError(null);
    previewRemoval([goes])
      .then((p) => !cancelled && setPreview(p))
      .catch(
        (e: unknown) =>
          !cancelled &&
          setPreviewError(`Could not read what would be removed: ${describeError(e)}`),
      );
    return () => {
      cancelled = true;
    };
  }, [goes, reads]);

  // What goes is confirmed by its two counts; a preview without them offers nothing (REVIEW-DEL7 m-4).
  const ready =
    !settled && (goes === null || (preview !== null && confirmReadable(confirmOf(preview))));

  const submit = async () => {
    if (!ready) return;
    setBusy(true);
    setError(null);
    try {
      const out = await directVersion(v.doc_id, {
        direction: d,
        seen_old: v.old,
        confirm: goes !== null && preview !== null ? confirmOf(preview) : undefined,
      });
      if (out.kind === "result") {
        // REVIEW-DEL7-wire m-3: the removed document's file step, worded by its state as the document list words it
        // (REVIEW-DEL7 m-8): "removed" is said of its rows; its files may still wait.
        const files = (out.result.removal?.documents ?? [])
          .filter((x) => wasRemoved(x.outcome))
          .map((x) => fileStepText(x.files))
          .find((t) => t !== null);
        onClose(files ? `${DONE[d](v.old !== null)} Its files: ${files}` : DONE[d](v.old !== null));
        return;
      }
      setError(out.text);
      if (out.outcome === "stale" || out.outcome === "not_waiting") {
        setSettled(true);
        onStale();
      } else if (out.refusal === "stale_confirmation" || out.outcome === "removal_refused") {
        // REVIEW-DEL7 m-3: the old counts leave the screen while the preview is read again. OI-1260: also when the
        // removal ran and refused the document (changed_since_confirmed, busy, ...), as the review screen does.
        setPreview(null);
        setReads((r) => r + 1);
      }
    } catch (e) {
      setError(`Could not direct the version: ${describeError(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const confirmLabel =
    d === "keep_beside"
      ? "Keep both"
      : d === "discard"
        ? "Discard the newer version"
        : v.old === null
          ? "Let the newer version in"
          : "Replace the stored version";

  const counts =
    preview === null
      ? null
      : `${n(preview.confirm_documents, "document", "documents")} with ` +
        `${n(preview.confirm_passages, "passage", "passages")}`;

  return (
    <Modal
      open
      onClose={() => !busy && onClose(null)}
      title="Direct the newer version"
      footer={
        <>
          <Button variant="ghost" disabled={busy} onClick={() => onClose(null)}>
            Cancel
          </Button>
          <Button
            variant={goes === null ? "primary" : "danger"}
            disabled={busy || !ready}
            onClick={() => void submit()}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      <div className={styles.form}>
        <p className={styles.prompt}>
          <strong dir="auto">{versionLabel(v)}</strong>
          {v.old !== null && (
            <>
              {" "}
              — newer version of <span dir="auto">{oldLabel ?? v.old}</span>
            </>
          )}
        </p>
        {d === "replace" && v.old !== null && (
          <>
            {v.overtaken && (
              <StatusLine tone="warn">
                The stored version arrived later than this one: replacing it goes back to an earlier
                version.
              </StatusLine>
            )}
            <p className={styles.fine}>
              Replace removes the stored version from the knowledge base
              {counts ? `: ${counts}` : ""}
              {preview?.documents[0]
                ? `, ${n(preview.documents[0].facts, "fact", "facts")}; ${n(
                    preview.documents[0].pages_touched,
                    "page cites",
                    "pages cite",
                  )} it`
                : ""}
              . The newer version then enters processing. Past answers keep their citations, shown
              as source removed. This cannot be undone.
            </p>
          </>
        )}
        {d === "replace" && v.old === null && (
          <p className={styles.fine}>
            The stored version is gone, so nothing is removed: the newer version enters processing.
          </p>
        )}
        {d === "keep_beside" && (
          <p className={styles.fine}>
            Keep both: the newer version enters processing beside the stored one, and nothing is
            removed. The earlier of the two is marked as kept beside the later one.
          </p>
        )}
        {d === "discard" && (
          <p className={styles.fine}>
            Discard removes the newer version{counts ? ` (${counts})` : ""}; the stored version
            stays. This cannot be undone; the same file can be submitted again later.
          </p>
        )}
        {goes !== null && preview === null && !previewError && (
          <Spinner label="Reading what would be removed" />
        )}
        {previewError && <StatusLine tone="error">{previewError}</StatusLine>}
        {error && <StatusLine tone="error">{error}</StatusLine>}
      </div>
    </Modal>
  );
}
