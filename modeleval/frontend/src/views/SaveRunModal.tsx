import { useEffect, useId, useState } from "react";

import { api, ApiError } from "../api/client";
import type { RunSummary } from "../api/types";
import { Button, Modal, StatusLine } from "../components/ui";
import { clampWords, countWords, DESCRIPTION_WORD_LIMIT } from "../lib/words";

export interface SaveRunModalProps {
  run: RunSummary | null;
  onClose: () => void;
  onSaved: () => void;
}

/** Save a run (DESIGN §8.2 step 5): a name and a description of at most 100 words. */
export function SaveRunModal({ run, onClose, onSaved }: SaveRunModalProps) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [hitLimit, setHitLimit] = useState(false);
  const nameId = useId();
  const descId = useId();
  const counterId = useId();

  useEffect(() => {
    if (run) {
      setName(run.name ?? `${run.model_name} ${run.quantization}`);
      setDescription(run.description ?? "");
      setError(null);
      setHitLimit(false);
    }
  }, [run]);

  const words = countWords(description);
  const atLimit = words >= DESCRIPTION_WORD_LIMIT;

  const onDescription = (next: string) => {
    const clamped = clampWords(next);
    setHitLimit(clamped !== next);
    setDescription(clamped);
  };

  const submit = async () => {
    if (!run) return;
    if (!name.trim()) {
      setError("Give the run a name.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.save(run.id, name.trim(), description.trim());
      onSaved();
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={run !== null}
      onClose={onClose}
      title={run?.saved ? "Edit saved run" : "Save run"}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" onClick={() => void submit()} disabled={busy || !name.trim()}>
            {busy ? "Saving" : "Save run"}
          </Button>
        </>
      }
    >
      <form
        className="form"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <p className="muted">
          Saved runs stay in the Saved list for comparison. kmeval records the model, quantisation, date, packs, AgentKM
          version, judge and preflight automatically.
        </p>
        <div className="field">
          <label htmlFor={nameId}>Name</label>
          <input id={nameId} value={name} onChange={(e) => setName(e.target.value)} required maxLength={120} />
        </div>
        <div className="field">
          <div className="field-label-row">
            <label htmlFor={descId}>Description</label>
            <span id={counterId} className={`word-counter${atLimit ? " at-limit" : ""}`} aria-live="polite" data-testid="word-counter">
              {words} / {DESCRIPTION_WORD_LIMIT} words
            </span>
          </div>
          <textarea
            id={descId}
            rows={5}
            value={description}
            aria-describedby={counterId}
            onChange={(e) => onDescription(e.target.value)}
            placeholder="What was different about this run, and what should a reader look at?"
          />
          {hitLimit && <p className="field-hint warn-text">The description stops at 100 words. Shorten it to add more.</p>}
        </div>
        {error && <StatusLine tone="error">{error}</StatusLine>}
      </form>
    </Modal>
  );
}
