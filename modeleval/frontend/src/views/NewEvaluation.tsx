import { useEffect, useId, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";

import { api, ApiError } from "../api/client";
import type { CheckStatus, Lang, PackSummary, PreflightReport, SuiteId } from "../api/types";
import { LANGS, SUITE_ORDER } from "../api/types";
import { LangTag, Section } from "../components/bits";
import { Badge, Button, Icon, PageHeader, Spinner, StatusLine } from "../components/ui";
import type { IconName } from "../components/ui";
import { fmtInt, fmtTokens } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { useRegistry } from "../lib/registry";

export function countsByLang(p: PackSummary): Record<Lang, number> {
  const out: Record<Lang, number> = { en: 0, ru: 0, zh: 0 };
  for (const [k, n] of Object.entries(p.counts)) {
    const l = k.split("/")[0] as Lang;
    if (l in out) out[l] += n;
  }
  return out;
}

const CHECK_ICON: Record<CheckStatus, IconName> = { ok: "check", warn: "warning", fail: "error", unknown: "info" };
const CHECK_WORD: Record<CheckStatus, string> = { ok: "Passed", warn: "Warning", fail: "Failed", unknown: "Not checked" };

function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: (id: string, hintId?: string) => React.ReactNode;
}) {
  const id = useId();
  const hintId = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {children(id, hint ? hintId : undefined)}
      {hint && (
        <p className="field-hint" id={hintId}>
          {hint}
        </p>
      )}
    </div>
  );
}

