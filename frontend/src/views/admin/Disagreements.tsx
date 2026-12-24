// Disagreements admin tab — E7 / OI-241 (human-vs-human disagreement path).
//
// WHAT A ROW IS. A QA verdict with `ref.effect = 'refused:human_decided'`
// (D-IMPL-208): the machine plane merged two entities, a human had already
// decided that pair, and the QA sitter refused the machine's verdict because of
// it. So each row is a machine decision and a human decision about the SAME
// pair, and someone has to settle which stands.
//
// HOW IT IS SETTLED — and what this page deliberately cannot do. `refused:
// human_decided` means the prior human UPHELD the merge, so the only acting
// direction is an unmerge, and that runs through the EXISTING audited, reversible
// CLI path (`km entities unmerge --audit-id`, which enforces D-IMPL-134 chain
// order). No new mutation path was built. This page therefore renders the unmerge
// as a documented command, never a button — and its one write, "mark settled",
// POSTs an AUDIT MARKER ONLY (`qa.disagreement_settled`). It moves no entities;
// marking a row settled without running the command changes nothing but the
// bookkeeping, and the UI says so where the button is.
//
// Settled rows are HIDDEN, never deleted (design §2): the toggle re-requests the
// list with include_settled=true.
import { useCallback, useEffect, useState } from "react";

import { ApiError, listDisagreements, settleDisagreement } from "../../api/client";
import { CopyCommand } from "../../components/CopyCommand";
import { Badge, Button, Card, EmptyState, Spinner, StatusLine, Table } from "../../components/ui";
import type { TableColumn } from "../../components/ui";
import type { AuditRef, Disagreement } from "../../api/types";
import styles from "./Disagreements.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function auditList(ids: AuditRef[]): string {
  return ids.length === 0 ? "—" : ids.map((i) => String(i)).join(", ");
}

/** The audit id to unmerge is the MACHINE merge's — that is the act being undone. */
export function unmergeCommand(row: Disagreement): string {
  const id = row.machine_decision.audit_ids[0];
  return `km entities unmerge --audit-id ${id === undefined ? "<audit-id>" : String(id)} --actor <your-username>`;
}

