import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { api, ApiError } from "../api/client";
import type { Deviation, SuiteId } from "../api/types";
import { SUITE_ORDER } from "../api/types";
import { Section, StatusBadge } from "../components/bits";
import { DisqualifierBanner, HeadlineCard, IssuesPanel, JudgeBanner, JudgeDriftBanner, MetricGrid, unansweredText } from "../components/results";
import { Button, EmptyState, Icon, PageHeader, Select, Spinner, StatusLine, Tabs } from "../components/ui";
import { fmtDateTime } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { metricDef, useRegistry } from "../lib/registry";
import { ItemDrawer, ItemExplorer } from "./ItemExplorer";
import type { ItemFilters } from "./ItemExplorer";
import { SaveRunModal } from "./SaveRunModal";

/** A deviation's headline. RUN-ANYWAY rows from older servers carry no title (UI review B1). */
function deviationTitle(d: Deviation, endpointOf: (s: SuiteId) => string): string {
  if (d.title) return d.title;
  if (d.id === "RUN-ANYWAY") return `Ran ${d.suite ? endpointOf(d.suite) : "this endpoint"} although the preflight blocked it`;
  return d.id;
}

export function DeviationList({ items }: { items: Deviation[] }) {
  const reg = useRegistry();
  if (!items.length) return <p className="muted">None. This run behaved like production.</p>;
  const endpointOf = (s: SuiteId) => reg.suites[s]?.endpoint ?? s;
  return (
    <ul className="deviations">
      {items.map((d, i) => (
        <li key={`${d.id}-${d.suite ?? ""}-${d.key ?? ""}-${i}`}>
          <span className="dev-id mono">{d.id}</span>
          <span>
            <strong>{deviationTitle(d, endpointOf).replace(/\.$/, "")}.</strong> {d.reason ?? ""}
            {(d.production || d.kmeval) && (
              <span className="muted">
                {" "}
                {d.key && <span className="mono">{d.key}</span>} production {d.production ?? "–"}, kmeval {d.kmeval ?? "–"}.
              </span>
            )}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** The server says "run X has no current scoring" (scoring/core.py); the mock says "no finished scoring". */
export function isNotScoredYet(error: string): boolean {
  return /no (current|finished) scoring/.test(error);
}

export function ResultsPage() {
  const { id = "" } = useParams();
  const reg = useRegistry();
  const [sp, setSp] = useSearchParams();
  const [scoring, setScoring] = useState("current");
  const run = useLoad(() => api.run(id), [id]);
  const res = useLoad(() => api.results(id, scoring), [id, scoring]);
  const [unit, setUnit] = useState<string | null>(null);
  const [filters, setFilters] = useState<ItemFilters>({ language: "", topic: "", family: "", issue: "" });
  const [saving, setSaving] = useState(false);
  const [rescoreMsg, setRescoreMsg] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  const r = run.data;
  const suites = SUITE_ORDER.filter((s) => res.data?.suites[s]);
  const suite = (suites.includes(sp.get("suite") as SuiteId) ? sp.get("suite") : suites[0]) as SuiteId | undefined;

  if (run.error && !r) return <EmptyState tone="error" title="This run could not be loaded" description={run.error} action={{ label: "Try again", onClick: run.reload }} />;

  const rescore = async () => {
    try {
      const { scoring_id } = await api.rescore(id);
      setRescoreMsg({ tone: "ok", text: `Re-scoring started as ${scoring_id}. It appears in the scoring list when it finishes.` });
      run.reload();
    } catch (e) {
      setRescoreMsg({ tone: "error", text: e instanceof ApiError ? e.detail : String(e) });
    }
  };

  const sres = suite ? res.data?.suites[suite] : undefined;
  const canary = suite ? res.data?.scoring.judge_canary[suite] : undefined;
  const drift = suite ? res.data?.scoring.judge_drift?.[suite] ?? 0 : 0;

  return (
    <div className="page">
      <PageHeader
        title={r ? (r.saved && r.name ? r.name : `${r.model_name}, ${r.quantization}`) : "Results"}
        description={
          r && (
            <>
              <StatusBadge status={r.status} />
              <span className="header-meta">
                {r.model_name}, {r.quantization}
              </span>
              <span className="header-meta">{fmtDateTime(r.created_at)}</span>
              <span className="header-meta mono">{r.id}</span>
            </>
          )
        }
        actions={
          r && (
            <>
              <Button onClick={() => setSaving(true)}>
                <Icon name="saved" size={14} /> {r.saved ? "Edit description" : "Save run"}
              </Button>
              <Link className="btn-link secondary" to={`/?compare=${r.id}`}>
                <Icon name="compare" size={14} /> Compare
              </Link>
            </>
          )
        }
      >
        {r?.saved && r.description && <p className="run-desc wide">{r.description}</p>}
      </PageHeader>

      {res.loading && !res.data ? (
        <div className="loading">
          <Spinner /> Loading results
        </div>
      ) : res.error ? (
        <EmptyState
          tone={isNotScoredYet(res.error) ? "neutral" : "error"}
          title="No results to show"
          description={
            <>
              {res.error} {r && <Link to={`/runs/${r.id}/live`}>See the run's progress</Link>}
            </>
          }
        />
      ) : suite && sres ? (
        <>
          <Tabs
            aria-label="Endpoints"
            activeId={suite}
            onChange={(s) => {
              setSp({ suite: s }, { replace: true });
              setFilters({ language: "", topic: "", family: "", issue: "" });
            }}
            tabs={suites.map((s) => ({ id: s, label: reg.suites[s].endpoint }))}
          />
          <div role="tabpanel" id={`tabpanel-${suite}`} aria-labelledby={`tab-${suite}`} className="tabpanel">
            <DisqualifierBanner suite={suite} ids={sres.disqualifiers} issues={sres.issues} />
            <JudgeBanner canary={canary} def={reg.suites[suite]} />
            <JudgeDriftBanner n={drift} def={reg.suites[suite]} />
            <HeadlineCard suite={suite} res={sres} canary={canary} />

            <Section title="Metrics" id="metrics" description="Hover or focus a value for its 95% interval and item count. Arrows show which direction is better.">
              <MetricGrid suite={suite} res={sres} judgeUnreliable={!!canary && !canary.reliable} />
            </Section>

            <Section title="Recurring issues" id="issues" description="Most severe first. Critical issues disqualify; major and minor ones inform.">
              <IssuesPanel
                suite={suite}
                issues={sres.issues}
                onExample={setUnit}
                onFilter={(issue) => {
                  setFilters({ language: "", topic: "", family: "", issue });
                  document.getElementById("items")?.scrollIntoView({ behavior: "smooth" });
                }}
              />
            </Section>

            <Section title="Items" id="items" description="Every scored unit. Open one to see its input, each model call, the delivered output and the judge's labels.">
              <ItemExplorer runId={id} suite={suite} scoring={scoring} filters={filters} setFilters={setFilters} onOpen={setUnit} />
            </Section>

            <Section title="How this run was scored" id="identity">
              <div className="footer-grid">
                <div>
                  <h3 className="sub-title">Deviations from production</h3>
                  <DeviationList items={sres.deviations} />
                </div>
                <div>
                  <h3 className="sub-title">Preflight</h3>
                  {r?.preflight ? (
                    <ul className="mini-checks">
                      {r.preflight.checks.map((c) => (
                        <li key={c.id} className={`check-${c.status}`}>
                          <Icon name={c.status === "ok" ? "check" : c.status === "fail" ? "error" : "warning"} size={14} /> {c.label}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="muted">No preflight report was stored.</p>
                  )}
                </div>
                <div>
                  <h3 className="sub-title">Scoring</h3>
                  <dl className="kv">
                    <div>
                      <dt>Scoring</dt>
                      <dd className="mono">{res.data!.scoring.id}</dd>
                    </div>
                    <div>
                      <dt>Scorer</dt>
                      <dd>{res.data!.scoring.scorer_version}</dd>
                    </div>
                    <div>
                      <dt>Judge</dt>
                      <dd>{res.data!.scoring.judge_id ?? "No judge (deterministic scoring only)"}</dd>
                    </div>
                    {res.data!.scoring.judge_locality && (
                      <div>
                        <dt>Judge runs on</dt>
                        <dd>{res.data!.scoring.judge_locality}</dd>
                      </div>
                    )}
                    {drift > 0 && (
                      <div>
                        <dt>Judge drift</dt>
                        <dd className="warn-text">
                          {drift} other served model{drift === 1 ? "" : "s"} answered as the judge; re-score before comparing
                        </dd>
                      </div>
                    )}
                    {canary && (
                      <div>
                        <dt>Judge canaries</dt>
                        <dd>
                          {Math.round(canary.acc * 100)}% of {canary.n} correct, {canary.reliable ? "reliable" : "not reliable"}
                          {unansweredText(canary) && <span className="warn-text">; {unansweredText(canary)}</span>}
                        </dd>
                      </div>
                    )}
                    <div>
                      <dt>Packs</dt>
                      <dd className="mono">{r ? Object.values(r.pack_ids).join(", ") : "–"}</dd>
                    </div>
                    <div>
                      <dt>AgentKM version</dt>
                      <dd className="mono">{r?.km_sha}</dd>
                    </div>
                  </dl>
                  <div className="scoring-tools">
                    {r && r.scorings.length > 1 && (
                      <Select
                        label="Show scoring"
                        value={scoring}
                        onChange={setScoring}
                        options={[{ value: "current", label: "Current" }, ...r.scorings.map((s) => ({ value: s.id, label: `${s.id} (${fmtDateTime(s.created_at)})` }))]}
                      />
                    )}
                    <Button size="sm" onClick={() => void rescore()}>
                      Re-score with the current judge
                    </Button>
                  </div>
                  {rescoreMsg && <StatusLine tone={rescoreMsg.tone}>{rescoreMsg.text}</StatusLine>}
                </div>
              </div>
            </Section>
          </div>
          <ItemDrawer runId={id} suite={suite} unit={unit} scoring={scoring} fmt={metricDef(reg, suite, reg.suites[suite].headline)?.fmt} onClose={() => setUnit(null)} />
        </>
      ) : (
        <EmptyState title="This run has no scored endpoints" />
      )}
      <SaveRunModal
        run={saving && r ? r : null}
        onClose={() => setSaving(false)}
        onSaved={() => {
          setSaving(false);
          run.reload();
        }}
      />
    </div>
  );
}
