// Result building blocks shared by Results and Compare: headline card, metric grid, issues panel.
import type { ReactNode } from "react";

import type { AggLang, CanaryResult, Cell, IssueResult, Lang, SuiteDef, SuiteId, SuiteResult, Trust } from "../api/types";
import { AGG_LANGS, LANGS } from "../api/types";
import { fmtCI, fmtInt, fmtMagnitude, fmtValue, GROUP_LABEL, LANG_LABEL } from "../lib/format";
import { groupedMetrics, issueDef, metricDef, useRegistry } from "../lib/registry";
import { Banner, LangTag, SeverityBadge } from "./bits";
import { LanguageBars, RateBars } from "./charts";
import { Badge, Button, Icon, Tooltip } from "./ui";

export const TRUST_LABEL: Record<Trust, string> = {
  "human-gold": "Human gold",
  silver: "Silver labels",
  synthetic: "Synthetic items",
  mixed: "Mixed labels",
};

const TRUST_HELP: Record<Trust, string> = {
  "human-gold": "Gold answers written or checked by a person.",
  silver: "Gold answers produced by a strong model, not checked by a person. Treat small differences with care.",
  synthetic: "Structured synthetic documents (T4); gold is derived, not authored.",
  mixed: "Part human gold, part silver labels.",
};

export function TrustBadge({ trust }: { trust: Trust | undefined }) {
  if (!trust) return null;
  return (
    <Tooltip content={TRUST_HELP[trust] ?? `Gold labels: ${trust}.`}>
      <span tabIndex={0} className={`trust trust-${trust}`}>
        {TRUST_LABEL[trust] ?? trust}
      </span>
    </Tooltip>
  );
}

/** "N of M canaries unanswered", or null when none is, or the scoring did not count them. */
export function unansweredText(canary: CanaryResult): string | null {
  return canary.unanswered ? `${canary.unanswered} of ${canary.asked} canaries unanswered` : null;
}

export function JudgeBanner({ canary, def }: { canary: CanaryResult | undefined; def: SuiteDef }) {
  if (!canary || canary.reliable) return null;
  const unanswered = unansweredText(canary);
  return (
    <Banner tone="warn" title={`The judge failed its canary check for ${def.endpoint}, so judge-scored metrics are not reliable.`}>
      The judge labelled {Math.round(canary.acc * 100)}% of {canary.n} known-answer canaries correctly (95% interval{" "}
      {Math.round(canary.lo * 100)}% to {Math.round(canary.hi * 100)}%).{unanswered && ` ${unanswered}.`}
      {canary.short_kinds?.length ? ` Mostly unanswered: ${canary.short_kinds.join(", ")}.` : ""} Metrics marked “judge” are shown greyed out; the score
      cannot be compared with other runs until the run is re-scored with a reliable judge.
    </Banner>
  );
}

/** v1.2 judge_drift: other served models answered during scoring, so compare refuses this suite. */
export function JudgeDriftBanner({ n, def }: { n: number; def: SuiteDef }) {
  if (!n || n <= 0) return null;
  return (
    <Banner tone="warn" title={`The judge model changed during scoring for ${def.endpoint}.`}>
      {n} other served model{n === 1 ? "" : "s"} answered in place of the judge. Re-score this run before comparing it; kmeval
      refuses to compare {def.endpoint} until then.
    </Banner>
  );
}

export function DisqualifierBanner({ suite, ids, issues }: { suite: SuiteId; ids: string[]; issues: IssueResult[] }) {
  const reg = useRegistry();
  if (!ids.length) return null;
  return (
    <Banner tone="error" title={`Disqualified for ${reg.suites[suite].endpoint}.`}>
      {ids.map((id) => {
        const d = issueDef(reg, suite, id);
        const n = issues.find((i) => i.issue_id === id)?.count;
        return (
          <span key={id} className="disq-line">
            {d?.label ?? id}
            {n !== undefined ? ` ×${n}` : ""}: {d?.help}{" "}
          </span>
        );
      })}
      A critical issue overrides the score: this model should not replace the incumbent on this endpoint, whatever the
      headline says.
    </Banner>
  );
}

export function HeadlineCard({
  suite,
  res,
  canary,
  extra,
}: {
  suite: SuiteId;
  res: SuiteResult;
  canary?: CanaryResult;
  extra?: ReactNode;
}) {
  const reg = useRegistry();
  const def = reg.suites[suite];
  const m = metricDef(reg, suite, def.headline)!;
  const h = res.headline;
  const unreliable = m.judge && canary && !canary.reliable;
  const disq = res.disqualifiers.length > 0;
  const units = res.units?.all;
  return (
    <div className={`headline-card${disq ? " is-disq" : ""}${unreliable ? " is-unreliable" : ""}`}>
      <div className="headline-main">
        <p className="headline-label">
          {m.label}
          <span className="muted"> for {def.endpoint}</span>
        </p>
        <p className="headline-value num">
          {fmtValue(m.fmt, h.value)}
          {disq && (
            <Badge tone="error" className="headline-flag">
              <Icon name="error" size={13} /> Disqualified
            </Badge>
          )}
          {unreliable && (
            <Badge tone="warn" className="headline-flag">
              <Icon name="warning" size={13} /> Judge unreliable
            </Badge>
          )}
        </p>
        <p className="headline-ci">
          95% interval <span className="num">{fmtCI(m.fmt, h.ci_lo, h.ci_hi)}</span>
        </p>
        <dl className="headline-facts">
          {units && (
            <div>
              <dt>Units judged</dt>
              <dd className={units.judged < units.total ? "num warn-text" : "num"}>
                judged {units.judged} of {units.total} units
              </dd>
            </div>
          )}
          {h.noise_floor != null && (
            <div>
              <dt>Noise floor</dt>
              <dd className="num">
                {fmtMagnitude(m.fmt, h.noise_floor)}
                {h.noise_floor_provisional ? " (provisional)" : ""}
              </dd>
            </div>
          )}
          {h.mdd != null && (
            <div>
              <dt>Smallest detectable difference</dt>
              <dd className="num">{fmtMagnitude(m.fmt, h.mdd)}</dd>
            </div>
          )}
        </dl>
        <p className="headline-help">{m.help}</p>
        {extra}
      </div>
      <div className="headline-langs">
        <LanguageBars cells={res.metrics[def.headline] ?? {}} fmt={m.fmt} label={m.label} />
        <div className="trust-row">
          {LANGS.map((l) => (
            <span key={l} className="trust-cell">
              <LangTag lang={l} /> <TrustBadge trust={res.trust[l]} />
            </span>
          ))}
        </div>
      </div>
    </div>
  );
}

