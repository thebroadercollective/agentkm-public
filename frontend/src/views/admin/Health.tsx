// Health admin tab — E7 / OI-238 (automatic self-health + administrator notify/undo).
//
// WHAT THIS PANEL IS AND IS NOT. It renders the newest PERSISTED health snapshot
// (`GET /api/health`). It does not run checks — the GET is read-only by contract
// (design §5 delta 3); snapshots are written by `km health` and its
// installed-disabled timer. And it never ACTS: under D-IMPL-200 r5 a detector
// notifies the administrator and gives them what they need to undo damage — so
// every lever is a documented command (CopyCommand), never a button that does
// the thing. Adding an "apply" button here is the ruling violation, not a UX
// improvement.
//
// THE TWO-QUESTIONS RENDERING (design §2 last bullet, ruling 3). The adjudication
// plane carries two instruments that look like they contradict each other and do
// not: a one-strike DETECTOR alert answers "did the expensive error happen at
// all?", and rule 1c's PASS answers "is the rate inside the bound?". A single
// false merge can make the first FAIL while the second still legitimately PASSes.
// Rendering them in one list invites reading one as overriding the other, so they
// are rendered as two separately-labeled questions in one paired panel — both
// answers visible, neither annotated as beating the other.
import { useCallback, useEffect, useMemo, useState } from "react";

import { ApiError, getHealth } from "../../api/client";
import { CopyCommand } from "../../components/CopyCommand";
import { Badge, Card, EmptyState, Spinner, StatusLine, Table } from "../../components/ui";
import type { BadgeTone, TableColumn } from "../../components/ui";
import type {
  HealthAlert,
  HealthCheck,
  HealthSnapshotResponse,
  HealthStatus,
} from "../../api/types";
import styles from "./Health.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** UNKNOWN is neutral, never "ok" — an unmeasured check is not a passing check. */
const STATUS_TONE: Record<HealthStatus, BadgeTone> = {
  OK: "ok",
  WARN: "warn",
  FAIL: "error",
  UNKNOWN: "neutral",
};

/** Worst first inside a plane; the unmeasured sit above the passing. */
const STATUS_RANK: Record<HealthStatus, number> = { FAIL: 0, WARN: 1, UNKNOWN: 2, OK: 3 };

/** The one-strike detector alert (question 1). Matched on alert KIND so the
 * pairing survives a check_id rename on either side. */
export function isOneStrikeAlert(alert: HealthAlert): boolean {
  return alert.kind.includes("one_strike");
}

/** Rule 1c's answer (question 2) — the rate-bound instrument, PASS or not. */
export function isRule1cCheck(check: HealthCheck): boolean {
  return check.check_id.includes("rule_1c");
}

