// Quarantine tab (moved verbatim out of Admin.tsx — Wave 6a Task A1b restructures
// Admin into a tab shell; Wave-5 behavior is unchanged: fetch on mount, re-run
// with confirm, self-gated 403).
import { useCallback, useEffect, useState } from "react";

import { ApiError, api } from "../../api/client";
import { QuarantineTable } from "../../components/QuarantineTable";
import type { QuarantineDoc } from "../../api/types";
import styles from "../Admin.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export function Quarantine() {
  const [quarantine, setQuarantine] = useState<QuarantineDoc[] | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [quarantineError, setQuarantineError] = useState<string | null>(null);
  const [rerunNote, setRerunNote] = useState<string | null>(null);

  const loadQuarantine = useCallback(async () => {
    try {
      setQuarantine(await api<QuarantineDoc[]>("/admin/quarantine"));
      setQuarantineError(null);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setQuarantineError(`Quarantine fetch failed: ${describeError(e)}`);
    }
  }, []);

  useEffect(() => {
    void loadQuarantine();
  }, [loadQuarantine]);

  async function rerun(docId: string) {
    setRerunNote(null);
    try {
      await api(`/admin/quarantine/${encodeURIComponent(docId)}/rerun`, { method: "POST" });
      setRerunNote("Identify re-run enqueued.");
      void loadQuarantine();
    } catch (e) {
      setRerunNote(`Re-run failed: ${describeError(e)}`);
    }
  }

  if (forbidden) {
    return <p className={styles.error}>Admin role required.</p>;
  }

  return (
    <section>
      <h2>Quarantine</h2>
      {quarantineError && <p className={styles.error}>{quarantineError}</p>}
      {rerunNote && <p className={styles.notice}>{rerunNote}</p>}
      {quarantine === null ? (
        <p className={styles.loading}>Loading…</p>
      ) : (
        <QuarantineTable docs={quarantine} onRerun={(id) => void rerun(id)} />
      )}
    </section>
  );
}
