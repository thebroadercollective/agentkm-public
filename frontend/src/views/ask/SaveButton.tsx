// OI-784: save an answer under a friendly name (POST /saved). The rail's Saved list refreshes afterwards.
import { type FormEvent, useEffect, useId, useState } from "react";

import { ApiError } from "../../api/client";
import { listSaved, saveAnswer } from "../../api/endpoints";
import { notifyThreadsChanged } from "../../components/shell/useThreads";
import { Button, Icon, Modal } from "../../components/ui";
import styles from "./AnswerTurn.module.css";
import dialog from "./Dialogs.module.css";

export function defaultSaveName(query: string): string {
  const q = query.replace(/\s+/g, " ").trim();
  const cps = Array.from(q);
  return cps.length <= 80 ? q : `${cps.slice(0, 79).join("").trimEnd()}…`;
}

export function SaveButton({ traceId, query }: { traceId: string; query: string }) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [savedAs, setSavedAs] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const inputId = useId();

  // Is this answer already saved? (quiet: any failure just leaves the button as "Save")
  useEffect(() => {
    setSavedAs(null);
    let cancelled = false;
    listSaved()
      .then((rows) => {
        if (cancelled || !Array.isArray(rows)) return;
        const hit = rows.find((r) => r.trace_id === traceId);
        if (hit) setSavedAs(hit.name);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [traceId]);

  const openDialog = () => {
    setName(savedAs ?? defaultSaveName(query));
    setError(null);
    setOpen(true);
  };

  const submit = async (e?: FormEvent) => {
    e?.preventDefault();
    const n = name.trim();
    if (!n) {
      setError("Give the answer a name.");
      return;
    }
    setBusy(true);
    try {
      const row = await saveAnswer(traceId, n);
      setSavedAs(row.name);
      setOpen(false);
      notifyThreadsChanged();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setError("This answer is already saved. Rename it from the Saved list.");
      } else {
        setError(err instanceof Error ? err.message : "Saving failed.");
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <button
        type="button"
        className={styles.action}
        onClick={openDialog}
        title={savedAs ? `Saved as “${savedAs}”` : undefined}
      >
        <Icon name={savedAs ? "check" : "saved"} size={15} />
        {savedAs ? "Saved" : "Save"}
      </button>
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={savedAs ? "Saved answer" : "Save this answer"}
        footer={
          <>
            <Button variant="ghost" onClick={() => setOpen(false)}>
              {savedAs ? "Close" : "Cancel"}
            </Button>
            {!savedAs && (
              <Button variant="primary" onClick={() => void submit()} disabled={busy}>
                Save
              </Button>
            )}
          </>
        }
      >
        {savedAs ? (
          <p className={dialog.text}>
            Saved as <strong>{savedAs}</strong>. It is listed under Saved in the sidebar.
          </p>
        ) : (
          <form className={dialog.form} onSubmit={submit}>
            <label htmlFor={inputId} className={dialog.label}>
              Name
            </label>
            <input
              id={inputId}
              className={dialog.input}
              value={name}
              maxLength={200}
              autoFocus
              onChange={(e) => setName(e.target.value)}
            />
            <p className={dialog.hint}>
              Saved answers keep the question, the answer and its sources.
            </p>
            {error && (
              <p className={dialog.error} role="alert">
                {error}
              </p>
            )}
          </form>
        )}
      </Modal>
    </>
  );
}