export function NewEvaluation() {
  const reg = useRegistry();
  const navigate = useNavigate();
  const packs = useLoad(() => api.packs(), []);
  const [url, setUrl] = useState("");
  const [model, setModel] = useState("");
  const [key, setKey] = useState("");
  const [name, setName] = useState("");
  const [quant, setQuant] = useState("");
  const [concurrency, setConcurrency] = useState(8);
  const [suites, setSuites] = useState<SuiteId[]>([]);
  const [anyway, setAnyway] = useState<SuiteId[]>([]);
  const [report, setReport] = useState<PreflightReport | null>(null);
  const [checking, setChecking] = useState(false);
  const [pfError, setPfError] = useState<string | null>(null);
  const [startError, setStartError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  // A preflight answers for one endpoint + model + key; editing any of them voids it.
  useEffect(() => {
    setReport(null);
    setAnyway([]);
  }, [url, model, key]);

  const packBySuite = useMemo(() => {
    const m: Partial<Record<SuiteId, PackSummary>> = {};
    for (const p of packs.data ?? []) if (p.default) m[p.suite] = p;
    return m;
  }, [packs.data]);

  const blockedBy = (s: SuiteId) => report?.checks.filter((c) => c.status === "fail" && c.blocks.includes(s)) ?? [];
  const runnable = suites.filter((s) => blockedBy(s).length === 0 || anyway.includes(s));
  const missing = [!url && "the endpoint URL", !model && "the model name at that URL", !name && "a display name", !quant && "the quantisation"].filter(Boolean) as string[];
  const plannedTokens = runnable.reduce((a, s) => a + (packBySuite[s]?.budget_output_tokens ?? 0), 0);

  const runPreflight = async () => {
    setChecking(true);
    setPfError(null);
    try {
      setReport(await api.preflight({ endpoint_url: url.trim(), candidate_model: model.trim(), api_key: key }));
    } catch (e) {
      setPfError(e instanceof ApiError ? e.detail : String(e));
    } finally {
      setChecking(false);
    }
  };

  const start = async () => {
    setStarting(true);
    setStartError(null);
    try {
      const { id } = await api.createRun({
        model_name: name.trim(),
        quantization: quant.trim(),
        endpoint_url: url.trim(),
        candidate_model: model.trim(),
        api_key: key,
        suites: runnable,
        concurrency,
        preflight: report ?? undefined,
        // v1.1 C1: the blocked suites the user chose to run anyway; the server records each as RUN-ANYWAY.
        run_anyway: anyway.filter((s) => runnable.includes(s) && blockedBy(s).length > 0),
      });
      navigate(`/runs/${id}/live`);
    } catch (e) {
      setStartError(e instanceof ApiError ? e.detail : String(e));
      setStarting(false);
    }
  };

  const counts = report ? { ok: 0, warn: 0, fail: 0, unknown: 0, ...Object.fromEntries((["ok", "warn", "fail", "unknown"] as CheckStatus[]).map((s) => [s, report.checks.filter((c) => c.status === s).length])) } : null;

  return (
    <div className="page narrow">
      <PageHeader
        title="New evaluation"
        description="Point kmeval at a candidate model, check that the serve behaves like production, then run the packs."
      />

      <form
        className="new-eval"
        onSubmit={(e) => {
          e.preventDefault();
        }}
      >
        <Section title="Candidate" id="candidate" description="Where the model is served and what to call it in results.">
          <div className="form-grid">
            <Field label="Endpoint URL" hint="The OpenAI-compatible base URL, for example http://host:8000/v1">
              {(id, h) => <input id={id} aria-describedby={h} type="url" inputMode="url" autoComplete="off" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="http://192.0.2.20:8000/v1" />}
            </Field>
            <Field label="Model at that URL" hint="The name the serve lists under /v1/models.">
              {(id, h) => <input id={id} aria-describedby={h} autoComplete="off" value={model} onChange={(e) => setModel(e.target.value)} placeholder="qwen3.8-35b-a3b" />}
            </Field>
            <Field label="API key" hint="Used for this run only. kmeval keeps it in a root-only file and never shows it again.">
              {(id, h) => <input id={id} aria-describedby={h} type="password" autoComplete="new-password" value={key} onChange={(e) => setKey(e.target.value)} />}
            </Field>
            <Field label="Display name" hint="How the model is named in run lists and comparisons.">
              {(id, h) => <input id={id} aria-describedby={h} value={name} onChange={(e) => setName(e.target.value)} placeholder="Qwen3.8 35B-A3B" />}
            </Field>
            <Field label="Quantisation">
              {(id) => <input id={id} value={quant} onChange={(e) => setQuant(e.target.value)} placeholder="FP8, NVFP4, AWQ int4 …" />}
            </Field>
            <Field label="Parallel requests" hint="Requests in flight per endpoint. Production uses 8.">
              {(id, h) => (
                <input id={id} aria-describedby={h} type="number" min={1} max={32} value={concurrency} onChange={(e) => setConcurrency(Math.max(1, Math.min(32, Number(e.target.value) || 1)))} />
              )}
            </Field>
          </div>
        </Section>

        <Section title="Endpoints to evaluate" id="endpoints" description="Each endpoint runs its own pack. Counts are items per language.">
          {packs.loading && !packs.data ? (
            <div className="loading">
              <Spinner /> Loading packs
            </div>
          ) : packs.error ? (
            <StatusLine tone="error">The packs could not be loaded: {packs.error}</StatusLine>
          ) : (
            <div className="suite-pick">
              {SUITE_ORDER.map((s) => {
                const def = reg.suites[s];
                const p = packBySuite[s];
                const c = p ? countsByLang(p) : null;
                const on = suites.includes(s);
                const blocked = blockedBy(s);
                return (
                  <label key={s} className={`suite-option${on ? " on" : ""}${!p ? " disabled" : ""}`}>
                    <input
                      type="checkbox"
                      checked={on}
                      disabled={!p}
                      onChange={() => setSuites((x) => (x.includes(s) ? x.filter((y) => y !== s) : [...x, s]))}
                    />
                    <span className="suite-option-body">
                      <span className="suite-option-title">
                        {def.endpoint} <span className="muted">{def.title}</span>
                      </span>
                      {p && c ? (
                        <>
                          <span className="suite-option-counts">
                            {LANGS.map((l) => (
                              <span key={l} className="count-pair">
                                <LangTag lang={l} /> <span className="num">{fmtInt(c[l])}</span>
                              </span>
                            ))}
                            <span className="muted">{def.unit === "pair" ? "batches" : `${def.unit}s`}</span>
                          </span>
                          <span className="suite-option-plan">
                            About <span className="num">{fmtTokens(p.budget_output_tokens)}</span> output tokens planned, pack{" "}
                            <span className="mono">{p.pack_id}</span>
                          </span>
                        </>
                      ) : (
                        <span className="muted">No pack installed for this endpoint.</span>
                      )}
                      {on && blocked.length > 0 && (
                        <span className="suite-blocked">
                          <Icon name="error" size={14} /> Blocked by preflight: {blocked.map((b) => b.label.toLowerCase()).join("; ")}.
                        </span>
                      )}
                    </span>
                  </label>
                );
              })}
            </div>
          )}
        </Section>

        <Section
          title="Preflight"
          id="preflight"
          description="About 20 small, unscored calls that check the serve honours what production relies on."
          actions={
            <Button variant="secondary" onClick={() => void runPreflight()} disabled={checking || !url || !model}>
              {checking ? <Spinner size="sm" label="Checking" /> : <Icon name="play" size={14} />}
              {report ? "Check again" : "Run preflight"}
            </Button>
          }
        >
          {pfError && <StatusLine tone="error">{pfError}</StatusLine>}
          {!report && !checking && !pfError && (
            <p className="muted">{!url || !model ? "Enter the endpoint URL and the model first." : "Run the preflight before starting."}</p>
          )}
          {checking && (
            <div className="loading">
              <Spinner /> Calling the candidate
            </div>
          )}
          {report && counts && (
            <div className="preflight">
              <p className="preflight-summary">
                <span className="num">{counts.ok}</span> passed, <span className="num">{counts.warn}</span> with a warning,{" "}
                <span className="num">{counts.fail}</span> failed.{" "}
                {report.root && (
                  <>
                    Serve reports <span className="mono">{report.root}</span>
                    {report.max_model_len ? <>, window {fmtInt(report.max_model_len)} tokens.</> : "."}
                  </>
                )}
              </p>
              <ul className="checklist" aria-label="Preflight checks">
                {report.checks.map((c) => (
                  <li key={c.id} className={`check check-${c.status}`}>
                    <span className="check-icon" aria-hidden="true">
                      <Icon name={CHECK_ICON[c.status]} size={16} />
                    </span>
                    <span className="check-body">
                      <span className="check-label">
                        {c.label} <span className="visually-hidden">{CHECK_WORD[c.status]}</span>
                      </span>
                      <span className="check-detail">{c.detail}</span>
                      {c.blocks.length > 0 && (
                        <span className="check-blocks">
                          Blocks{" "}
                          {c.blocks.map((b) => (
                            <Badge key={b} tone="error">
                              {reg.suites[b].endpoint}
                            </Badge>
                          ))}
                          {c.blocks.map(
                            (b) =>
                              suites.includes(b) && (
                                <label key={b} className="anyway">
                                  <input
                                    type="checkbox"
                                    checked={anyway.includes(b)}
                                    onChange={() => setAnyway((x) => (x.includes(b) ? x.filter((y) => y !== b) : [...x, b]))}
                                  />
                                  Run {reg.suites[b].endpoint} anyway (recorded with the run)
                                </label>
                              ),
                          )}
                        </span>
                      )}
                    </span>
                    <span className={`check-word check-word-${c.status}`}>{CHECK_WORD[c.status]}</span>
                  </li>
                ))}
              </ul>
              {report.proposed_deviations.length > 0 && (
                <div className="proposed">
                  <p className="proposed-title">kmeval will record these deviations from production:</p>
                  <ul>
                    {report.proposed_deviations.map((d) => (
                      <li key={`${d.id}:${d.key ?? ""}`}>
                        <span className="mono">{d.id}</span> {d.title}.{" "}
                        {d.production && d.kmeval && (
                          <span className="muted">
                            Production {d.production}, this run {d.kmeval}.
                          </span>
                        )}{" "}
                        {d.reason}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </Section>

        <div className="start-row">
          <div className="start-summary">
            {missing.length > 0 ? (
              <span className="muted">Still needed: {missing.join(", ")}.</span>
            ) : suites.length === 0 ? (
              <span className="muted">Pick at least one endpoint.</span>
            ) : !report ? (
              <span className="muted">Run the preflight to continue.</span>
            ) : runnable.length === 0 ? (
              <span className="warn-text">Every selected endpoint is blocked by the preflight.</span>
            ) : (
              <span>
                Ready to run {runnable.map((s) => reg.suites[s].endpoint).join(", ")}, about{" "}
                <span className="num">{fmtTokens(plannedTokens)}</span> output tokens.
              </span>
            )}
          </div>
          <Button
            variant="primary"
            size="lg"
            disabled={starting || missing.length > 0 || !report || runnable.length === 0}
            onClick={() => void start()}
          >
            {starting ? "Starting" : "Start evaluation"}
          </Button>
        </div>
        {startError && <StatusLine tone="error">{startError}</StatusLine>}
      </form>
    </div>
  );
}
