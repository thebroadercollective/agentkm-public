import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { api } from "../api/client";
import type { AggLang, CompareSuite, Fmt, IssueChange, RunSummary, SuiteId, Verdict } from "../api/types";
import { AGG_LANGS, LANGS, SUITE_ORDER } from "../api/types";
import { Banner, LangTag, RunTag, Section, SeverityBadge } from "../components/bits";
import { BarChart, DeltaGauge } from "../components/charts";
import { DirectionHint } from "../components/results";
import { Badge, EmptyState, Icon, PageHeader, Segmented, Spinner, Tabs, Tooltip } from "../components/ui";
import type { IconName } from "../components/ui";
import { bestRuns, runLetters, VERDICT_LOOK } from "../lib/compare";
import type { RunLetter } from "../lib/compare";
import { fmtCI, fmtDate, fmtDelta, fmtInt, fmtRate, fmtValue, GROUP_LABEL, LANG_LABEL } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { groupedMetrics, issueDef, metricDef, useRegistry } from "../lib/registry";
import { ItemDrawer } from "./ItemExplorer";

const CHANGE_LOOK: Record<IssueChange, { word: string; icon: IconName; tone: "error" | "ok" | "neutral" | "warn" }> = {
  new: { word: "New", icon: "plus", tone: "error" },
  worse: { word: "Worse", icon: "arrow-up", tone: "warn" },
  same: { word: "Same", icon: "equal", tone: "neutral" },
  better: { word: "Better", icon: "arrow-down", tone: "ok" },
  gone: { word: "Gone", icon: "check", tone: "ok" },
};

/** The spread bar's width: score100 spreads are points out of 100 (C2), other formats 0..1 fractions. */
export function spreadPct(fmt: Fmt, spread: number): number {
  const full = fmt === "score100" ? 100 : fmt === "utility" ? 11 : 1;
  return Math.max(0, Math.min(100, (spread / full) * 100));
}

/** DESIGN §8.4: the verdict per language, one compact row each, under the overall gauge (UI review M6). */
export function LanguageVerdicts({ v, fmt }: { v: Verdict; fmt: Fmt }) {
  const langs = LANGS.filter((l) => v.by_language?.[l]);
  if (!langs.length) return null;
  return (
    <ul className="lang-verdict-row" aria-label="Verdict by language">
      {langs.map((l) => {
        const lv = v.by_language![l]!;
        const look = VERDICT_LOOK[lv.verdict];
        return (
          <li key={l} className={`lang-verdict lang-verdict-${lv.verdict}`} data-testid={`lang-verdict-${l}`}>
            <Tooltip content={lv.sentence}>
              <span tabIndex={0} className="lang-verdict-body">
                <LangTag lang={l} />
                <span className={`verdict-badge small tone-${look.tone}`}>
                  <Icon name={look.icon as IconName} size={13} />
                  <span>{look.word}</span>
                </span>
                {lv.verdict !== "disqualified" && (
                  <span className="num lang-verdict-delta">
                    {fmtDelta(fmt, lv.delta)}{" "}
                    <span className="muted">
                      [{fmtDelta(fmt, lv.ci_lo)}, {fmtDelta(fmt, lv.ci_hi)}]
                    </span>
                  </span>
                )}
              </span>
            </Tooltip>
          </li>
        );
      })}
    </ul>
  );
}

export function VerdictCard({
  suite,
  v,
  letters,
}: {
  suite: SuiteId;
  v: Verdict;
  letters: Record<string, RunLetter>;
}) {
  const reg = useRegistry();
  const def = reg.suites[suite];
  const m = metricDef(reg, suite, def.headline)!;
  const look = VERDICT_LOOK[v.verdict];
  return (
    <article className={`verdict verdict-${v.verdict}`} data-testid={`verdict-${suite}-${v.run}`}>
      <div className="verdict-head">
        <span className={`verdict-badge tone-${look.tone}`}>
          <Icon name={look.icon as IconName} size={18} />
          <span>{look.word}</span>
        </span>
        <span className="verdict-endpoint">
          {def.endpoint}
          <span className="muted">
            {" "}
            <RunTag letter={letters[v.run]} /> against <RunTag letter={letters[v.vs]} />
          </span>
        </span>
      </div>
      <p className="verdict-sentence">{v.sentence}</p>
      {v.verdict !== "disqualified" && (
        <DeltaGauge
          delta={v.delta}
          lo={v.ci_lo}
          hi={v.ci_hi}
          noiseFloor={v.noise_floor}
          provisional={v.noise_floor_provisional}
          mdd={v.mdd}
          fmt={m.fmt}
          verdict={v.verdict}
          letter={letters[v.run]}
          refLetter={letters[v.vs]}
        />
      )}
      <LanguageVerdicts v={v} fmt={m.fmt} />
      {v.verdict === "no_difference" && v.mdd != null && (
        <p className="verdict-note">
          “No difference” means the difference is too small for this pack to tell apart from noise. It could have detected a
          difference of {fmtValue(m.fmt, v.mdd)} or more on {m.label}.
        </p>
      )}
    </article>
  );
}