export function Health() {
  const [snapshot, setSnapshot] = useState<HealthSnapshotResponse | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setSnapshot(await getHealth());
      setError(null);
      setForbidden(false);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(describeError(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const planes = useMemo(() => {
    const out = new Map<string, HealthCheck[]>();
    for (const c of snapshot?.checks ?? []) {
      const list = out.get(c.plane) ?? [];
      list.push(c);
      out.set(c.plane, list);
    }
    for (const list of out.values()) {
      list.sort(
        (a, b) =>
          STATUS_RANK[a.status] - STATUS_RANK[b.status] || a.check_id.localeCompare(b.check_id),
      );
    }
    return [...out.entries()];
  }, [snapshot]);

  const oneStrike = useMemo(
    () => (snapshot?.alerts_open ?? []).find(isOneStrikeAlert) ?? null,
    [snapshot],
  );
  const rule1c = useMemo(
    () => (snapshot?.checks ?? []).find((c) => isRule1cCheck(c) && c.status === "OK") ?? null,
    [snapshot],
  );
  const paired = oneStrike !== null && rule1c !== null;

  // When paired, the detector alert is rendered ONCE, inside the paired panel —
  // repeating it in the alert list below is how the two instruments start
  // reading as a contradiction again.
  const otherAlerts = useMemo(
    () => (snapshot?.alerts_open ?? []).filter((a) => !(paired && a === oneStrike)),
    [snapshot, paired, oneStrike],
  );

  if (forbidden) {
    return (
      <section className={styles.page}>
        <h2 className={styles.heading}>Health</h2>
        <EmptyState
          tone="error"
          title="Admin role required"
          description="The health snapshot is an admin-only surface."
        />
      </section>
    );
  }

  return (
    <section className={styles.page}>
      <div className={styles.head}>
        <h2 className={styles.heading}>Health</h2>
        {snapshot?.snapshot_ts != null && (
          <p className={styles.stamp} data-testid="snapshot-ts">
            Snapshot <time dateTime={snapshot.snapshot_ts}>{snapshot.snapshot_ts}</time>
          </p>
        )}
      </div>
      <p className={styles.intro}>
        The newest <strong>persisted</strong> snapshot. Opening this page does not run the checks —
        <code>km health</code> (and its installed-disabled timer) writes them. Levers below are
        documented commands to run in a terminal: this surface detects, records and notifies, and
        never acts for you.
      </p>

      {error !== null && <StatusLine tone="error">{error}</StatusLine>}
      {snapshot === null && error === null && <Spinner label="Loading health snapshot…" />}

      {snapshot !== null && snapshot.snapshot_ts === null && (
        <div data-testid="no-snapshot">
          <EmptyState
            title="No snapshot yet"
            description="The health engine has never run on this host. Run it once to populate this page; the systemd timer stays disabled until the owner enables it."
          />
          <Card>
            <CopyCommand label="Take a snapshot" command="km health" />
            <CopyCommand label="Machine-readable output" command="km health --json" />
          </Card>
        </div>
      )}

      {snapshot !== null && snapshot.snapshot_ts !== null && (
        <>
          {paired && oneStrike !== null && rule1c !== null && (
            <TwoQuestions alert={oneStrike} check={rule1c} />
          )}

          <Card>
            <h3 className={styles.section}>
              Open alerts{" "}
              <Badge tone={otherAlerts.length > 0 ? "warn" : "ok"}>{otherAlerts.length}</Badge>
            </h3>
            {otherAlerts.length === 0 ? (
              <p className={styles.none} data-testid="no-alerts">
                No open alerts{paired ? " beyond the detector question above" : ""}.
              </p>
            ) : (
              <ul className={styles.alertList}>
                {otherAlerts.map((a) => (
                  <li key={`${a.check_id}:${a.kind}`}>
                    <AlertBody alert={a} />
                  </li>
                ))}
              </ul>
            )}
          </Card>

          {planes.map(([plane, checks]) => (
            <Card key={plane}>
              <h3 className={styles.section}>{plane}</h3>
              <CheckTable checks={checks} plane={plane} />
            </Card>
          ))}
        </>
      )}
    </section>
  );
}

function CheckTable({ checks, plane }: { checks: HealthCheck[]; plane: string }) {
  const columns: TableColumn<HealthCheck>[] = [
    {
      key: "status",
      header: "Status",
      render: (c) => <Badge tone={STATUS_TONE[c.status]}>{c.status}</Badge>,
    },
    { key: "check_id", header: "Check", render: (c) => <code>{c.check_id}</code> },
    {
      key: "measured",
      header: "Measured",
      render: (c) => <code className={styles.measured}>{JSON.stringify(c.measured)}</code>,
    },
    { key: "evidence", header: "Evidence", render: (c) => <span>{c.evidence}</span> },
    {
      key: "undo_hint",
      header: "Undo lever",
      render: (c) =>
        c.undo_hint === "" ? <span className={styles.none}>—</span> : <code>{c.undo_hint}</code>,
    },
  ];
  return (
    <div data-testid={`plane-${plane}`} data-worst={checks[0]?.status ?? "UNKNOWN"}>
      <Table
        columns={columns}
        rows={checks}
        rowKey={(c) => c.check_id}
        caption={`${plane} checks`}
        emptyMessage="No checks in this plane."
      />
    </div>
  );
}

/** WHAT happened, the EVIDENCE, and the LEVERS as copy-paste commands (§1.3). */
function AlertBody({ alert }: { alert: HealthAlert }) {
  return (
    <div className={styles.alert} data-testid={`alert-${alert.check_id}`}>
      <div className={styles.alertHead}>
        <Badge tone="error">{alert.kind}</Badge>
        <code>{alert.check_id}</code>
      </div>
      <p className={styles.alertMeta}>
        First seen {alert.first_seen} · last seen {alert.last_seen}
      </p>
      <p className={styles.alertDetail}>
        <span className={styles.fieldLabel}>What happened:</span>{" "}
        <code>{JSON.stringify(alert.detail)}</code>
      </p>
      {alert.levers.length === 0 ? (
        <p className={styles.none}>No lever is documented for this alert.</p>
      ) : (
        <div className={styles.levers}>
          {alert.levers.map((l) => (
            <CopyCommand key={l.id} label={l.title} command={l.command} undo={l.undo} />
          ))}
        </div>
      )}
    </div>
  );
}

/** The paired rendering. Two questions, two answers, neither overriding the other. */
function TwoQuestions({ alert, check }: { alert: HealthAlert; check: HealthCheck }) {
  return (
    <Card>
      <h3 className={styles.section}>Adjudication — two questions, two instruments</h3>
      <p className={styles.intro}>
        These answer <strong>different</strong> questions and can both be true at once. Neither
        overrides the other: a single expensive error can trip the detector while the rate stays
        inside its certified bound.
      </p>
      <div className={styles.questions} data-testid="two-questions">
        <section className={styles.question} data-testid="question-detector">
          <h4 className={styles.questionTitle}>Did the expensive error happen at all?</h4>
          <p className={styles.answer}>
            <Badge tone="error">YES — one-strike detector</Badge>
          </p>
          <AlertBody alert={alert} />
        </section>
        <section className={styles.question} data-testid="question-rule1c">
          <h4 className={styles.questionTitle}>Is the rate inside the bound?</h4>
          <p className={styles.answer}>
            <Badge tone="ok">PASS — rule 1c</Badge>
          </p>
          <p className={styles.alertMeta}>
            <code>{check.check_id}</code>
          </p>
          <p className={styles.alertDetail}>
            <span className={styles.fieldLabel}>Measured:</span>{" "}
            <code>{JSON.stringify(check.measured)}</code>
          </p>
          <p className={styles.alertMeta}>{check.evidence}</p>
        </section>
      </div>
    </Card>
  );
}