function CellValue({ fmt, cell, lang }: { fmt: Parameters<typeof fmtValue>[0]; cell: Cell | undefined; lang: AggLang }) {
  if (!cell || cell.value === null) return <span className="muted">–</span>;
  const ci = fmtCI(fmt, cell.ci_lo, cell.ci_hi);
  return (
    <Tooltip content={`${LANG_LABEL[lang]}: ${fmtValue(fmt, cell.value)}${ci ? `, 95% interval ${ci}` : ""}, n = ${fmtInt(cell.n)}`}>
      <span tabIndex={0} className="cell-val num">
        {fmtValue(fmt, cell.value)}
      </span>
    </Tooltip>
  );
}

export function DirectionHint({ direction }: { direction: "higher" | "lower" }) {
  return (
    <span className="dir" title={direction === "higher" ? "Higher is better" : "Lower is better"}>
      <Icon name={direction === "higher" ? "arrow-up" : "arrow-down"} size={12} />
      <span className="visually-hidden">{direction === "higher" ? "higher is better" : "lower is better"}</span>
    </span>
  );
}

export function MetricGrid({ suite, res, judgeUnreliable }: { suite: SuiteId; res: SuiteResult; judgeUnreliable: boolean }) {
  const reg = useRegistry();
  const def = reg.suites[suite];
  return (
    <div className="grid-wrap">
      <table className="metric-grid">
        <caption className="visually-hidden">{def.title} metrics by language</caption>
        <thead>
          <tr>
            <th scope="col">Metric</th>
            {AGG_LANGS.map((l) => (
              <th key={l} scope="col" className="num-col">
                <LangTag lang={l} />
              </th>
            ))}
          </tr>
        </thead>
        {groupedMetrics(def).map(({ group, metrics }) => (
          <tbody key={group}>
            <tr className="group-row">
              <th colSpan={5} scope="colgroup">
                {GROUP_LABEL[group] ?? group}
              </th>
            </tr>
            {metrics.map((m) => {
              const dim = m.judge && judgeUnreliable;
              return (
                <tr key={m.id} className={dim ? "dim" : undefined}>
                  <th scope="row" className="metric-name">
                    <Tooltip content={m.help} side="right">
                      <span tabIndex={0} className="metric-label">
                        {m.label}
                      </span>
                    </Tooltip>
                    <DirectionHint direction={m.direction} />
                    {m.judge && <span className={`judge-tag${dim ? " warn" : ""}`}>judge</span>}
                  </th>
                  {AGG_LANGS.map((l) => (
                    <td key={l} className={`num-col${l === "all" ? " overall" : ""}`}>
                      <CellValue fmt={m.fmt} cell={res.metrics[m.id]?.[l]} lang={l} />
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        ))}
      </table>
    </div>
  );
}

export function IssuesPanel({
  suite,
  issues,
  onExample,
  onFilter,
}: {
  suite: SuiteId;
  issues: IssueResult[];
  onExample: (unit: string) => void;
  onFilter: (issue: string) => void;
}) {
  const reg = useRegistry();
  const sev = { critical: 0, major: 1, minor: 2 };
  const sorted = [...issues].sort((a, b) => sev[a.severity] - sev[b.severity] || b.count - a.count);
  if (!sorted.length) return <p className="muted">No recurring issues fired on this endpoint.</p>;
  return (
    <ul className="issues">
      {sorted.map((i) => {
        const d = issueDef(reg, suite, i.issue_id);
        return (
          <li key={i.issue_id} className={`issue issue-${i.severity}`}>
            <div className="issue-head">
              <SeverityBadge severity={i.severity} />
              <span className="issue-label">{d?.label ?? i.issue_id}</span>
              <span className="mono muted">{i.issue_id}</span>
              <span className="issue-count-big num">
                ×{fmtInt(i.count)}
                <span className="muted"> ({i.rates.all !== undefined ? `${(i.rates.all * 100).toFixed(1)}%` : "–"} of items)</span>
              </span>
            </div>
            {d?.help && <p className="issue-help">{d.help}</p>}
            <div className="issue-body">
              <RateBars rates={i.rates} />
              <div className="issue-examples">
                <span className="muted">Examples</span>
                {i.examples.slice(0, 6).map((u) => (
                  <button key={u} type="button" className="link-btn mono" onClick={() => onExample(u)}>
                    {u}
                  </button>
                ))}
                <Button variant="ghost" size="sm" onClick={() => onFilter(i.issue_id)}>
                  Example items with this issue
                </Button>
              </div>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

export function LangCountLine({ counts }: { counts: Partial<Record<Lang, number>> }) {
  return (
    <span className="chips">
      {LANGS.map((l) => (
        <span key={l} className="count-pair">
          <LangTag lang={l} /> <span className="num">{fmtInt(counts[l] ?? 0)}</span>
        </span>
      ))}
    </span>
  );
}
