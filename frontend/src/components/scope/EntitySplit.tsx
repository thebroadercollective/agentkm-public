// PUS-P5-X4 (session 142 lane E-UI): the entity split in personal scope (R-141b-18; IMPLEMENTATION-PLAN section 9).
// Machine merge is automatic in a personal store, and the store's owner can split a wrong merge from his entity
// page: GET /entities/{id}/merges lists the merges into this entity that are still in force, and
// POST /entities/{id}/split replays one of them backwards (the existing split path, scoped to his store; the note
// is required). Both routes refuse the team corpus, so this panel exists in scope `mine` only.
import { useCallback, useEffect, useState } from "react";

import { ApiError, getEntity } from "../../api/client";
import { type EntityMerge, listEntityMerges, splitEntity } from "../../api/store";
import { Button, Modal, StatusLine } from "../ui";
import { useScope } from "./ScopeContext";
import styles from "./EntitySplit.module.css";

interface Row extends EntityMerge {
  name: string | null;
}

export function EntitySplit({ entityId, onSplit }: { entityId: string; onSplit?: () => void }) {
  const { scope } = useScope();
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [target, setTarget] = useState<Row | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const merges = await listEntityMerges(entityId);
      const named = await Promise.all(
        merges.map(async (m) => {
          try {
            return { ...m, name: (await getEntity(m.loser_id)).canonical_name };
          } catch {
            return { ...m, name: null };
          }
        }),
      );
      setRows(named);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [entityId]);

  useEffect(() => {
    if (scope !== "mine") return;
    void load();
  }, [scope, load]);

  if (scope !== "mine") return null;

  const submit = async () => {
    if (!target) return;
    const trimmed = note.trim();
    if (!trimmed) {
      setFormError("A note is required: why is this merge wrong?");
      return;
    }
    setBusy(true);
    setFormError(null);
    try {
      await splitEntity(entityId, target.audit_id, trimmed);
      setDone(
        `Split: ${target.name ?? target.loser_id} is a separate entity again. Its page and this one are regenerated.`,
      );
      setTarget(null);
      onSplit?.();
      void load();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setFormError(
          "That merge is no longer in force (it was already split). The list is refreshed.",
        );
        void load();
      } else if (e instanceof ApiError && e.status === 404) {
        setFormError("That merge was not found in your store.");
      } else {
        setFormError(`Could not split: ${e instanceof Error ? e.message : String(e)}`);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <section
      className={styles.panel}
      aria-labelledby="entity-split-heading"
      data-testid="entity-split"
    >
      <h2 id="entity-split-heading" className={styles.heading}>
        Merged into this entity
      </h2>
      <p className={styles.fine}>
        In your store, entities that look the same are merged automatically. If a merge is wrong,
        split it.
      </p>
      {done && <StatusLine tone="ok">{done}</StatusLine>}
      {error && <StatusLine tone="error">Could not load the merges: {error}</StatusLine>}
      {rows && rows.length === 0 && <p className={styles.fine}>Nothing was merged into it.</p>}
      {rows && rows.length > 0 && (
        <ul className={styles.list}>
          {rows.map((r) => (
            <li key={r.audit_id} className={styles.item}>
              <bdi dir="auto" className={styles.name}>
                {r.name ?? r.loser_id}
              </bdi>
              <span className={styles.when}>merged {r.merged_at.slice(0, 10)}</span>
              <Button
                size="sm"
                variant="secondary"
                onClick={() => {
                  setTarget(r);
                  setNote("");
                  setFormError(null);
                }}
              >
                Split
              </Button>
            </li>
          ))}
        </ul>
      )}
      <Modal
        open={target !== null}
        onClose={() => !busy && setTarget(null)}
        title="Split this merge?"
        footer={
          <>
            <Button variant="ghost" onClick={() => setTarget(null)} disabled={busy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void submit()} disabled={busy}>
              {busy ? "Splitting…" : "Split"}
            </Button>
          </>
        }
      >
        {target && (
          <div className={styles.form}>
            <p>
              <bdi dir="auto">{target.name ?? target.loser_id}</bdi> becomes a separate entity
              again, with the claims it brought. This is recorded in your store's own audit log.
            </p>
            <label className={styles.field}>
              Note
              <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} />
            </label>
            {formError && <StatusLine tone="error">{formError}</StatusLine>}
          </div>
        )}
      </Modal>
    </section>
  );
}
