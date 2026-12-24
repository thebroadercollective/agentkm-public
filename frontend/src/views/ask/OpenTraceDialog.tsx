// OI-783: "Open by trace ID" — any trace id (or a pasted /ask/<id> or /inspector/<id> link) opens the
// stored answer at /ask/<id>.
import { type FormEvent, useId, useState } from "react";

import { Button, Modal } from "../../components/ui";
import dialog from "./Dialogs.module.css";

const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

/** The trace id inside free input (a bare id or a link containing one), lower-cased; null when none. */
export function parseTraceInput(input: string): string | null {
  const m = UUID.exec(input.trim());
  return m ? m[0].toLowerCase() : null;
}

export function OpenTraceDialog({
  open,
  onClose,
  onOpen,
}: {
  open: boolean;
  onClose: () => void;
  onOpen: (traceId: string) => void;
}) {
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const id = useId();

  const submit = (e?: FormEvent) => {
    e?.preventDefault();
    const t = parseTraceInput(value);
    if (!t) {
      setError("That is not a trace ID. It looks like 0b9d2c7e-5a41-4c3e-9f1a-2d6e8b7c4a10.");
      return;
    }
    setValue("");
    setError(null);
    onOpen(t);
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Open by trace ID"
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" onClick={() => submit()}>
            Open
          </Button>
        </>
      }
    >
      <form className={dialog.form} onSubmit={submit}>
        <label htmlFor={id} className={dialog.label}>
          Trace ID or link
        </label>
        <input
          id={id}
          className={`${dialog.input} mono`}
          value={value}
          autoFocus
          spellCheck={false}
          onChange={(e) => setValue(e.target.value)}
        />
        <p className={dialog.hint}>
          Opens the question and its answer exactly as they were delivered.
        </p>
        {error && (
          <p className={dialog.error} role="alert">
            {error}
          </p>
        )}
      </form>
    </Modal>
  );
}