export function Disagreements() {
  const [includeSettled, setIncludeSettled] = useState(false);
  const [items, setItems] = useState<Disagreement[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [settling, setSettling] = useState(false);
  const [settleError, setSettleError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setItems(null);
    try {
      const res = await listDisagreements(includeSettled);
      setItems(res.items);
      setError(null);
      setForbidden(false);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(describeError(e));
    }
  }, [includeSettled]);

  useEffect(() => {
    void load();
  }, [load]);

  const settle = useCallback(
    async (row: Disagreement) => {
      setSettling(true);
      setSettleError(null);
      try {
        await settleDisagreement(row.verdict_id, note);
        setNote("");
        setSelected(null);
        await load();
      } catch (e) {
        setSettleError(describeError(e));
      } finally {
        setSettling(false);
      }
    },
    [note, load],
  );

  if (forbidden) {
    return (
      <section className={styles.page}>
        <h2 className={styles.heading}>Disagreements</h2>
        <EmptyState
          tone="error"
          title="Admin role required"
          description="The disagreement queue is an admin-only surface."
        />
      </section>
    );
  }

  const detail = items?.find((i) => i.verdict_id === selected) ?? null;

  const columns: TableColumn<Disagreement>[] = [
    {
      key: "pair",
      header: "Entity pair",
      render: (r) => (
        <span>
          <span>{r.entity_a.name}</span> <span className={styles.vs}>vs</span>{" "}
          <span>{r.entity_b.name}</span>
        </span>
      ),
    },
    {
      key: "campaign",
      header: "Campaign",
      render: (r) => <code>{r.machine_decision.campaign}</code>,
    },
    {
      key: "scope",
      header: "Scope",
      // OI-461: a lifted (Han) sitting's row must not read as an en/ru one.
      render: (r) =>
        r.scope ? (
          r.scope.certified_scope ? (
            <code>{r.scope.label}</code>
          ) : (
            <Badge tone="warn">{r.scope.label}</Badge>
          )
        ) : (
          <span />
        ),
    },
    {
      key: "human",
      header: "Human decision",
      render: (r) => <span>{r.human_decision.action}</span>,
    },
    { key: "sitter", header: "QA sitter", render: (r) => <span>{r.qa.sitter}</span> },
    {
      key: "settled",
      header: "State",
      render: (r) =>
        r.settled ? <Badge tone="neutral">settled</Badge> : <Badge tone="warn">open</Badge>,
    },
  ];

  return (
    <section className={styles.page}>
      <div className={styles.head}>
        <h2 className={styles.heading}>Disagreements</h2>
        <label className={styles.toggle}>
          <input
            type="checkbox"
            checked={includeSettled}
            onChange={(e) => {
              setSelected(null);
              setIncludeSettled(e.target.checked);
            }}
          />
          Show settled
        </label>
      </div>
      <p className={styles.intro}>
        Machine merges a human had already decided (<code>refused:human_decided</code>). Settling
        one is an act you take in the terminal through the audited unmerge path; the button here
        only records that you did.
      </p>

      {error !== null && <StatusLine tone="error">{error}</StatusLine>}
      {items === null && error === null && <Spinner label="Loading disagreements…" />}

      {items !== null && items.length === 0 && (
        <div data-testid="no-disagreements">
          <EmptyState
            title="No disagreements"
            description={
              includeSettled
                ? "No QA verdict has ever refused a machine decision on human-decided grounds."
                : "Nothing open. Settled items are hidden — turn on “Show settled” to see them."
            }
          />
        </div>
      )}

      {items !== null && items.length > 0 && (
        <Card>
          <Table
            columns={columns}
            rows={items}
            rowKey={(r) => r.verdict_id}
            caption="Disagreements"
            onRowClick={(r) => {
              setSelected(r.verdict_id === selected ? null : r.verdict_id);
              setSettleError(null);
            }}
          />
        </Card>
      )}

      {detail !== null && (
        <Card>
          <div data-testid="disagreement-detail" className={styles.detail}>
            <h3 className={styles.section}>
              <span>{detail.entity_a.name}</span> <span className={styles.vs}>vs</span>{" "}
              <span>{detail.entity_b.name}</span>
            </h3>
            <p className={styles.meta}>
              verdict <code>{detail.verdict_id}</code> · review item <code>{detail.item_id}</code> ·
              entities <code>{detail.entity_a.id}</code> / <code>{detail.entity_b.id}</code>
            </p>

            <div className={styles.sides}>
              <section className={styles.side} data-testid="machine-decision">
                <h4 className={styles.sideTitle}>Machine decision</h4>
                <dl className={styles.kv}>
                  <dt>Campaign</dt>
                  <dd>
                    <code>{detail.machine_decision.campaign}</code>
                  </dd>
                  <dt>Actor</dt>
                  <dd>
                    <code>{detail.machine_decision.actor}</code>
                  </dd>
                  <dt>Decided at</dt>
                  <dd>{detail.machine_decision.decided_at}</dd>
                  <dt>Effect</dt>
                  <dd>
                    <code>{detail.machine_decision.effect}</code>
                  </dd>
                  <dt>Audit ids</dt>
                  <dd>
                    <code>{auditList(detail.machine_decision.audit_ids)}</code>
                  </dd>
                </dl>
              </section>
              <section className={styles.side} data-testid="human-decision">
                <h4 className={styles.sideTitle}>Human decision</h4>
                <dl className={styles.kv}>
                  <dt>Actor</dt>
                  <dd>
                    <code>{detail.human_decision.actor}</code>
                  </dd>
                  <dt>Decided at</dt>
                  <dd>{detail.human_decision.decided_at}</dd>
                  <dt>Action</dt>
                  <dd>
                    <code>{detail.human_decision.action}</code>
                  </dd>
                  <dt>Audit ids</dt>
                  <dd>
                    <code>{auditList(detail.human_decision.audit_ids)}</code>
                  </dd>
                  <dt>QA sitter</dt>
                  <dd>
                    {detail.qa.sitter} · {detail.qa.ts}
                  </dd>
                </dl>
              </section>
            </div>

            <div className={styles.settle}>
              <h4 className={styles.sideTitle}>Settle</h4>
              <p className={styles.meta}>
                Step 1 — act through the audited, reversible path in a terminal. The command
                enforces the D-IMPL-134 chain order; nothing on this page performs it.
              </p>
              <CopyCommand command={unmergeCommand(detail)} />
              <p className={styles.meta}>
                Step 2 — record it. <strong>This writes an audit marker only</strong> (
                <code>qa.disagreement_settled</code>): it does not merge or unmerge anything, and it
                only hides the row from the default list.
              </p>
              <label className={styles.noteLabel} htmlFor="settle-note">
                Note (recorded in the audit row)
              </label>
              <textarea
                id="settle-note"
                className={styles.note}
                value={note}
                rows={2}
                onChange={(e) => setNote(e.target.value)}
              />
              {settleError !== null && <StatusLine tone="error">{settleError}</StatusLine>}
              <Button
                variant="primary"
                size="sm"
                disabled={settling}
                onClick={() => void settle(detail)}
              >
                {settling ? "Recording…" : "Mark settled"}
              </Button>
            </div>
          </div>
        </Card>
      )}
    </section>
  );
}
