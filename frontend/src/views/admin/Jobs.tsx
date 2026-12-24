// Jobs tab (moved verbatim out of Admin.tsx — Wave 6a Task A1b restructures
// Admin into a tab shell; Wave-5 behavior is unchanged: polls every pollMs,
// recovers from transient failures, self-gated 403).
import { useEffect, useState } from "react";

import { ApiError, api } from "../../api/client";
import { JobsTable } from "../../components/JobsTable";
import type { AdminJobs } from "../../api/types";
import styles from "../Admin.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export interface JobsProps {
  /** Jobs poll interval; overridable for tests. */
  pollMs?: number;
}

export function Jobs({ pollMs = 5000 }: JobsProps) {
  const [jobs, setJobs] = useState<AdminJobs | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [jobsError, setJobsError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function loadJobs() {
      try {
        const j = await api<AdminJobs>("/admin/jobs");
        if (!cancelled) {
          setJobs(j);
          setJobsError(null);
        }
      } catch (e) {
        if (!cancelled) {
          if (e instanceof ApiError && e.status === 403) setForbidden(true);
          else setJobsError(`Jobs fetch failed: ${describeError(e)}`);
        }
      }
    }
    void loadJobs();
    const t = setInterval(() => void loadJobs(), pollMs);
    return () => {
      cancelled = true;
      clearInterval(t);
    };
  }, [pollMs]);

  if (forbidden) {
    return <p className={styles.error}>Admin role required.</p>;
  }

  return (
    <section>
      <h2>Jobs</h2>
      {jobsError && <p className={styles.error}>{jobsError}</p>}
      {jobs === null ? <p className={styles.loading}>Loading…</p> : <JobsTable jobs={jobs} />}
    </section>
  );
}
