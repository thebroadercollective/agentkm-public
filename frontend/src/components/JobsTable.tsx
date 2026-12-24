// Jobs monitor: per-stage x status count grid, oldest queued age, and the
// recent-failures list. Payload shape matches km.api.admin.jobs_monitor
// (Task 8): {jobs: {stage: {status: n}}, oldest_queued: {stage: {...}}, failures, held}.
import type { AdminJobs } from "../api/types";
import styles from "./JobsTable.module.css";

export interface JobsTableProps {
  jobs: AdminJobs;
}

const STATUS_ORDER = ["queued", "running", "done", "failed"];

export function JobsTable({ jobs }: JobsTableProps) {
  const stages = Object.keys(jobs.jobs).sort();
  const statuses = Array.from(
    new Set([...STATUS_ORDER, ...stages.flatMap((s) => Object.keys(jobs.jobs[s]))]),
  );

  return (
    <div className={styles.wrap}>
      <table className={styles.table} aria-label="Jobs by stage and status">
        <thead>
          <tr>
            <th>Stage</th>
            {statuses.map((st) => (
              <th key={st}>{st}</th>
            ))}
            <th>Oldest queued</th>
          </tr>
        </thead>
        <tbody>
          {stages.map((stage) => (
            <tr key={stage}>
              <td>{stage}</td>
              {statuses.map((st) => (
                <td key={st} className={styles.num}>
                  {jobs.jobs[stage][st] ?? 0}
                </td>
              ))}
              <td className={styles.num}>
                {jobs.oldest_queued[stage]
                  ? `${Math.round(jobs.oldest_queued[stage].age_seconds)} s`
                  : "—"}
                {/* Plan OUTAGE Row 2 (H): its OWN element, so the cell's own text stays the age. */}
                {jobs.held.jobs_by_stage[stage] ? (
                  <span className={styles.held}> held {jobs.held.jobs_by_stage[stage]}</span>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <h4>Recent failures</h4>
      {jobs.failures.length === 0 ? (
        <p className={styles.empty}>None.</p>
      ) : (
        <table className={styles.table} aria-label="Recent failures">
          <thead>
            <tr>
              <th>Stage</th>
              <th>Doc</th>
              <th>Error</th>
              <th>Attempts</th>
              <th>Updated</th>
            </tr>
          </thead>
          <tbody>
            {jobs.failures.map((f) => (
              <tr key={f.job_id}>
                <td>{f.stage}</td>
                <td>
                  <code>{f.doc_id ?? "—"}</code>
                </td>
                <td className={styles.error}>{f.error}</td>
                <td className={styles.num}>
                  {f.attempts}
                  {/* Plan OUTAGE Row 2: free outage / timeout claims, their own element. */}
                  {f.outage_requeues > 0 ? (
                    <span className={styles.free}> ({f.outage_requeues} free)</span>
                  ) : null}
                </td>
                <td>{f.updated_at ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
