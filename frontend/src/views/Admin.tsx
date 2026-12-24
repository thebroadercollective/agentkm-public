// Admin view: Wave 6a Task A1b restructures this into a tab shell (Quarantine,
// Jobs, Ingest Trends, Eval, Thresholds, Reports, Users), each lazy-loaded on
// selection. Quarantine + Jobs content (Wave 5) is preserved verbatim, moved
// into views/admin/Quarantine.tsx + views/admin/Jobs.tsx; the five Phase-B
// tabs point at tiny placeholder stubs under views/admin/ that their owning
// tasks (B1/B7/B8/B9) replace. Each tab self-gates its own 403 (constraint 11)
// rather than the whole shell going dark on one panel's role failure.
import { Suspense, lazy, useState } from "react";

import { PageHeader } from "../components/ui/PageHeader";
import styles from "./Admin.module.css";

const QuarantineTab = lazy(() =>
  import("./admin/Quarantine").then((m) => ({ default: m.Quarantine })),
);
const JobsTab = lazy(() => import("./admin/Jobs").then((m) => ({ default: m.Jobs })));
// W11-DEL DEL-7: the shared store's documents, their removal and the versions that wait for a direction.
const DocumentsTab = lazy(() =>
  import("./admin/Documents").then((m) => ({ default: m.Documents })),
);
const IngestTrendsTab = lazy(() =>
  import("./admin/IngestTrends").then((m) => ({ default: m.IngestTrends })),
);
const EvalTab = lazy(() => import("./admin/Eval").then((m) => ({ default: m.Eval })));
const ThresholdsTab = lazy(() =>
  import("./admin/Thresholds").then((m) => ({ default: m.Thresholds })),
);
const ReportsTab = lazy(() => import("./admin/Reports").then((m) => ({ default: m.Reports })));
const UsersTab = lazy(() => import("./admin/Users").then((m) => ({ default: m.Users })));
// OI-29 session B: the silent-degradation catalog, rendered from the SAME registry
// `km status` and `km degradations` render.
const DegradationsTab = lazy(() =>
  import("./admin/Degradations").then((m) => ({ default: m.Degradations })),
);
// E7: the self-health snapshot (OI-238) and the human-vs-human disagreement
// queue (OI-241). Both are admin-only, read-mostly surfaces and both self-gate
// their own 403 like every other tab.
const HealthTab = lazy(() => import("./admin/Health").then((m) => ({ default: m.Health })));
const DisagreementsTab = lazy(() =>
  import("./admin/Disagreements").then((m) => ({ default: m.Disagreements })),
);

// OI-778: post-check outcomes (GET /admin/answer-stats) — the admin home of the removed
// "replaced / flagged" user notices.
const AnswerQualityTab = lazy(() =>
  import("./admin/AnswerQuality").then((m) => ({ default: m.AnswerQuality })),
);

// OI-1346: which model each endpoint serves and how, as the administrator states it.
const EndpointsTab = lazy(() =>
  import("./admin/Endpoints").then((m) => ({ default: m.Endpoints })),
);

const TABS = [
  { key: "quarantine", label: "Quarantine" },
  { key: "documents", label: "Documents" },
  { key: "jobs", label: "Jobs" },
  { key: "ingest-trends", label: "Ingest trends" },
  { key: "eval", label: "Eval" },
  { key: "thresholds", label: "Thresholds" },
  { key: "endpoints", label: "Models" },
  { key: "reports", label: "Reports" },
  { key: "users", label: "Users" },
  { key: "answers", label: "Answer quality" },
  { key: "degradations", label: "System health" },
  { key: "health", label: "Health" },
  { key: "disagreements", label: "Disagreements" },
] as const;

type TabKey = (typeof TABS)[number]["key"];

export interface AdminProps {
  /** Jobs poll interval; overridable for tests (passed through to the Jobs tab). */
  pollMs?: number;
  /** Initial active tab; overridable for tests/deep-linking. */
  initialTab?: TabKey;
}

export function Admin({ pollMs = 5000, initialTab = "quarantine" }: AdminProps) {
  const [tab, setTab] = useState<TabKey>(initialTab);

  return (
    <div className={styles.page}>
      <PageHeader title="Admin" description="Ingest, quality and system operations." />
      <div className={styles.layout}>
        <div className={styles.tabs} role="tablist" aria-label="Admin sections">
          {TABS.map((t) => (
            <button
              key={t.key}
              type="button"
              role="tab"
              aria-selected={tab === t.key}
              className={tab === t.key ? styles.tabActive : styles.tab}
              onClick={() => setTab(t.key)}
            >
              {t.label}
            </button>
          ))}
        </div>
        <div className={styles.panel} role="tabpanel">
          <Suspense fallback={<p className={styles.loading}>Loading…</p>}>
            {tab === "quarantine" && <QuarantineTab />}
            {tab === "documents" && <DocumentsTab />}
            {tab === "jobs" && <JobsTab pollMs={pollMs} />}
            {tab === "ingest-trends" && <IngestTrendsTab />}
            {tab === "eval" && <EvalTab />}
            {tab === "thresholds" && <ThresholdsTab />}
            {tab === "endpoints" && <EndpointsTab />}
            {tab === "reports" && <ReportsTab />}
            {tab === "users" && <UsersTab />}
            {tab === "answers" && <AnswerQualityTab />}
            {tab === "degradations" && <DegradationsTab />}
            {tab === "health" && <HealthTab />}
            {tab === "disagreements" && <DisagreementsTab />}
          </Suspense>
        </div>
      </div>
    </div>
  );
}