function CompareGrid({ suite, cs, runs, letters, refId }: { suite: SuiteId; cs: CompareSuite; runs: RunSummary[]; letters: Record<string, RunLetter>; refId: string }) {
  const reg = useRegistry();
  const def = reg.suites[suite];
  const [lang, setLang] = useState<AggLang>("all");
  const ordered = [...runs].sort((a, b) => letters[a.id].localeCompare(letters[b.id]));
  return (
    <>
      <div className="grid-tools">
        <Segmented
          aria-label="Language"
          size="sm"
          value={lang}
          onChange={setLang}
          options={AGG_LANGS.map((l) => ({ value: l, label: LANG_LABEL[l] }))}
        />
        <span className="legend-inline">
          <span className="best-mark">
            <Icon name="check" size={12} />
          </span>{" "}
          better value
          <span className="sep" aria-hidden="true" />
          <span className="nonsig-sample">grey</span> tested item by item, no significant difference from <RunTag letter="A" />
          <span className="sep" aria-hidden="true" />
          <span className="untested-mark" aria-hidden="true">°</span> not tested item by item
        </span>
      </div>
      {lang !== "all" && (
        <div className="lang-verdicts" data-testid={`lang-verdicts-${suite}`}>
          {cs.verdicts.map((v) => {
            const lv = v.by_language?.[lang];
            return lv ? (
              <p key={v.run} className={`verdict-sentence verdict-${lv.verdict}`}>
                {lv.sentence}
              </p>
            ) : null;
          })}
        </div>
      )}
      <div className="grid-wrap">
        <table className="metric-grid compare-grid">
          <caption className="visually-hidden">{def.title} metrics compared, {LANG_LABEL[lang]}</caption>
          <thead>
            <tr>
              <th scope="col">Metric</th>
              {ordered.map((r) => (
                <th key={r.id} scope="col" className="num-col">
                  <RunTag letter={letters[r.id]} title={`${r.model_name}, ${r.quantization}`} />
                  {r.id === refId && <span className="ref-word"> reference</span>}
                </th>
              ))}
            </tr>
          </thead>
          {groupedMetrics(def).map(({ group, metrics }) => (
            <tbody key={group}>
              <tr className="group-row">
                <th colSpan={ordered.length + 1} scope="colgroup">
                  {GROUP_LABEL[group] ?? group}
                </th>
              </tr>
              {metrics.map((m) => {
                const cells = cs.metrics[m.id]?.[lang] ?? [];
                const best = bestRuns(cells, m.direction);
                const refCell = cells.find((c) => c.run === refId);
                return (
                  <tr key={m.id}>
                    <th scope="row" className="metric-name">
                      <Tooltip content={m.help} side="right">
                        <span tabIndex={0} className="metric-label">
                          {m.label}
                        </span>
                      </Tooltip>
                      <DirectionHint direction={m.direction} />
                    </th>
                    {ordered.map((r) => {
                      const c = cells.find((x) => x.run === r.id);
                      if (!c || c.value === null) {
                        return (
                          <td key={r.id} className="num-col">
                            <span className="muted">–</span>
                          </td>
                        );
                      }
                      const isRef = r.id === refId;
                      const isBest = best.includes(r.id);
                      // v1.3: false = tested, CI includes 0 (grey); null = no paired test was made (M4).
                      const nonsig = !isRef && c.sig_vs_ref === false;
                      const untested = !isRef && (c.sig_vs_ref === null || c.sig_vs_ref === undefined);
                      const delta = !isRef && refCell?.value != null ? c.value - refCell.value : null;
                      const ci = fmtCI(m.fmt, c.ci_lo, c.ci_hi);
                      return (
                        <td
                          key={r.id}
                          className={`num-col${isBest ? " is-best" : ""}${nonsig ? " nonsig" : ""}${untested ? " untested" : ""}`}
                          data-testid={`cell-${m.id}-${letters[r.id]}`}
                          data-best={isBest ? "1" : undefined}
                        >
                          <Tooltip
                            content={`${letters[r.id]}: ${fmtValue(m.fmt, c.value)}${ci ? ` ${ci}` : ""}${delta !== null ? `, ${fmtDelta(m.fmt, delta)} vs A${nonsig ? " (not significant)" : untested ? " (not tested per item)" : ""}` : ""}`}
                          >
                            <span tabIndex={0} className="cell-val num">
                              {isBest && (
                                <span className="best-mark" aria-label="better value">
                                  <Icon name="check" size={12} />
                                </span>
                              )}
                              {fmtValue(m.fmt, c.value)}
                              {delta !== null && <span className="cell-delta">{fmtDelta(m.fmt, delta)}</span>}
                              {untested && delta !== null && (
                                <span className="untested-mark" aria-label="not tested per item">
                                  °
                                </span>
                              )}
                            </span>
                          </Tooltip>
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          ))}
        </table>
      </div>
    </>
  );
}

function SuiteDetail({
  suite,
  cs,
  runs,
  letters,
  refId,
  onOpen,
}: {
  suite: SuiteId;
  cs: CompareSuite;
  runs: RunSummary[];
  letters: Record<string, RunLetter>;
  refId: string;
  onOpen: (run: string, unit: string) => void;
}) {
  const reg = useRegistry();
  const def = reg.suites[suite];
  const head = metricDef(reg, suite, def.headline)!;
  const ordered = [...runs].sort((a, b) => letters[a.id].localeCompare(letters[b.id]));
  const headCells = cs.metrics[def.headline] ?? {};

  return (
    <>
      <Section title="Headline side by side" id={`hl-${suite}`}>
        <div className="hl-row">
          {ordered.map((r) => {
            const h = r.headline?.[suite];
            const c = headCells.all?.find((x) => x.run === r.id);
            const value = c?.value ?? h?.value ?? null;
            return (
              <div key={r.id} className={`hl-mini${h?.disqualified ? " is-disq" : ""}`}>
                <p className="hl-mini-head">
                  <RunTag letter={letters[r.id]} /> {r.model_name}, {r.quantization}
                </p>
                <p className="hl-mini-value num">{fmtValue(head.fmt, value)}</p>
                <p className="muted num">{fmtCI(head.fmt, c?.ci_lo ?? h?.ci_lo, c?.ci_hi ?? h?.ci_hi)}</p>
                {h?.disqualified && (
                  <Badge tone="error">
                    <Icon name="error" size={12} /> Disqualified
                  </Badge>
                )}
              </div>
            );
          })}
        </div>
      </Section>

      <Section title={`${head.label} by language`} id={`bars-${suite}`} description="Whiskers are 95% intervals. Hover or focus a bar for its value.">
        <div className="legend" aria-label="Runs">
          {ordered.map((r) => (
            <span key={r.id} className="key-item">
              <RunTag letter={letters[r.id]} /> {r.model_name}, {r.quantization}
            </span>
          ))}
        </div>
        <BarChart
          ariaLabel={`${head.label} by language and run`}
          fmt={head.fmt}
          height={180}
          groups={AGG_LANGS.map((l) => ({
            key: l,
            label: <LangTag lang={l} />,
            bars: ordered.map((r) => {
              const c = headCells[l]?.find((x) => x.run === r.id);
              return {
                key: r.id,
                label: `${letters[r.id]}, ${LANG_LABEL[l]}`,
                value: c?.value ?? null,
                lo: c?.ci_lo,
                hi: c?.ci_hi,
                colorVar: `--run-${letters[r.id].toLowerCase()}`,
              };
            }),
          }))}
        />
      </Section>

      <Section title="All metrics" id={`grid-${suite}`}>
        <CompareGrid suite={suite} cs={cs} runs={runs} letters={letters} refId={refId} />
      </Section>

      <Section title="Issues compared with the reference" id={`issues-${suite}`} description="Counts per run; the change is the worst candidate against the reference.">
        {cs.issues_diff.length === 0 ? (
          <p className="muted">No recurring issues fired on any run.</p>
        ) : (
          <div className="grid-wrap">
            <table className="metric-grid">
              <thead>
                <tr>
                  <th scope="col">Issue</th>
                  {ordered.map((r) => (
                    <th key={r.id} scope="col" className="num-col">
                      <RunTag letter={letters[r.id]} />
                    </th>
                  ))}
                  <th scope="col">Change</th>
                </tr>
              </thead>
              <tbody>
                {cs.issues_diff.map((d) => {
                  const look = CHANGE_LOOK[d.change];
                  const idef = issueDef(reg, suite, d.issue_id);
                  return (
                    <tr key={d.issue_id}>
                      <th scope="row" className="metric-name">
                        <SeverityBadge severity={d.severity} /> <span title={idef?.help}>{idef?.label ?? d.issue_id}</span>
                      </th>
                      {ordered.map((r) => {
                        const p = d.per_run.find((x) => x.run === r.id);
                        return (
                          <td key={r.id} className="num-col">
                            <span className="num">{fmtInt(p?.count ?? 0)}</span> <span className="muted">{fmtRate(p?.rate)}</span>
                          </td>
                        );
                      })}
                      <td>
                        <Badge tone={look.tone}>
                          <Icon name={look.icon} size={12} /> {look.word}
                        </Badge>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <Section title="Items where the runs disagree most" id={`items-${suite}`} description={`The 50 ${def.unit}s with the largest spread in score. Open a score to see that run's calls.`}>
        <div className="grid-wrap">
          <table className="metric-grid">
            <thead>
              <tr>
                <th scope="col">{def.unit[0].toUpperCase() + def.unit.slice(1)}</th>
                <th scope="col">Language</th>
                {ordered.map((r) => (
                  <th key={r.id} scope="col" className="num-col">
                    <RunTag letter={letters[r.id]} />
                  </th>
                ))}
                <th scope="col" className="num-col">
                  Spread
                </th>
              </tr>
            </thead>
            <tbody>
              {cs.items.map((it) => (
                <tr key={it.unit_id}>
                  <th scope="row" className="mono">
                    {it.unit_id}
                  </th>
                  <td>
                    <LangTag lang={it.language} />
                  </td>
                  {ordered.map((r) => {
                    const p = it.per_run.find((x) => x.run === r.id);
                    return (
                      <td key={r.id} className="num-col">
                        <button type="button" className="link-btn num" onClick={() => onOpen(r.id, it.unit_id)} aria-label={`Open ${it.unit_id} for run ${letters[r.id]}`}>
                          {fmtValue(head.fmt, p?.score)}
                        </button>
                      </td>
                    );
                  })}
                  <td className="num-col">
                    <span className="spread">
                      <span className="spread-bar" style={{ width: `${spreadPct(head.fmt, it.spread)}%` }} aria-hidden="true" />
                      <span className="num">{fmtValue(head.fmt, it.spread)}</span>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Section>
    </>
  );
}

/** The advice under a refusal, picked by what the reasons say (UI review m3). */
export function refusalAdvice(reasons: string[]): string[] {
  const out: string[] = [];
  if (reasons.some((r) => r.includes("T-CORRUPT"))) {
    out.push("A TEST-ONLY calibration arm is a deliberately broken run: it can never be compared as a candidate. Leave it out.");
  }
  if (reasons.some((r) => r.includes("re-score first"))) {
    out.push("Re-score the runs named above with the current judge and scorer (Results page, “Re-score with the current judge”), then compare again.");
  }
  const generic = reasons.some((r) => !r.includes("T-CORRUPT") && !r.includes("re-score first"));
  if (generic || !out.length) {
    out.push(
      "A fair comparison needs the same pack, the same AgentKM version and the same scoring (judge and scorer) on every run, and a judge that passed its canary check. Pick runs that share these.",
    );
  }
  return out;
}

/** A refusal: the whole comparison, or (partial) only some endpoints; the others are still shown below. */
function RefusedBanner({ reason, partial }: { reason: string; partial: boolean }) {
  const reasons = reason.split("; ").map((r) => r.trim()).filter(Boolean);
  return (
    <Banner tone="warn" title={partial ? "Some endpoints were not compared." : "kmeval will not compare these runs."}>
      {reasons.length > 1 ? (
        <ul className="refusal-reasons">
          {reasons.map((r, i) => (
            <li key={i}>{r}</li>
          ))}
        </ul>
      ) : (
        <p>{reason}</p>
      )}
      {refusalAdvice(reasons).map((a, i) => (
        <p key={i}>{a}</p>
      ))}
    </Banner>
  );
}

export function ComparePage() {
  const reg = useRegistry();
  const [sp, setSp] = useSearchParams();
  const ids = (sp.get("runs") ?? "").split(",").filter(Boolean);
  const ref = sp.get("ref") && ids.includes(sp.get("ref")!) ? sp.get("ref")! : ids[0];
  const ordered = useMemo(() => [ref, ...ids.filter((x) => x !== ref)], [ids.join(","), ref]); // reference first
  const cmp = useLoad(() => api.compare(ordered, ref), [ordered.join(","), ref]);
  const [open, setOpen] = useState<{ run: string; unit: string } | null>(null);

  if (ids.length < 2 || ids.length > 3) {
    return (
      <div className="page">
        <PageHeader title="Compare runs" />
        <EmptyState title="Pick two or three runs to compare" description="Select finished runs on the Runs page, then choose Compare." />
        <p>
          <Link to="/">Go to Runs</Link>
        </p>
      </div>
    );
  }

  const data = cmp.data;
  const letters = data ? runLetters(data.runs, data.reference) : {};
  const suites = data ? SUITE_ORDER.filter((s) => data.suites[s]) : [];
  const active = (suites.includes(sp.get("suite") as SuiteId) ? sp.get("suite") : suites[0]) as SuiteId | undefined;

  const setParam = (k: string, v: string) => {
    const next = new URLSearchParams(sp);
    next.set(k, v);
    setSp(next, { replace: true });
  };

  return (
    <div className="page">
      <PageHeader
        title="Compare runs"
        description="Each candidate is compared with the reference on the same pack, item by item (paired bootstrap)."
      >
        {data && (
          <div className="run-key">
            {[...data.runs]
              .sort((a, b) => letters[a.id].localeCompare(letters[b.id]))
              .map((r) => (
                <div key={r.id} className="run-key-item">
                  <RunTag letter={letters[r.id]} />
                  <span>
                    <Link to={`/runs/${r.id}`} className="run-title-link">
                      {r.saved && r.name ? r.name : r.model_name}
                    </Link>
                    <span className="run-meta">
                      {r.model_name}, {r.quantization}, {fmtDate(r.created_at)}
                      {r.id === data.reference && <strong> (reference)</strong>}
                    </span>
                  </span>
                </div>
              ))}
            {ids.length > 1 && (
              <div className="ref-pick">
                <span className="muted">Reference</span>
                <Segmented
                  aria-label="Reference run"
                  size="sm"
                  value={ref}
                  onChange={(v) => setParam("ref", v)}
                  options={ids.map((id) => {
                    const r = data.runs.find((x) => x.id === id);
                    // Model + quantisation name the run; the letter is only a prefix (UI review m10).
                    return { value: id, label: r ? `${letters[id] ?? "?"} · ${r.model_name}, ${r.quantization}` : id };
                  })}
                />
              </div>
            )}
          </div>
        )}
      </PageHeader>

      {cmp.loading && !data ? (
        <div className="loading">
          <Spinner /> Comparing
        </div>
      ) : cmp.error ? (
        <EmptyState tone="error" title="The comparison could not be made" description={cmp.error} action={{ label: "Try again", onClick: cmp.reload }} />
      ) : data?.refused && !active ? (
        <RefusedBanner reason={data.refused.reason} partial={false} />
      ) : data && active ? (
        <>
          {data.refused && <RefusedBanner reason={data.refused.reason} partial />}
          <section className="verdicts" aria-label="Verdicts">
            {suites.map((s) => (
              <div key={s} className="verdict-group">
                {data.suites[s]!.verdicts.map((v) => (
                  <VerdictCard key={v.run} suite={s} v={v} letters={letters} />
                ))}
              </div>
            ))}
          </section>
          <Tabs aria-label="Endpoint detail" activeId={active} onChange={(s) => setParam("suite", s)} tabs={suites.map((s) => ({ id: s, label: reg.suites[s].endpoint }))} />
          <div role="tabpanel" id={`tabpanel-${active}`} aria-labelledby={`tab-${active}`} className="tabpanel">
            <SuiteDetail suite={active} cs={data.suites[active]!} runs={data.runs} letters={letters} refId={data.reference} onOpen={(run, unit) => setOpen({ run, unit })} />
          </div>
          {open && <ItemDrawer runId={open.run} suite={active} unit={open.unit} fmt={metricDef(reg, active, reg.suites[active].headline)?.fmt} onClose={() => setOpen(null)} />}
        </>
      ) : (
        <EmptyState title="These runs share no endpoint" description="A comparison needs at least one endpoint that every run evaluated." />
      )}
    </div>
  );
}
